"""Calls to the modules: trusted certificate authorities and no plain http under kritis.

The area trusts the platform CA (`ME_MODULE_CA_FILE`, else `SSL_CERT_FILE`) and
the public CA files modules place in `personal-settings/module-ca/` (contract,
"Transport"). A module declared with `scheme: http` is called over http only
while the security profile is not `kritis`. The TLS test runs a local https
server with a certificate of a test CA; no live module is involved.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import ssl
import threading
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from test_config import CORE_ENV
from test_golden_modules import Keeper, session

from app.config import Settings, module_tls
from app.core.modules import ModuleClient, ModuleHttp
from app.core.registry import DataLinks, Endpoint, Module
from conftest import World, sign_in

# -- settings ---------------------------------------------------------------------------


@pytest.mark.concept("3.6")
@pytest.mark.parametrize(
    ("platform", "own", "expected"),
    [
        (None, None, "standard"),
        ("kritis", None, "kritis"),
        ("standard", "kritis", "kritis"),
        # A module may only be stricter than the platform.
        ("kritis", "standard", "kritis"),
    ],
)
def test_the_security_profile_follows_the_platform_and_may_only_be_stricter(
    platform: str | None, own: str | None, expected: str
) -> None:
    env = dict(CORE_ENV)
    if platform:
        env["PAPAIA_SECURITY_PROFILE"] = platform
    if own:
        env["ME_SECURITY_PROFILE"] = own
    assert Settings.from_env(env).security_profile == expected


@pytest.mark.concept("3.6")
def test_an_unknown_security_profile_stops_the_start() -> None:
    with pytest.raises(SystemExit):
        Settings.from_env({**CORE_ENV, "PAPAIA_SECURITY_PROFILE": "lax"})


@pytest.mark.concept("3.6")
def test_the_ca_settings_default_to_the_platform_ca_and_the_registry_folder() -> None:
    s = Settings.from_env({**CORE_ENV, "SSL_CERT_FILE": "/certs/local-ca.crt"})
    assert s.module_ca_file == Path("/certs/local-ca.crt")
    assert s.module_ca_folder == Path("/registry/module-ca")
    s = Settings.from_env(
        {
            **CORE_ENV,
            "SSL_CERT_FILE": "/certs/local-ca.crt",
            "ME_MODULE_CA_FILE": "/certs/other.pem",
            "ME_MODULE_CA_DIR": "/ca",
        }
    )
    assert (s.module_ca_file, s.module_ca_folder) == (Path("/certs/other.pem"), Path("/ca"))
    # Cleared for an external provider: no platform CA file.
    assert Settings.from_env({**CORE_ENV, "SSL_CERT_FILE": ""}).module_ca_file is None


# -- certificates -----------------------------------------------------------------------


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def make_ca(cn: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(_name(cn))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return key, cert


def make_server_cert(
    ca: tuple[ec.EllipticCurvePrivateKey, x509.Certificate], host: str
) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(_name(host))
        .issuer_name(ca[1].subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        .sign(ca[0], hashes.SHA256())
    )
    return key, cert


def pem(cert: x509.Certificate) -> bytes:
    return cert.public_bytes(serialization.Encoding.PEM)


@pytest.fixture
def module_server(tmp_path: Path) -> Iterator[tuple[int, x509.Certificate]]:
    """A https server on 127.0.0.1 named `localhost`, signed by a module's own CA."""
    ca = make_ca("module test CA")
    key, cert = make_server_cert(ca, "localhost")
    (tmp_path / "server.pem").write_bytes(pem(cert))
    (tmp_path / "server.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - name of the base class
            body = b'{"contract": 1, "groups": {}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "server.pem", tmp_path / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1], ca[1]
    finally:
        server.shutdown()
        server.server_close()


def call(settings: Settings, port: int) -> str:
    module = Module(
        api=1,
        module="probe",
        title={"de": "Probe", "en": "Probe"},
        endpoint=Endpoint(
            service="localhost", scheme="https", port=port, base_path="/s", audience="probe"
        ),
        data=DataLinks(summary=None, export=None, erasure="self"),
        groups=(),
    )

    async def go() -> str:
        # The pool the service uses: one client per module, each with its own trust.
        pool = ModuleHttp(settings)
        try:
            client = ModuleClient(settings, pool, Keeper())  # type: ignore[arg-type]
            view = await client.read(session(), module, dt.date.today())
            return view.state
        finally:
            await pool.aclose()

    return asyncio.run(go())


@pytest.mark.concept("3.6")
def test_a_module_signed_by_its_own_ca_is_reached_once_its_ca_is_placed(
    world: World, tmp_path: Path, module_server: tuple[int, x509.Certificate]
) -> None:
    port, ca = module_server
    folder = tmp_path / "module-ca"
    folder.mkdir()
    settings = replace(world.settings, module_ca_file=None, module_ca_dir=folder)
    # Without its CA the certificate is not trusted: the module counts as unreachable.
    assert call(settings, port) == "unreachable"
    (folder / "probe.pem").write_bytes(pem(ca))
    assert call(settings, port) == "ok"


@pytest.mark.concept("3.6")
def test_the_ca_of_another_module_is_not_trusted_for_this_one(
    world: World, tmp_path: Path, module_server: tuple[int, x509.Certificate]
) -> None:
    """A module that places a CA vouches for its own endpoint only: the server signed by
    that CA is not taken as the module `probe`."""
    port, ca = module_server
    folder = tmp_path / "module-ca"
    folder.mkdir()
    (folder / "other.pem").write_bytes(pem(ca))
    settings = replace(world.settings, module_ca_file=None, module_ca_dir=folder)
    assert call(settings, port) == "unreachable"


@pytest.mark.concept("3.6")
def test_each_module_context_holds_the_platform_ca_and_its_own_ca_only(
    world: World, tmp_path: Path
) -> None:
    platform, flow, other = (make_ca(cn)[1] for cn in ("platform CA", "flow CA", "other CA"))
    (tmp_path / "local-ca.crt").write_bytes(pem(platform))
    folder = tmp_path / "module-ca"
    folder.mkdir()
    (folder / "flow.pem").write_bytes(pem(flow))
    (folder / "other.pem").write_bytes(pem(other))
    settings = replace(
        world.settings, module_ca_file=tmp_path / "local-ca.crt", module_ca_dir=folder
    )

    def subjects(module: str) -> set[str]:
        names: set[str] = set()
        for cert in module_tls(settings, module).get_ca_certs(binary_form=True):
            parsed = x509.load_der_x509_certificate(cert)
            for attribute in parsed.subject.get_attributes_for_oid(NameOID.COMMON_NAME):
                names.add(str(attribute.value))
        return names

    assert subjects("flow") == {"platform CA", "flow CA"}
    assert subjects("assist") == {"platform CA"}


@pytest.mark.concept("3.6")
def test_the_platform_ca_file_is_trusted_and_others_are_not(
    world: World, tmp_path: Path, module_server: tuple[int, x509.Certificate]
) -> None:
    port, ca = module_server
    other = make_ca("other CA")[1]
    platform = tmp_path / "local-ca.crt"
    platform.write_bytes(pem(other))
    empty = tmp_path / "none"
    settings = replace(world.settings, module_ca_file=platform, module_ca_dir=empty)
    assert call(settings, port) == "unreachable"
    platform.write_bytes(pem(other) + pem(ca))
    assert call(settings, port) == "ok"


@pytest.mark.concept("3.6")
def test_the_module_context_always_checks_certificate_and_name(
    world: World, tmp_path: Path
) -> None:
    context = module_tls(replace(world.settings, module_ca_file=None, module_ca_dir=tmp_path), "a")
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    # A key in the folder is never read as a CA; a non-certificate file is skipped.
    (tmp_path / "a.pem").write_text("not a certificate\n", encoding="utf-8")
    (tmp_path / "b.key").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    module_tls(replace(world.settings, module_ca_file=None, module_ca_dir=tmp_path), "b")


# -- plain http -------------------------------------------------------------------------


@pytest.mark.concept("3.6")
def test_plain_http_is_used_only_when_declared_and_never_under_kritis(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    # Assist is declared with scheme http, Flow with https (tests/fixtures/registry.yaml).
    client.get("/m/assist/assistant")
    assert world.assist.seen
    world.assist.seen.clear()
    client.app.state.modules.s = replace(world.settings, security_profile="kritis")  # type: ignore[attr-defined]
    page = client.get("/m/assist/assistant")
    assert world.assist.seen == []
    assert "nicht erreichbar" in page.text
    world.flow.seen.clear()
    client.get("/m/flow/notifications")
    assert world.flow.seen
