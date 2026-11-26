"""Me's audit rows reach papaia-audit through one outbox of the source `papaia-me`.

papaia-audit numbers rows per source (`source_seq`, gapless) and binds a row's
`writer` to the source of the client certificate. Me is one source, so it has
one outbox: the kit outbox in `prefs-db`. me-web has no database and no volume
(ME-36-A1); it hands each row to `prefs` (`POST /internal/v1/audit/rows`),
signed with the key of the `papaia-me` source certificate, and `prefs` queues
it in the same sequence as its own rows. The rows of a request are handed over
before its answer leaves, retried within the request; when `prefs` does not
take them, the answer is an error and the log names reason and correlation ids.

The ingest stand-in here speaks mutual TLS and applies papaia-audit's source
binding and gapless numbering. Certificates are generated per test; no key or
certificate is kept in the repository.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import papaia_kit
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from papaia_kit.audit import validate_event
from papaia_kit.audit.transport import HttpsIngestTransport
from papaia_kit.audit.writer import AuditWriter
from referencing import Registry, Resource
from starlette.types import Receive, Scope, Send
from test_notifications import PAGE, form
from test_prefs_writer import _write as prefs_write
from value_checks import assert_values_absent_in_text

from app.audit import WRITER, AuditLog, AuditRelay
from app.config import Settings
from app.core.activity import AUDIT_PATH
from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, make_settings, sign_in
from prefs import relay as relay_mod
from prefs.config import WRITER as PREFS_WRITER
from prefs.config import AuditSettings, DatabaseSettings, PrefsSettings
from prefs.main import create_app as create_prefs
from prefs.relay import (
    ME_WEB_WRITER,
    RELAY_PATH,
    SIGNATURE_HEADER,
    RelayError,
    Signer,
    Verifier,
    decode,
    encode,
    new_relay_id,
    sign,
)
from prefs.store import Database
from standins.idp import PEOPLE
from standins.realm import ISSUER, Realm, write_allowlist

ANNA = PEOPLE["anna"].sub
SOURCE = "papaia-me"
INGEST = "/v1/ingest"
DEADLINE = 15.0


# -- certificates ----------------------------------------------------------------------


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _pem_key(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


@dataclass
class Pki:
    """The ingest CA of papaia-audit: it signs the server and the source certificates."""

    key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP256R1())
    )
    cert: x509.Certificate = field(init=False)

    def __post_init__(self) -> None:
        now = dt.datetime.now(dt.UTC)
        self.cert = (
            x509.CertificateBuilder()
            .subject_name(_name("stand-in audit ingest CA"))
            .issuer_name(_name("stand-in audit ingest CA"))
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(self.key, hashes.SHA256())
        )

    def issue(self, cn: str, host: str | None = None) -> tuple[bytes, bytes]:
        key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(_name(cn))
            .issuer_name(self.cert.subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
        )
        if host is not None:
            builder = builder.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
            )
        cert = builder.sign(self.key, hashes.SHA256())
        return cert.public_bytes(serialization.Encoding.PEM), _pem_key(key)

    def ca_pem(self) -> bytes:
        return self.cert.public_bytes(serialization.Encoding.PEM)

    def client_folder(self, folder: Path, source: str = SOURCE) -> Path:
        """`ca.crt`, `client.crt` and `client.key` as `papaia-ctl audit cert` lays them out."""
        folder.mkdir(parents=True)
        cert, key = self.issue(source)
        (folder / "ca.crt").write_bytes(self.ca_pem())
        (folder / "client.crt").write_bytes(cert)
        (folder / "client.key").write_bytes(key)
        return folder


# -- ingest stand-in with papaia-audit's source binding -------------------------------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class BindingIngest:
    """`POST /v1/ingest` over mutual TLS; the source is the client certificate's name.

    A row is stored when its `writer` names that source; the first row that is
    not stored ends the batch with 422 and the code `audit.invalid_submission`,
    as papaia-audit answers. `source_seq` is gapless per source; a repeat is
    acknowledged again.
    """

    def __init__(self, pki: Pki, folder: Path) -> None:
        cert, key = pki.issue("localhost", host="localhost")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "server.crt").write_bytes(cert)
        (folder / "server.key").write_bytes(key)
        (folder / "ca.crt").write_bytes(pki.ca_pem())
        self.folder = folder
        self.port = _free_port()
        self.stored: dict[str, list[dict[str, Any]]] = {}
        self.refused = 0
        self.sources: list[str] = []
        self._server: ThreadingHTTPServer | None = None
        self._lock = threading.Lock()

    @property
    def url(self) -> str:
        return f"https://localhost:{self.port}"

    def rows(self, source: str = SOURCE) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.stored.get(source, []))

    def take(self, source: str, body: bytes) -> tuple[int, dict[str, Any]]:
        acks: list[dict[str, int]] = []
        with self._lock:
            self.sources.append(source)
            kept = self.stored.setdefault(source, [])
            for line in body.decode("utf-8").splitlines():
                row = json.loads(line)
                if row["writer"].split("/", 1)[0] != source:
                    self.refused += 1
                    if acks:
                        break
                    return 422, {"error": "audit.invalid_submission"}
                seq = row["source_seq"]
                if seq <= len(kept):
                    acks.append({"source_seq": seq, "seq": seq})
                    continue
                if seq != len(kept) + 1:
                    return 409, {"error": "audit.source_seq_gap"}
                kept.append(row)
                acks.append({"source_seq": seq, "seq": seq})
        return 200, {"acknowledged": acks}

    def start(self) -> None:
        ingest = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - name of the base class
                peer = self.connection.getpeercert()
                subject = dict(item[0] for item in peer["subject"])
                length = int(self.headers.get("content-length", "0"))
                if self.path != INGEST:
                    status, answer = 404, {"error": "not_found"}
                else:
                    status, answer = ingest.take(subject["commonName"], self.rfile.read(length))
                data = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args: object) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.folder / "server.crt", self.folder / "server.key")
        context.load_verify_locations(self.folder / "ca.crt")
        context.verify_mode = ssl.CERT_REQUIRED
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


@pytest.fixture
def pki() -> Pki:
    return Pki()


@pytest.fixture
def ingest(pki: Pki, tmp_path: Path) -> Iterator[BindingIngest]:
    server = BindingIngest(pki, tmp_path / "ingest")
    server.start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture
def folder(pki: Pki, tmp_path: Path) -> Path:
    """The `papaia-me` source certificate, mounted alike in me-web and prefs."""
    return pki.client_folder(tmp_path / "client")


# -- prefs with the one outbox of the source --------------------------------------------


@dataclass
class Prefs:
    """The real `prefs` service on SQLite, delivering over mutual TLS to the ingest."""

    app: FastAPI
    database: Database
    realm: Realm
    transport: HttpsIngestTransport
    relays: int = 0
    down: bool = False

    def deliver(self) -> Any:
        writer = AuditWriter(self.database.connector(), self.transport, dialect="sqlite")
        return writer.deliver_once()

    def outbox(self) -> list[dict[str, Any]]:
        with self.database.transaction() as conn:
            rows, _ = Database.run(conn, "SELECT body FROM audit_outbox ORDER BY source_seq")
        return [json.loads(row[0]) for row in rows]


def _prefs(tmp_path: Path, folder: Path, ingest_url: str) -> Prefs:
    tmp_path.mkdir(parents=True, exist_ok=True)
    allowlist = write_allowlist(tmp_path / "azp-allowlist.json", {"papaia-me": ["read", "write"]})
    audit = AuditSettings(
        cert_file=folder / "client.crt",
        key_file=folder / "client.key",
        ca_file=folder / "ca.crt",
        url=ingest_url + INGEST,
    )
    settings = PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"),
        audit=audit,
    )
    realm = Realm()
    database = Database(settings.database)
    transport = HttpsIngestTransport(
        cert_file=audit.cert_file, key_file=audit.key_file, ca_file=audit.ca_file, url=audit.url
    )
    app = create_prefs(settings, jwks=realm.jwks, database=database)
    return Prefs(app, database, realm, transport)


@pytest.fixture
def prefs(tmp_path: Path, folder: Path, ingest: BindingIngest) -> Prefs:
    return _prefs(tmp_path / "prefs", folder, ingest.url)


def _relay_client(prefs: Prefs) -> TestClient:
    return TestClient(prefs.app, base_url="http://prefs:8080")


def _row(cid: str, **change: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "format": "papaia.audit/1",
        "time": "2026-11-25T10:00:00.000Z",
        "correlation_id": cid,
        "writer": ME_WEB_WRITER,
        "result": "allowed",
        "event": "operation",
        "role": "server",
        "sub": ANNA,
        "identity_kind": "person",
        "service_account": None,
        "azp": "papaia-me",
        "catalog_id": "me.session",
        "operation": "logout",
        "effect": "delete",
    }
    row.update(change)
    return row


def _signed(folder: Path, rows: list[dict[str, Any]], **kw: Any) -> tuple[bytes, dict[str, str]]:
    body = encode(
        rows,
        relay_id=kw.get("relay_id") or new_relay_id(),
        issued_at=kw.get("issued_at", int(time.time())),
    )
    headers = {"Content-Type": "application/json", SIGNATURE_HEADER: Signer(folder).sign(body)}
    return body, headers


def _wait(check: Callable[[], bool]) -> None:
    end = time.monotonic() + DEADLINE
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("condition not reached in time")


def _stdout_rows(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "papaia.audit"]


def _plain(row: dict[str, Any]) -> dict[str, Any]:
    """A delivered row without the number prefs gave it."""
    return {k: v for k, v in row.items() if k != "source_seq"}


# -- the relay protocol -------------------------------------------------------------------


def test_a_signature_of_the_source_key_verifies_and_nothing_else_does(
    pki: Pki, folder: Path, tmp_path: Path
) -> None:
    body = encode([_row("c-1")], relay_id=new_relay_id(), issued_at=int(time.time()))
    signature = Signer(folder).sign(body)
    verifier = Verifier(folder / "client.crt")
    assert verifier.verify(body, signature)
    assert not verifier.verify(body + b" ", signature)
    assert not verifier.verify(body, None)
    assert not verifier.verify(body, "not+base64/")
    other = pki.client_folder(tmp_path / "other")
    assert not verifier.verify(body, Signer(other).sign(body))
    # A key of another certificate never passes as the source's key.
    stranger = ec.generate_private_key(ec.SECP256R1())
    assert not verifier.verify(body, sign(stranger, body))


def test_a_key_that_does_not_belong_to_its_certificate_is_refused(
    pki: Pki, folder: Path, tmp_path: Path
) -> None:
    other = pki.client_folder(tmp_path / "other")
    (folder / "client.key").write_bytes((other / "client.key").read_bytes())
    with pytest.raises(RelayError) as refused:
        Signer(folder)
    assert refused.value.reason == "relay.key_mismatch"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"[]", "relay.shape"),
        (b'{"relay_id":"a","issued_at":1,"rows":[{}]}', "relay.relay_id"),
        (b"\xff", "relay.not_json"),
        (b'{"relay_id":"x","relay_id":"y","issued_at":1,"rows":[]}', "relay.not_json"),
    ],
)
def test_a_body_of_another_shape_is_refused(body: bytes, reason: str) -> None:
    with pytest.raises(RelayError) as refused:
        decode(body, now=time.time())
    assert refused.value.reason == reason


def test_a_body_out_of_its_time_or_size_is_refused() -> None:
    now = int(time.time())
    old = encode([_row("c")], relay_id=new_relay_id(), issued_at=now - 301)
    with pytest.raises(RelayError, match="relay.stale"):
        decode(old, now=now)
    extra = json.loads(encode([_row("c")], relay_id=new_relay_id(), issued_at=now))
    extra["more"] = 1
    with pytest.raises(RelayError, match="relay.shape"):
        decode(json.dumps(extra).encode(), now=now)
    with pytest.raises(RelayError, match="relay.rows"):
        encode([_row("c")] * 51, relay_id=new_relay_id(), issued_at=now)
    with pytest.raises(RelayError, match="relay.too_large"):
        decode(b" " * (relay_mod.MAX_RELAY_BYTES + 1), now=now)


# -- prefs takes me-web's rows ------------------------------------------------------------


def test_prefs_queues_signed_rows_of_me_web_in_its_outbox(prefs: Prefs, folder: Path) -> None:
    body, headers = _signed(folder, [_row("c-1"), _row("c-2")])
    r = _relay_client(prefs).post(RELAY_PATH, content=body, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json() == {"accepted": 2, "repeat": False}
    queued = prefs.outbox()
    assert [row["correlation_id"] for row in queued] == ["c-1", "c-2"]
    assert [row["source_seq"] for row in queued] == [1, 2]
    assert {row["writer"] for row in queued} == {ME_WEB_WRITER}


def test_a_repeated_hand_over_adds_no_row(prefs: Prefs, folder: Path) -> None:
    body, headers = _signed(folder, [_row("c-1")])
    client = _relay_client(prefs)
    assert client.post(RELAY_PATH, content=body, headers=headers).json()["accepted"] == 1
    again = client.post(RELAY_PATH, content=body, headers=headers)
    assert again.status_code == 200
    assert again.json() == {"accepted": 0, "repeat": True}
    assert len(prefs.outbox()) == 1


def test_an_unauthenticated_caller_is_refused(
    prefs: Prefs, pki: Pki, folder: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client = _relay_client(prefs)
    body, headers = _signed(folder, [_row("c-unsigned")])
    caplog.set_level(logging.DEBUG)
    unsigned = {"Content-Type": "application/json"}
    assert client.post(RELAY_PATH, content=body, headers=unsigned).status_code == 401
    # Signed with the key of another certificate of the same CA.
    other = pki.client_folder(tmp_path / "other")
    _, foreign = _signed(other, [_row("c-unsigned")])
    assert client.post(RELAY_PATH, content=body, headers=foreign).status_code == 401
    # A valid signature over another body.
    assert client.post(RELAY_PATH, content=body + b" ", headers=headers).status_code == 401
    assert prefs.outbox() == []
    assert_values_absent_in_text(caplog.text, ("c-unsigned", ANNA), what="log")


def test_a_stale_hand_over_is_refused(prefs: Prefs, folder: Path) -> None:
    body, headers = _signed(folder, [_row("c-old")], issued_at=int(time.time()) - 600)
    assert _relay_client(prefs).post(RELAY_PATH, content=body, headers=headers).status_code == 401
    assert prefs.outbox() == []


@pytest.mark.parametrize(
    "row",
    [
        _row("c-x", writer=PREFS_WRITER),
        _row("c-x", writer="papaia-prefs"),
        _row("c-x", source_seq=7),
        _row("c-x", sub="not a subject"),
        _row("c-x", value="a text the schema has no place for"),
    ],
)
def test_a_row_of_another_writer_or_outside_the_schema_is_refused_whole(
    prefs: Prefs, folder: Path, row: dict[str, Any]
) -> None:
    body, headers = _signed(folder, [_row("c-ok"), row])
    r = _relay_client(prefs).post(RELAY_PATH, content=body, headers=headers)
    assert r.status_code == 422
    assert prefs.outbox() == []


def test_without_its_certificate_prefs_takes_no_rows(tmp_path: Path, folder: Path) -> None:
    allowlist = write_allowlist(tmp_path / "azp-allowlist.json", {"papaia-me": ["read"]})
    settings = PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "p.sqlite3"),
    )
    app = create_prefs(
        settings,
        jwks=Realm().jwks,
        transport=HttpsIngestTransport(
            cert_file=folder / "client.crt",
            key_file=folder / "client.key",
            ca_file=folder / "ca.crt",
            url="https://localhost:1/v1/ingest",
        ),
    )
    body, headers = _signed(folder, [_row("c-1")])
    r = TestClient(app).post(RELAY_PATH, content=body, headers=headers)
    assert r.status_code == 403


# -- one source, one sequence --------------------------------------------------------------


def test_rows_of_both_writers_form_one_gapless_sequence_without_repeats(
    prefs: Prefs, folder: Path, ingest: BindingIngest
) -> None:
    client = _relay_client(prefs)
    expected: list[tuple[str, str]] = []
    for n in range(3):
        assert prefs_write(client, prefs.realm, correlation=f"c-prefs-{n}") == 200
        expected.append((PREFS_WRITER, f"c-prefs-{n}"))
        body, headers = _signed(folder, [_row(f"c-web-{n}a"), _row(f"c-web-{n}b")])
        assert client.post(RELAY_PATH, content=body, headers=headers).status_code == 200
        # The same hand-over again (a retry after a lost answer): no second row.
        assert client.post(RELAY_PATH, content=body, headers=headers).json()["repeat"]
        expected += [(ME_WEB_WRITER, f"c-web-{n}a"), (ME_WEB_WRITER, f"c-web-{n}b")]

    result = prefs.deliver()
    assert result.ok, result
    stored = ingest.rows()
    writes = [(row["writer"], row["correlation_id"]) for row in stored]
    assert [w for w in writes if w in expected] == expected
    assert [row["source_seq"] for row in stored] == list(range(1, len(stored) + 1))
    assert len({row["source_seq"] for row in stored}) == len(stored)
    assert {row["writer"] for row in stored} == {PREFS_WRITER, ME_WEB_WRITER}
    assert ingest.sources == [SOURCE]
    assert ingest.refused == 0
    assert prefs.outbox() == []


# -- me-web hands its rows over -------------------------------------------------------------


def _all_row_types(audit: AuditLog) -> list[str]:
    """One row of each kind the area writes; returns the correlation ids used."""
    audit.operation(
        operation="logout",
        effect="delete",
        result="allowed",
        sub=ANNA,
        role="server",
        correlation_id="c-logout",
    )
    audit.operation(
        operation="backchannel_logout",
        effect="delete",
        result="allowed",
        sub=ANNA,
        role="server",
        correlation_id="c-backchannel",
    )
    audit.operation(
        operation="end_mandate",
        effect="delete",
        result="allowed",
        sub=ANNA,
        role="caller",
        correlation_id="c-mandate",
        catalog_id="connections",
        object_ref={"type": "mandate", "id": "acc-1"},
    )
    audit.exchange_rejected(
        sub=ANNA, audience="flow", reason="exchange_refused", correlation_id="c-exchange"
    )
    audit.operation(
        operation="request",
        effect="write",
        result="denied",
        sub=ANNA,
        role="server",
        correlation_id="c-origin",
        error_code="foreign_origin",
    )
    audit.session_taken_over(actor="admin-1", person=ANNA, correlation_id="c-takeover")
    audit.operation(
        operation="me.write",
        effect="write",
        result="allowed",
        sub=ANNA,
        role="caller",
        correlation_id="c-router",
        catalog_id="prefs",
    )
    return [
        "c-logout",
        "c-backchannel",
        "c-mandate",
        "c-exchange",
        "c-origin",
        "c-takeover",
        "c-router",
    ]


def test_each_row_type_reaches_papaia_audit_through_prefs(
    prefs: Prefs, folder: Path, ingest: BindingIngest, caplog: pytest.LogCaptureFixture
) -> None:
    relay = AuditRelay("http://prefs:8080", Signer(folder))
    audit = AuditLog("papaia-me", relay)
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        cids = _all_row_types(audit)

    async def hand_over() -> bool:
        transport = httpx.ASGITransport(app=prefs.app)
        async with httpx.AsyncClient(transport=transport) as client:
            relay.client = client
            return await audit.hand_over([])

    assert asyncio.run(hand_over())
    lines = _stdout_rows(caplog)
    assert [row["correlation_id"] for row in lines] == cids
    assert prefs.deliver().ok
    delivered = ingest.rows()
    assert ingest.refused == 0
    assert [row["correlation_id"] for row in delivered] == cids
    assert {row["writer"] for row in delivered} == {WRITER} == {"papaia-me/me-web"}
    assert [row["source_seq"] for row in delivered] == list(range(1, len(cids) + 1))
    # Exactly what was logged, nothing more and nothing less.
    assert [_plain(row) for row in delivered] == lines


def test_a_row_the_schema_refuses_is_neither_logged_nor_handed_over(
    folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    audit = AuditLog("papaia-me", AuditRelay("http://prefs:8080", Signer(folder)))
    with caplog.at_level(logging.INFO):
        audit.exchange_rejected(
            sub="not a subject", audience=None, reason="exchange_refused", correlation_id="c-x"
        )
    assert _stdout_rows(caplog) == []
    # Kept as a substring check: a fixed phrase no clock or random id can spell.
    assert "not a subject" not in caplog.text
    assert asyncio.run(audit.hand_over([]))


class _PrefsWithRelay:
    """The stand-in prefs of the area's tests, with the real relay route of `prefs`."""

    def __init__(self, standin: Any, real: Prefs) -> None:
        self.standin = standin
        self.real = real

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] == RELAY_PATH:
            self.real.relays += 1
            await self.real.app(scope, receive, send)
            return
        await self.standin(scope, receive, send)


