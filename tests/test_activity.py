"""'Aktivität' (MF-18, GV-31, ME-35, PLT-64): own writes and audit reads about the person.

The page keeps no list of its own: the person's writes come from each module's
`data.activity` with that module's token, the reads of the audit log with a
person filter from `papaia-audit` `GET /v1/me/reads` with a token for the
audience `papaia-audit`. Stand-ins only; the client certificate of the area is
generated per test.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import jwt
import pytest
from bs4 import BeautifulSoup
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from papaia_kit import contract_dir
from papaia_kit.ui.formats import format_moment
from value_checks import assert_values_absent_in_text

from app.config import Settings
from app.main import create_app
from conftest import PUBLIC_URL, World, make_settings, sign_in
from standins.idp import CLIENT_ID, PEOPLE, IdP
from token_checks import assert_no_jwt_in_text

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
AUDIT_HOST = "papaia-audit"
AUDIT_URL = f"https://{AUDIT_HOST}:8443"
ACTIVITY_PATH = "/api/v1/me/data/activity"
# Names that must never reach the person's page (GV-31: the role, never the auditor).
AUDITOR_NAMES = ("Dana Prüferin", "Emil Prüfer")
TIME_ZONE = "Europe/Berlin"


def stamp(moment: dt.datetime) -> str:
    # Not `strftime`: on Linux it writes the year 1 as "1", and that is no time of the contract.
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ago(**delta: float) -> dt.datetime:
    return (dt.datetime.now(dt.UTC) - dt.timedelta(**delta)).replace(microsecond=0)


def shown(moment: dt.datetime, lang: str = "de") -> tuple[str, str]:
    m = format_moment(moment, kind="log", lang=lang, time_zone=TIME_ZONE)
    return m.date, m.time


def client_files(folder: Path) -> Path:
    """A CA and a client certificate for the area, as `papaia-ctl audit cert` lays them out."""
    folder.mkdir(parents=True)
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "stand-in audit CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, CLIENT_ID)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    (folder / "ca.crt").write_bytes(ca.public_bytes(pem))
    (folder / "client.crt").write_bytes(cert.public_bytes(pem))
    (folder / "client.key").write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return folder


class AuditStandIn:
    """`papaia-audit` as far as `GET /v1/me/reads` and `GET /v1/me/operations` go: the
    person from the token only."""

    def __init__(self, idp: IdP) -> None:
        self.idp = idp
        self.reads: dict[str, list[dict[str, Any]]] = {}
        self.raw: dict[str, Any] | None = None
        self.calls: list[dict[str, str]] = []
        self.operations: dict[str, list[dict[str, Any]]] = {}
        self.raw_operations: Any = None
        self.operation_calls: list[dict[str, str]] = []
        self.operations_down = False

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.get("/v1/me/reads")
        async def me_reads(request: Request) -> Response:
            auth = request.headers.get("authorization", "")
            self.calls.append({"query": request.url.query, "auth": auth[:7]})
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), "papaia-audit")
            except jwt.PyJWTError:
                return JSONResponse({"class": "unauthorized"}, 401)
            if claims.get("azp") != CLIENT_ID or request.url.query:
                return JSONResponse({"class": "forbidden_or_not_found"}, 404)
            if self.raw is not None:
                return JSONResponse(self.raw)
            return JSONResponse({"reads": self.reads.get(str(claims["sub"]), [])})

        @app.get("/v1/me/operations")
        async def me_operations(request: Request) -> Response:
            auth = request.headers.get("authorization", "")
            self.operation_calls.append({"query": request.url.query, "auth": auth[:7]})
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), "papaia-audit")
            except jwt.PyJWTError:
                return JSONResponse({"class": "unauthorized"}, 401)
            if claims.get("azp") != CLIENT_ID:
                return JSONResponse({"class": "forbidden_or_not_found"}, 404)
            if set(request.query_params) - {"limit", "page_token"}:
                return JSONResponse({"class": "bad_request"}, 400)
            if self.operations_down:
                return JSONResponse({"class": "upstream_unavailable"}, 503)
            if self.raw_operations is not None:
                return JSONResponse(self.raw_operations)
            ops = self.operations.get(str(claims["sub"]), [])
            return JSONResponse({"operations": ops, "next_page_token": None})

        return app


def operation(at: dt.datetime, cid: str, **extra: Any) -> dict[str, Any]:
    """One entry of `/v1/me/operations` (papaia-kit#105, `person_operation`)."""
    return {
        "time": stamp(at),
        "catalog_id": "paperless.documents",
        "operation": "add_note",
        "effect": "write",
        "result": "allowed",
        "correlation_id": cid,
        **extra,
    }


@pytest.fixture
def example_catalog(world: World) -> None:
    """The kit's example catalog: the archive `paperless.documents` with its operations."""
    source = contract_dir() / "examples" / "platform-services.example.json"
    platform = world.config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    (platform / "services.json").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def read_row(at: dt.datetime, start: str, end: str, **extra: Any) -> dict[str, Any]:
    return {
        "time": stamp(at),
        "role": "papaia-auditor",
        "from": start,
        "to": end,
        "confirmed": True,
        **extra,
    }


class Activity:
    """The `data.activity` route added to the flow stand-in (contract 2, Activity)."""

    def __init__(self, idp: IdP) -> None:
        self.idp = idp
        self.entries: dict[str, list[dict[str, Any]]] = {}
        self.subs: list[str] = []

    def mount(self, app: FastAPI) -> FastAPI:
        @app.get(ACTIVITY_PATH)
        async def activity(request: Request) -> Response:
            auth = request.headers.get("authorization", "").removeprefix("Bearer ")
            try:
                sub = str(self.idp.decode(auth, "flow")["sub"])
            except jwt.PyJWTError:
                return JSONResponse({"code": "unauthorized"}, 401)
            self.subs.append(sub)
            return JSONResponse({"entries": self.entries.get(sub, [])})

        return app


def with_activity(config_dir: Path) -> None:
    """The flow module of the fixture registry declares `data.activity`."""
    registry = config_dir / "personal-settings" / "registry.yaml"
    text = registry.read_text(encoding="utf-8")
    first = "      export: /api/v1/me/data/export\n"
    assert first in text
    registry.write_text(
        text.replace(first, first + f"      activity: {ACTIVITY_PATH}\n", 1), encoding="utf-8"
    )


@pytest.fixture
def audit(world: World) -> AuditStandIn:
    stand_in = AuditStandIn(world.idp)
    world.net.add(AUDIT_HOST, stand_in.app())
    return stand_in


@pytest.fixture
def flow_activity(world: World) -> Activity:
    activity = Activity(world.idp)
    world.net.add("flow-api", activity.mount(world.flow.app()))
    with_activity(world.config_dir)
    return activity


@pytest.fixture
def settings(world: World, tmp_path: Path) -> Settings:
    folder = client_files(tmp_path / "audit-client")
    return make_settings(world.config_dir, audit_url=AUDIT_URL, audit_client_dir=folder)


@pytest.fixture
def area(
    world: World, settings: Settings, audit: AuditStandIn, flow_activity: Activity
) -> Iterator[TestClient]:
    app = create_app(settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        yield c


def page(client: TestClient, path: str = "/activity") -> BeautifulSoup:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def main_text(doc: BeautifulSoup) -> str:
    main = doc.find("main")
    assert main is not None
    return main.get_text(" ", strip=True)


def table_rows(doc: BeautifulSoup) -> list[list[str]]:
    return [
        [cell.get_text(" ", strip=True) for cell in tr.find_all(["td", "th"])]
        for tr in doc.select("main table tbody tr")
    ]


# -- audit reads with a person filter (GV-31, PLT-64-A2) ---------------------------------


@pytest.mark.concept("GV-31", "PLT-64-A2")
def test_audit_query_about_anna_appears_in_annas_activity(
    area: TestClient, world: World, audit: AuditStandIn
) -> None:
    at = ago(days=1, hours=2)
    audit.reads[ANNA] = [
        read_row(at, "2026-10-01T00:00:00.000Z", "2026-10-31T00:00:00.000Z"),
    ]
    sign_in(area, world.idp, "anna")
    doc = page(area)
    date, clock = shown(at)
    text = main_text(doc)
    assert (
        f"Am {date} um {clock} hat eine Person mit der Rolle Audit-Prüfung Ihre Ereignisse "
        "vom 01.10.2026 bis 31.10.2026 angesehen. Eine zweite Person hat das bestätigt. "
        "Inhalte Ihrer Arbeit sind im Audit-Log nicht gespeichert."
    ) in text
    assert not any(name in text for name in AUDITOR_NAMES)
    # One token for exactly the audience papaia-audit; the person is never a parameter.
    assert {e["audience"] for e in world.idp.exchanges} >= {"papaia-audit"}
    assert audit.calls and all(c["query"] == "" and c["auth"] == "Bearer " for c in audit.calls)


@pytest.mark.concept("GV-31", "ME-32")
def test_another_person_does_not_see_annas_audit_query(
    area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.reads[ANNA] = [read_row(ago(hours=3), "2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z")]
    sign_in(area, world.idp, "ben")
    text = main_text(page(area))
    assert "Rolle Audit-Prüfung Ihre Ereignisse" not in text
    assert "In diesem Zeitraum hat niemand gezielt die Aufzeichnungen über Sie angesehen." in text


@pytest.mark.concept("GV-31")
def test_audit_reads_in_english(area: TestClient, world: World, audit: AuditStandIn) -> None:
    at = ago(hours=5)
    audit.reads[ANNA] = [read_row(at, "2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z")]
    sign_in(area, world.idp, "anna")
    field = page(area).select_one('input[name="pk_csrf"]')
    assert field is not None
    token = str(field["value"])
    area.post("/_kit/language", data={"pk_csrf": token, "language": "en"})
    text = main_text(page(area))
    date, clock = shown(at, "en")
    assert f"On {date} at {clock} a person with the auditor role viewed your events" in text


@pytest.mark.concept("GV-31")
def test_audit_reads_outside_the_period_are_left_out(
    area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.reads[ANNA] = [read_row(ago(days=40), "2026-09-01T00:00:00Z", "2026-09-30T00:00:00Z")]
    sign_in(area, world.idp, "anna")
    assert "Rolle Audit-Prüfung" not in page(area).get_text()
    assert "Rolle Audit-Prüfung" in page(area, "/activity?days=90").get_text()


@pytest.mark.concept("GV-31", "PLT-64-A1")
@pytest.mark.parametrize(
    "answer",
    [
        {
            "reads": [
                read_row(
                    ago(hours=1),
                    "2026-10-01T00:00:00Z",
                    "2026-10-31T00:00:00Z",
                    auditor="Dana Prüferin",
                )
            ]
        },
        {
            "reads": [
                read_row(
                    ago(hours=1),
                    "2026-10-01T00:00:00Z",
                    "2026-10-31T00:00:00Z",
                    role="Dana Prüferin",
                )
            ]
        },
        {"reads": [read_row(ago(hours=1), "2026-10-31T00:00:00Z", "2026-10-01T00:00:00Z")]},
        {"reads": [], "sub": ANNA},
        {"reads": [{"time": "yesterday"}]},
        ["not", "an", "object"],
    ],
    ids=["extra-field", "foreign-role", "reversed-period", "extra-key", "bad-time", "list"],
)
def test_an_answer_outside_the_contract_is_not_shown(
    area: TestClient, world: World, audit: AuditStandIn, answer: Any
) -> None:
    audit.raw = answer
    sign_in(area, world.idp, "anna")
    text = main_text(page(area))
    assert "Dana Prüferin" not in text and "Rolle Audit-Prüfung Ihre" not in text
    assert "Wer die Aufzeichnungen über Sie angesehen hat, lässt sich gerade nicht abrufen" in text


@pytest.mark.concept("GV-31")
def test_unreachable_audit_says_so(area: TestClient, world: World) -> None:
    world.net.down.add(AUDIT_HOST)
    sign_in(area, world.idp, "anna")
    text = main_text(page(area))
    assert "Wer die Aufzeichnungen über Sie angesehen hat, lässt sich gerade nicht abrufen" in text


@pytest.mark.concept("GV-31")
def test_without_the_audit_service_the_page_says_it_cannot_show_reads(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    text = main_text(page(client))
    assert (
        "Diese Installation zeigt nicht an, wer die Aufzeichnungen über Sie angesehen hat." in text
    )
    assert not [r for r in world.net.seen if r.url.host == AUDIT_HOST]


# -- own writes from the modules (MF-18, ME-35-A2) ---------------------------------------


def entry(at: dt.datetime, action: str, op: str, **extra: Any) -> dict[str, Any]:
    return {"time": stamp(at).replace(".000Z", "Z"), "operation_id": op, "action": action, **extra}


@pytest.mark.concept("MF-18", "ME-35-A2")
def test_own_writes_appear_newest_first_with_their_reference(
    area: TestClient, world: World, flow_activity: Activity
) -> None:
    older, newer = ago(days=2), ago(minutes=5)
    flow_activity.entries[ANNA] = [
        entry(older, "replace", "op-1", group="notifications", correlation_id="c0a8-4e2f-91"),
        entry(newer, "create", "op-2", group="deputies"),
    ]
    sign_in(area, world.idp, "anna")
    doc = page(area)
    heads = [th.get_text(strip=True) for th in doc.select("main table thead th")]
    assert heads == ["Wann", "Wo", "Was", "Wer", "Kennung"]
    rows = table_rows(doc)
    assert [r[1] for r in rows] == ["Abläufe", "Abläufe"]
    assert rows[0][2] == "Vertretung: Eintrag angelegt" and rows[0][4] == "op-2"
    assert rows[1][2] == "Benachrichtigungen: Einstellungen gespeichert"
    assert rows[1][3] == "Sie" and rows[1][4] == "c0a8-4e2f-91"
    assert " ".join(shown(newer)) in rows[0][0]
    assert flow_activity.subs == [ANNA]


@pytest.mark.concept("MF-18")
def test_the_period_and_module_filters_narrow_the_list(
    area: TestClient, world: World, flow_activity: Activity
) -> None:
    flow_activity.entries[ANNA] = [
        entry(ago(days=1), "delete", "op-new", group="deputies"),
        entry(ago(days=20), "end", "op-old", group="deputies"),
    ]
    sign_in(area, world.idp, "anna")
    assert [r[4] for r in table_rows(page(area))] == ["op-new", "op-old"]
    assert [r[4] for r in table_rows(page(area, "/activity?days=7"))] == ["op-new"]
    assert [r[4] for r in table_rows(page(area, "/activity?module=flow&days=90"))] == [
        "op-new",
        "op-old",
    ]
    doc = page(area, "/activity?module=assist")
    assert table_rows(doc) == []
    assert "In diesem Zeitraum gibt es keine Aktivität." in doc.get_text()


@pytest.mark.concept("MF-18")
def test_modules_without_activity_are_named(area: TestClient, world: World) -> None:
    sign_in(area, world.idp, "anna")
    text = main_text(page(area))
    assert "Assistant, Dokumente und Dateien melden keine Aktivitäten." in text
    assert "In diesem Zeitraum gibt es keine Aktivität." in text


@pytest.mark.concept("MF-18")
@pytest.mark.parametrize(
    "entries",
    [
        [
            {
                "time": "2026-11-20T09:20:00Z",
                "operation_id": "op-1",
                "action": "replace",
                "value": "geheimer Wert",
            }
        ],
        [{"time": "2026-11-20T09:20:00Z", "operation_id": "op 1", "action": "replace"}],
        [{"time": "2026-11-20T09:20:00Z", "operation_id": "op-1", "action": "format_disk"}],
        [{"time": "2026-11-20", "operation_id": "op-1", "action": "replace"}],
    ],
    ids=["value", "bad-id", "bad-action", "bad-time"],
)
def test_an_activity_answer_outside_the_contract_is_dropped(
    area: TestClient, world: World, flow_activity: Activity, entries: list[dict[str, Any]]
) -> None:
    flow_activity.entries[ANNA] = entries
    sign_in(area, world.idp, "anna")
    text = main_text(page(area))
    assert "geheimer Wert" not in text and "format_disk" not in text
    assert "Abläufe ist gerade nicht erreichbar" in text


@pytest.mark.concept("MF-18")
def test_an_unreachable_module_is_named(area: TestClient, world: World) -> None:
    sign_in(area, world.idp, "anna")
    world.net.down.add("flow-api")
    text = main_text(page(area))
    assert "Abläufe ist gerade nicht erreichbar" in text


# -- boundary: the page takes no person and nothing unknown -------------------------------


@pytest.mark.concept("ME-32", "ME-34-A1")
@pytest.mark.parametrize(
    "query",
    ["sub=" + BEN, "days=8", "days=abc", "module=unknown", "days=7&days=30", "module=" + "x" * 200],
)
def test_unknown_or_bad_parameters_are_refused(area: TestClient, world: World, query: str) -> None:
    sign_in(area, world.idp, "anna")
    r = area.get("/activity?" + query)
    assert r.status_code == 400
    assert BEN not in r.text


def test_the_page_needs_a_session(area: TestClient) -> None:
    r = area.get("/activity")
    assert r.status_code == 303
    assert r.headers["location"] == "/auth/login?next=%2Factivity"


@pytest.mark.concept("ME-35-A1", "PLT-64-A4")
def test_no_token_value_or_period_reaches_the_logs(
    area: TestClient,
    world: World,
    audit: AuditStandIn,
    flow_activity: Activity,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    audit.reads[ANNA] = [read_row(ago(hours=2), "2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z")]
    flow_activity.entries[ANNA] = [entry(ago(hours=1), "replace", "op-77", group="notifications")]
    sign_in(area, world.idp, "anna")
    page(area)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert world.idp.issued
    assert_no_jwt_in_text(logged, issued=world.idp.issued)
    period = ("2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z", "2026-10-01", "2026-10-31")
    assert_values_absent_in_text(logged, (*period, "op-77"), what="log")
    assert "op=me_reads result=ok" in logged
    assert "op=activity result=ok" in logged


def test_a_missing_ca_file_switches_the_section_off(
    world: World, audit: AuditStandIn, tmp_path: Path
) -> None:
    # The client key and certificate load (they also sign the audit hand-over);
    # without the CA of papaia-audit the reads cannot be checked and are not made.
    folder = client_files(tmp_path / "client")
    (folder / "ca.crt").unlink()
    settings = make_settings(world.config_dir, audit_url=AUDIT_URL, audit_client_dir=folder)
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        text = main_text(page(c))
    assert "Diese Installation zeigt nicht an, wer die Aufzeichnungen" in text
    assert audit.calls == []


def test_a_missing_client_certificate_refuses_the_start(world: World, tmp_path: Path) -> None:
    settings = make_settings(
        world.config_dir, audit_url=AUDIT_URL, audit_client_dir=tmp_path / "missing"
    )
    with pytest.raises(SystemExit, match="audit"):
        create_app(settings, transport=world.net)


@pytest.mark.parametrize("url", ["http://papaia-audit:8443", "ftp://x", "https://"])
def test_the_audit_address_must_be_https(url: str) -> None:
    env = {
        "ME_OIDC_ISSUER": "https://idp.test/realms/papaia",
        "ME_OIDC_CLIENT_SECRET": "stand-in",
        "ME_SESSION_SECRET": "s" * 40,
        "ME_PUBLIC_URL": PUBLIC_URL,
        "ME_AUDIT_URL": url,
    }
    with pytest.raises(SystemExit):
        Settings.from_env(env)


def test_the_audit_settings_are_read_from_the_environment(tmp_path: Path) -> None:
    env = {
        "ME_OIDC_ISSUER": "https://idp.test/realms/papaia",
        "ME_OIDC_CLIENT_SECRET": "stand-in",
        "ME_SESSION_SECRET": "s" * 40,
        "ME_PUBLIC_URL": PUBLIC_URL,
        "PAPAIA_CONFIG_DIR": str(tmp_path),
        "ME_AUDIT_URL": AUDIT_URL + "/",
        "ME_AUDIT_CLIENT_DIR": str(tmp_path / "client"),
    }
    s = Settings.from_env(env)
    assert s.audit_url == AUDIT_URL
    assert s.audit_client_folder == tmp_path / "client"
    assert Settings.from_env({**env, "ME_AUDIT_URL": ""}).audit_url is None
    # The folder is named, never guessed: its key also signs the audit hand-over.
    with pytest.raises(SystemExit, match="ME_AUDIT_CLIENT_DIR"):
        Settings.from_env({**env, "ME_AUDIT_CLIENT_DIR": ""})


# -- the person's operations from the audit service (papaia-kit#105) -----------------------


@pytest.mark.concept("MF-18")
def test_operations_from_the_audit_service_join_the_list_newest_first(
    example_catalog: None,
    area: TestClient,
    world: World,
    audit: AuditStandIn,
    flow_activity: Activity,
) -> None:
    newest, middle, oldest = ago(minutes=2), ago(hours=3), ago(days=2)
    flow_activity.entries[ANNA] = [
        entry(middle, "replace", "op-1", group="notifications", correlation_id="c-module"),
    ]
    audit.operations[ANNA] = [
        operation(newest, "c-note", object_type="document", data_class="confidential"),
        operation(oldest, "c-upload", operation="upload_document", result="denied"),
    ]
    sign_in(area, world.idp, "anna")
    rows = table_rows(page(area))
    assert [r[4] for r in rows] == ["c-note", "c-module", "c-upload"]
    # Titles of the catalog entry and its operation, with the effect, or the result
    # when it is not carried out; no link.
    assert rows[0][1] == "Dokumente" and rows[0][2] == "Notiz anfügen: Geändert"
    assert rows[2][2] == "Dokument ablegen: nicht gespeichert (keine Berechtigung)"
    assert rows[0][3] == "Sie"
    assert " ".join(shown(newest)) in rows[0][0]
    doc = page(area)
    assert doc.select("main table a") == []
    # One page of at most 100, with the token for papaia-audit; never a person.
    assert audit.operation_calls
    assert all(c["query"] == "limit=100" and c["auth"] == "Bearer " for c in audit.operation_calls)


@pytest.mark.concept("MF-18")
def test_an_operation_of_a_module_entry_is_shown_once(
    example_catalog: None,
    area: TestClient,
    world: World,
    audit: AuditStandIn,
    flow_activity: Activity,
) -> None:
    at = ago(hours=1)
    flow_activity.entries[ANNA] = [
        entry(at, "replace", "op-1", group="notifications", correlation_id="c-same")
    ]
    audit.operations[ANNA] = [operation(at, "c-same")]
    sign_in(area, world.idp, "anna")
    rows = table_rows(page(area))
    assert [r[4] for r in rows] == ["c-same"]
    # The module's entry is kept.
    assert rows[0][1] == "Flow" and rows[0][2].startswith("Benachrichtigungen")


def test_operations_outside_the_period_are_left_out(
    example_catalog: None, area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.operations[ANNA] = [operation(ago(days=40), "c-old")]
    sign_in(area, world.idp, "anna")
    assert table_rows(page(area)) == []
    assert [r[4] for r in table_rows(page(area, "/activity?days=90"))] == ["c-old"]


def test_a_module_filter_leaves_the_operations_out(
    example_catalog: None, area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.operations[ANNA] = [operation(ago(hours=1), "c-note")]
    sign_in(area, world.idp, "anna")
    assert [r[4] for r in table_rows(page(area))] == ["c-note"]
    assert table_rows(page(area, "/activity?module=flow")) == []


def test_without_the_catalog_entry_an_operation_shows_its_ids(
    area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.operations[ANNA] = [operation(ago(hours=1), "c-note", result="error")]
    sign_in(area, world.idp, "anna")
    [row] = table_rows(page(area))
    assert row[1] == "paperless.documents"
    assert row[2] == "add_note: fehlgeschlagen"


@pytest.mark.concept("MF-18")
def test_own_operations_read_in_plain_words_without_double_rows(
    area: TestClient, world: World, audit: AuditStandIn
) -> None:
    """Mein Bereich and the settings store name no titles in the catalog: the area's own
    words, never `me.session`, `prefs` or an operation id; the store's `write_own` of a
    change the area names itself is left out, one that stands alone is kept."""
    at = ago(hours=1)
    own = {"catalog_id": "prefs", "operation": "appearance"}
    audit.operations[ANNA] = [
        operation(at, "c-look", **own),
        operation(at, "c-look", catalog_id="prefs", operation="write_own"),
        operation(ago(hours=2), "c-alone", catalog_id="prefs", operation="write_own"),
        operation(
            ago(hours=3), "c-refused", catalog_id="prefs", operation="write_own", result="denied"
        ),
        operation(
            ago(hours=4), "c-out", catalog_id="me.session", operation="logout", effect="delete"
        ),
        operation(ago(hours=5), "c-bar", catalog_id="me.session", operation="sidebar"),
        operation(ago(hours=6), "c-fail", result="error", **own),
        operation(ago(hours=7), "c-mcp", catalog_id="work", operation="approve_mcp_server"),
    ]
    sign_in(area, world.idp, "anna")
    rows = table_rows(page(area))
    assert [(r[1], r[2], r[4]) for r in rows] == [
        ("Mein Bereich", "Erscheinungsbild geändert", "c-look"),
        ("Mein Bereich", "Einstellungen gespeichert", "c-alone"),
        (
            "Mein Bereich",
            "Einstellungen speichern: nicht gespeichert (keine Berechtigung)",
            "c-refused",
        ),
        ("Mein Bereich", "Abgemeldet", "c-out"),
        ("Mein Bereich", "Seitenleiste ein- oder ausgeklappt", "c-bar"),
        ("Mein Bereich", "Erscheinungsbild ändern: fehlgeschlagen", "c-fail"),
        ("work", "Anbindung freigeschaltet", "c-mcp"),
    ]


@pytest.mark.concept("MF-18")
def test_the_filter_offers_my_area_and_shows_its_operations(
    example_catalog: None, area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.operations[ANNA] = [
        operation(ago(hours=1), "c-note"),
        operation(ago(hours=2), "c-look", catalog_id="prefs", operation="appearance"),
    ]
    sign_in(area, world.idp, "anna")
    doc = page(area)
    options = {o["value"]: o.get_text(strip=True) for o in doc.select("#activity-module option")}
    assert options["me"] == "Mein Bereich"
    assert options["paperless.documents"] == "Dokumente"
    assert [r[4] for r in table_rows(page(area, "/activity?module=me"))] == ["c-look"]
    assert [r[4] for r in table_rows(page(area, "/activity?module=paperless.documents"))] == [
        "c-note"
    ]


def test_another_persons_operations_are_not_shown(
    example_catalog: None, area: TestClient, world: World, audit: AuditStandIn
) -> None:
    audit.operations[ANNA] = [operation(ago(hours=1), "c-anna")]
    sign_in(area, world.idp, "ben")
    assert "c-anna" not in page(area).get_text()


@pytest.mark.parametrize(
    "answer",
    [
        {"operations": [operation(ago(hours=1), "c-x", source="work")], "next_page_token": None},
        {
            "operations": [operation(ago(hours=1), "c-x", object_id="Vertrag Müller")],
            "next_page_token": None,
        },
        {"operations": [operation(ago(hours=1), "c-x", effect="read")], "next_page_token": None},
        {"operations": [operation(ago(hours=1), "c-x", result="maybe")], "next_page_token": None},
        {
            "operations": [{**operation(ago(hours=1), "c-x"), "time": "2026-12-01T09:00:00Z"}],
            "next_page_token": None,
        },
        {"operations": [operation(ago(hours=1), "c-x")]},
        {"operations": [operation(ago(hours=1), "c-x")] * 101, "next_page_token": None},
        ["not", "an", "object"],
    ],
    ids=["source", "object-id", "read", "result", "no-millis", "no-token", "too-many", "list"],
)
@pytest.mark.usefixtures("example_catalog")
def test_an_operations_answer_outside_the_contract_is_not_shown(
    area: TestClient,
    world: World,
    audit: AuditStandIn,
    flow_activity: Activity,
    answer: Any,
) -> None:
    flow_activity.entries[ANNA] = [entry(ago(hours=2), "replace", "op-1", group="notifications")]
    audit.raw_operations = answer
    sign_in(area, world.idp, "anna")
    doc = page(area)
    text = main_text(doc)
    assert "c-x" not in text and "Vertrag Müller" not in text
    # The module entries stay; a note says the operations are missing.
    assert [r[4] for r in table_rows(doc)] == ["op-1"]
    assert "lassen sich gerade nicht abrufen" in text


def test_an_unreachable_audit_service_leaves_the_module_entries_with_a_note(
    area: TestClient, world: World, audit: AuditStandIn, flow_activity: Activity
) -> None:
    flow_activity.entries[ANNA] = [entry(ago(hours=2), "replace", "op-1", group="notifications")]
    audit.operations_down = True
    sign_in(area, world.idp, "anna")
    doc = page(area)
    assert [r[4] for r in table_rows(doc)] == ["op-1"]
    assert (
        "Änderungen, die Sie über andere Module vorgenommen haben, etwa im Chat, lassen sich "
        "gerade nicht abrufen" in main_text(doc)
    )


def test_a_cut_list_of_operations_says_so(
    example_catalog: None, area: TestClient, world: World, audit: AuditStandIn
) -> None:
    """Only the first page is read; a period that holds more must not look complete."""
    note = "Hier stehen nur Ihre letzten 2 Änderungen; in diesem Zeitraum gibt es ältere."
    recent = [operation(ago(hours=1), "c-1"), operation(ago(days=2), "c-2")]
    audit.raw_operations = {"operations": recent, "next_page_token": "older"}
    sign_in(area, world.idp, "anna")
    assert note in main_text(page(area))
    # The page read reaches behind the period: nothing of the period is missing.
    old = [operation(ago(hours=1), "c-1"), operation(ago(days=40), "c-2")]
    audit.raw_operations = {"operations": old, "next_page_token": "older"}
    assert "letzten 2 Änderungen" not in main_text(page(area))
    audit.raw_operations = {"operations": recent, "next_page_token": None}
    assert "letzten 2 Änderungen" not in main_text(page(area))


def test_the_empty_list_says_what_will_appear(area: TestClient, world: World) -> None:
    sign_in(area, world.idp, "anna")
    text = main_text(page(area))
    assert "In diesem Zeitraum gibt es keine Aktivität." in text
    assert "Reines Lesen erscheint nicht." in text
    assert "lassen sich gerade nicht abrufen" not in text


def test_the_operations_are_logged_without_values(
    area: TestClient, world: World, audit: AuditStandIn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    audit.operations[ANNA] = [operation(ago(hours=1), "c-note", object_type="document")]
    sign_in(area, world.idp, "anna")
    page(area)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "op=me_operations result=ok" in logged
    assert_values_absent_in_text(logged, ("c-note", "add_note"), what="log")