def _wire(world: World, prefs: Prefs, *, fail_first: int = 0) -> list[int]:
    """Route the relay to the real prefs; the first `fail_first` calls find it down."""
    world.net.add("prefs", _PrefsWithRelay(world.prefs.app(), prefs))
    calls: list[int] = []

    def on_request(request: httpx.Request) -> None:
        if request.url.path == RELAY_PATH:
            calls.append(1)
            if prefs.down or len(calls) <= fail_first:
                raise httpx.ConnectError("prefs is not reachable", request=request)

    world.net.on_request = on_request
    return calls


def _me(world: World, folder: Path) -> TestClient:
    settings = make_settings(world.config_dir, audit_client_dir=folder)
    return TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    )


def test_a_write_and_a_sign_out_of_the_area_reach_papaia_audit(
    world: World,
    prefs: Prefs,
    folder: Path,
    ingest: BindingIngest,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _wire(world, prefs)
    with _me(world, folder) as c, caplog.at_level(logging.INFO, logger="papaia.audit"):
        sign_in(c, world.idp, "anna")
        data = form(c)
        assert c.post(PAGE, data=data).status_code == 303
        # Handed over before the answer left: the row is in prefs' outbox already.
        assert [row["operation"] for row in prefs.outbox()] == ["me.write"]
        r = c.post("/auth/logout", data={"csrf_token": csrf(c)})
        assert r.status_code == 303
    logged = _stdout_rows(caplog)
    assert [row["operation"] for row in logged] == ["me.write", "logout"]
    assert prefs.deliver().ok
    delivered = ingest.rows()
    assert [_plain(row) for row in delivered] == logged
    # The request's correlation id: the one prefs received with the write.
    assert delivered[0]["correlation_id"] == world.prefs.writes[-1][3]
    assert {row["writer"] for row in delivered} == {"papaia-me/me-web"}
    assert [row["source_seq"] for row in delivered] == [1, 2]
    assert ingest.refused == 0
    assert prefs.outbox() == []


def test_prefs_down_for_one_attempt_is_retried_within_the_request(
    world: World, prefs: Prefs, folder: Path
) -> None:
    calls = _wire(world, prefs, fail_first=1)
    with _me(world, folder) as c:
        sign_in(c, world.idp, "anna")
        assert c.post("/auth/logout", data={"csrf_token": csrf(c)}).status_code == 303
    assert len(calls) == 2
    assert [row["operation"] for row in prefs.outbox()] == ["logout"]


def test_prefs_down_fails_the_request_and_the_log_names_the_rows(
    world: World, prefs: Prefs, folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    calls = _wire(world, prefs)
    caplog.set_level(logging.INFO)
    with _me(world, folder) as c:
        sign_in(c, world.idp, "anna")
        prefs.down = True
        r = c.post("/auth/logout", data={"csrf_token": csrf(c)})
        # Not the redirect of a sign-out that went well: the row was not taken.
        assert r.status_code == 503
        assert r.headers["content-security-policy"]
        assert len(calls) == 3
        prefs.down = False
        # The next request finds prefs again; nothing of the failed one is resent.
        sign_in(c, world.idp, "anna")
        assert c.post("/auth/logout", data={"csrf_token": csrf(c)}).status_code == 303
    row = _stdout_rows(caplog)[0]
    failed = [r.getMessage() for r in caplog.records if "not handed to prefs" in r.getMessage()]
    assert len(failed) == 1 and row["correlation_id"] in failed[0]
    assert "unreachable" in failed[0]
    # Kept as a substring check: a fixed person id no clock or random id can spell.
    assert ANNA not in failed[0]
    assert [r["operation"] for r in prefs.outbox()] == ["logout"]


def test_a_refused_hand_over_is_not_repeated_and_names_no_row_content(
    world: World, pki: Pki, tmp_path: Path, ingest: BindingIngest, caplog: pytest.LogCaptureFixture
) -> None:
    # prefs holds the certificate of another source: it refuses me-web's signature (401).
    prefs = _prefs(tmp_path / "prefs", pki.client_folder(tmp_path / "other"), ingest.url)
    folder = pki.client_folder(tmp_path / "client")
    calls = _wire(world, prefs)
    caplog.set_level(logging.DEBUG)
    with _me(world, folder) as c:
        sign_in(c, world.idp, "anna")
        assert c.post("/auth/logout", data={"csrf_token": csrf(c)}).status_code == 503
    assert len(calls) == 1
    assert prefs.outbox() == []
    row = _stdout_rows(caplog)[0]
    lines = "\n".join(r.getMessage() for r in caplog.records if r.name in ("app.audit", "prefs"))
    assert "status 401" in lines
    assert "relay.signature" in lines
    assert_values_absent_in_text(lines, (row["sub"], '"writer"', "logout", "BEGIN"), what="log")


# -- configuration ----------------------------------------------------------------------


ENV = {
    "ME_OIDC_ISSUER": "https://idp.test/realms/papaia",
    "ME_OIDC_CLIENT_SECRET": "stand-in",
    "ME_SESSION_SECRET": "s" * 40,
    "ME_PUBLIC_URL": PUBLIC_URL,
}


def test_the_read_route_keeps_its_address() -> None:
    s = Settings.from_env(
        {**ENV, "ME_AUDIT_URL": "https://papaia-audit:8443/", "ME_AUDIT_CLIENT_DIR": "/c"}
    )
    assert s.audit_url == "https://papaia-audit:8443"
    assert s.audit_url + AUDIT_PATH == "https://papaia-audit:8443/v1/me/reads"


def test_an_audit_address_without_a_client_folder_refuses_the_start() -> None:
    with pytest.raises(SystemExit, match="ME_AUDIT_CLIENT_DIR"):
        Settings.from_env({**ENV, "ME_AUDIT_URL": "https://papaia-audit:8443"})


@pytest.mark.parametrize("url", ["http://papaia-audit:8443", "https://"])
def test_a_plain_or_empty_audit_address_refuses_the_start(url: str) -> None:
    with pytest.raises(SystemExit, match="ME_AUDIT_URL"):
        Settings.from_env({**ENV, "ME_AUDIT_URL": url, "ME_AUDIT_CLIENT_DIR": "/c"})


@pytest.mark.parametrize("missing", ["client.crt", "client.key"])
def test_a_missing_certificate_file_refuses_the_start(
    world: World, folder: Path, missing: str, caplog: pytest.LogCaptureFixture
) -> None:
    key = (folder / "client.key").read_text()
    (folder / missing).unlink()
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SystemExit) as stopped:
        create_app(make_settings(world.config_dir, audit_client_dir=folder))
    message = str(stopped.value)
    assert "audit" in message and str(folder) in message
    # Kept as a substring check: key material has no clock- or id-derived look-alike.
    assert key not in message and key not in caplog.text


def test_a_key_of_another_certificate_refuses_the_start(
    world: World, pki: Pki, folder: Path, tmp_path: Path
) -> None:
    other = pki.client_folder(tmp_path / "other")
    (folder / "client.key").write_bytes((other / "client.key").read_bytes())
    with pytest.raises(SystemExit, match="key_mismatch"):
        create_app(make_settings(world.config_dir, audit_client_dir=folder))


def test_without_a_client_folder_rows_go_to_the_log_only_with_one_warning(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    seen: list[str] = []
    world.net.on_request = lambda request: seen.append(request.url.path)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        assert c.post("/auth/logout", data={"csrf_token": csrf(c)}).status_code == 303
    warnings = [r for r in caplog.records if "no audit delivery" in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
    assert [row["operation"] for row in _stdout_rows(caplog)] == ["logout"]
    assert RELAY_PATH not in seen


def test_the_area_keeps_no_volume_and_no_outbox_setting() -> None:
    contract = json.loads(Path("src/app/env-contract.json").read_text("utf-8"))
    # Kept as a substring check: a fixed file with no clock or random part.
    assert "ME_AUDIT_OUTBOX" not in json.dumps(contract)
    assert not hasattr(Settings, "audit_outbox")


# -- prefs reports its outbox -------------------------------------------------------------


def test_prefs_readiness_reports_the_depth_and_age_of_its_outbox(
    prefs: Prefs, folder: Path
) -> None:
    client = _relay_client(prefs)
    empty = client.get("/readyz").json()
    assert empty == {"status": "ok", "audit_outbox": {"depth": 0, "oldest_age_seconds": None}}
    now = dt.datetime.now(dt.UTC)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"
    body, headers = _signed(folder, [_row("c-ready", time=stamp)])
    assert client.post(RELAY_PATH, content=body, headers=headers).status_code == 200
    outbox = client.get("/readyz").json()["audit_outbox"]
    assert outbox["depth"] == 1
    assert 0 <= outbox["oldest_age_seconds"] < 60


# -- contract: papaia-audit's submission check and source binding ----------------------


def _core_check() -> Callable[[dict[str, Any], str], bool]:
    """papaia-audit's rule (core `papaia_audit/core.py`, `SubmissionCheck.check`), read-only:
    the row passes the `submission` definition of `audit.v1` and its writer names the
    certificate's source."""
    schema = json.loads((papaia_kit.schemas_dir() / "audit.v1.schema.json").read_text("utf-8"))
    registry: Registry[Any] = Registry().with_resource(
        schema["$id"], Resource.from_contents(schema)
    )
    validator = Draft202012Validator(
        {"$ref": f"{schema['$id']}#/$defs/submission"}, registry=registry
    )

    def check(row: dict[str, Any], source: str) -> bool:
        if next(validator.iter_errors(row), None) is not None:
            return False
        return bool(row["writer"].split("/", 1)[0] == source)

    return check


def test_the_binding_rule_agrees_with_the_kit_vectors() -> None:
    check = _core_check()
    vectors = json.loads((papaia_kit.vectors_dir() / "audit.v1.json").read_text("utf-8"))
    valid = [v["row"] for v in vectors["valid"] if v["stage"] == "submission"]
    assert valid
    for row in valid:
        source = row["writer"].split("/", 1)[0]
        assert check(row, source), row["writer"]
        assert not check(row, "papaia-me" if source != "papaia-me" else "papaia-flow")


def test_rows_of_both_writers_pass_the_schema_and_the_source_binding(
    prefs: Prefs, folder: Path, ingest: BindingIngest
) -> None:
    check = _core_check()
    client = _relay_client(prefs)
    assert prefs_write(client, prefs.realm, correlation="c-prefs") == 200
    body, headers = _signed(folder, [_row("c-web")])
    assert client.post(RELAY_PATH, content=body, headers=headers).status_code == 200
    queued = prefs.outbox()
    assert {row["writer"] for row in queued} == {PREFS_WRITER, ME_WEB_WRITER}
    for row in queued:
        validate_event(row, stage="submission")
        assert check(row, SOURCE), row["writer"]
    # The finding: the old prefs writer under the `papaia-me` certificate.
    assert not check({**queued[0], "writer": "papaia-prefs"}, SOURCE)
    assert prefs.deliver().ok
    assert ingest.refused == 0
