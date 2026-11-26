"""The client of the connection registry: accounts, mandates, uses, ending a mandate.

ME-13 (A2, A4), PLT-53, MF-16, KE-05. Mein Bereich reads the signed-in
person's accounts, mandates and uses from the registry and ends a mandate,
always with the person's own token exchanged for exactly `papaia-connections`
and over mutual TLS with the area's client certificate. Without the catalog
entry `connections` nothing is called. Every check runs against stand-ins: a
registry stand-in on the stand-in network and, for the handshake, one behind
real TLS on 127.0.0.1; the run against the reference stack is listed in the
pull request.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from papaia_kit.errors import ErrorClass
from value_checks import assert_values_absent

from app.audit import AuditLog
from app.auth.session import Session
from app.config import Settings, connections_tls
from app.core.connection_registry import (
    AUDIENCE,
    MAX_ACCOUNTS,
    MAX_LABEL,
    MAX_SERVICES,
    Account,
    RegistryClient,
    RegistryError,
    RegistryOff,
    parse_accounts,
    parse_mandates,
    parse_uses,
    valid_id,
)
from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, make_settings, sign_in
from standins.connections import StandInRegistry
from standins.idp import PEOPLE
from standins.pki import Pki, make_pki
from standins.tls_registry import tls_registry

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
ACCOUNT_A = "4c1d0e9a7f2b4d0e9a7f2b4d0e9a7f2b"
ACCOUNT_B = "9b8a7c6d5e4f40318a7c6d5e4f403182"
HOST = "connections"
ADDRESS = f"https://{HOST}:8443"


def registry_entry(address: str = ADDRESS, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": "connections",
        "provider": "core:connections",
        "version": "0.1.0",
        "kind": "rest",
        "state": "running",
        "trust": "platform",
        "title": {"de": "Verbindungen", "en": "Connections"},
        "address": address,
        "audience": AUDIENCE,
        "identity": ["person", "service"],
        "operations": [],
    }
    entry.update(extra)
    entry["content_hash"] = content_hash(entry)
    return entry


def catalog_doc(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-24T10:00:00Z",
        "addon_api": 9,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": list(entries),
        "models": [],
    }


def services_of(entries: tuple[dict[str, Any], ...]) -> Any:
    return parse_services(json.dumps(catalog_doc(*entries)).encode())


def write_catalog(config_dir: Path, *entries: dict[str, Any]) -> None:
    platform = config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    (platform / "services.json").write_text(json.dumps(catalog_doc(*entries)), encoding="utf-8")


def tls_settings(settings: Settings, pki: Pki) -> Settings:
    return dataclasses.replace(
        settings,
        connections_ca_file=pki.ca,
        connections_cert_file=pki.client_cert,
        connections_key_file=pki.client_key,
    )


ACCOUNTS = [
    {
        "id": ACCOUNT_A,
        "label": "Postfach Vertrieb",
        "username": "vertrieb",
        "path": "/INBOX",
        "owner": ANNA,
        "services": ["flow", "assist"],
        "target": {
            "id": "mail-intern",
            "protocol": "imap",
            "host": "mail.example.test",
            "port": 993,
            "tls": True,
            "max_class": "internal",
            "state": "approved",
        },
    }
]
MANDATES = [
    {"account": ACCOUNT_A, "service": "flow", "expires_at": "2027-02-01T00:00:00Z"},
    {"account": ACCOUNT_A, "service": "assist", "expires_at": ""},
]
USES = [
    {"service": "flow", "account": ACCOUNT_A, "at": "2026-11-24T09:30:00Z"},
    {"service": "flow", "account": ACCOUNT_A, "at": "2026-11-23T08:00:00Z"},
    {"service": "assist", "account": ACCOUNT_A, "at": "2026-11-22T07:15:00Z"},
]
BEN_ACCOUNTS = [
    {
        "id": ACCOUNT_B,
        "label": "Bens Ablage",
        "username": "ben",
        "path": "",
        "owner": BEN,
        "services": ["flow"],
        "target": {"id": "dms", "protocol": "https", "host": "dms.example.test"},
    }
]


@pytest.fixture
def pki(tmp_path: Path) -> Pki:
    return make_pki(tmp_path / "pki")


@pytest.fixture
def registry(world: World, pki: Pki) -> StandInRegistry:
    stand_in = StandInRegistry(
        world.idp,
        accounts={ANNA: [dict(a) for a in ACCOUNTS], BEN: [dict(a) for a in BEN_ACCOUNTS]},
        mandates={
            ANNA: [dict(m) for m in MANDATES],
            BEN: [{"account": ACCOUNT_B, "service": "flow", "expires_at": ""}],
        },
        uses={ANNA: [dict(u) for u in USES]},
    )
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir, registry_entry())
    world.settings = tls_settings(world.settings, pki)
    return stand_in


@pytest.fixture
def app_client(world: World, registry: StandInRegistry) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        yield c


def session_of(client: TestClient, sub: str) -> Session:
    store = client.app.state.sessions  # type: ignore[attr-defined]
    found: list[Session] = [s for s in store.all() if s.sub == sub]
    assert len(found) == 1
    return found[0]


def reg(client: TestClient) -> RegistryClient:
    return client.app.state.connection_registry  # type: ignore[attr-defined,no-any-return]


def registry_requests(world: World) -> list[Any]:
    return [r for r in world.net.seen if r.url.host == HOST]


# --- reads ------------------------------------------------------------------


def test_reads_the_accounts_mandates_and_uses_of_the_signed_in_person(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    sign_in(app_client, world.idp, "anna")
    session = session_of(app_client, ANNA)
    overview = app_client.portal.call(reg(app_client).overview, session)  # type: ignore[union-attr]
    assert overview.accounts == (
        Account(
            id=ACCOUNT_A,
            label="Postfach Vertrieb",
            target="mail-intern",
            services=("flow", "assist"),
        ),
    )
    by_service = {m.service: m for m in overview.mandates}
    assert set(by_service) == {"flow", "assist"}
    assert by_service["flow"].ends_at == datetime(2027, 2, 1, tzinfo=UTC)
    assert by_service["assist"].ends_at is None
    # Last use per account and service, from the person's uses.
    assert by_service["flow"].last_used_at == datetime(2026, 11, 24, 9, 30, tzinfo=UTC)
    assert by_service["assist"].last_used_at == datetime(2026, 11, 22, 7, 15, tzinfo=UTC)
    assert [(u.service, u.at.day) for u in overview.uses] == [
        ("flow", 24),
        ("flow", 23),
        ("assist", 22),
    ]
    paths = sorted(a.path for a in registry.asked)
    assert paths == ["/api/v1/me/accounts", "/api/v1/me/mandates", "/api/v1/me/uses"]


def test_the_exchange_asks_for_exactly_the_registry_audience(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    sign_in(app_client, world.idp, "anna")
    session = session_of(app_client, ANNA)
    app_client.portal.call(reg(app_client).accounts, session)  # type: ignore[union-attr]
    exchanges = [e for e in world.idp.exchanges if "papaia-connections" in e["scope"]]
    assert len(exchanges) == 1
    assert exchanges[0]["audience"] == "papaia-connections"
    assert [s for s in exchanges[0]["scope"].split() if s.startswith("aud-")] == [
        "aud-papaia-connections"
    ]
    asked = registry.asked[-1]
    assert asked.aud == "papaia-connections"
    assert asked.azp == "papaia-me"
    assert asked.sub == ANNA
    assert asked.correlation_id


def test_without_the_catalog_entry_nothing_is_called(world: World, pki: Pki) -> None:
    stand_in = StandInRegistry(world.idp, accounts={ANNA: ACCOUNTS})
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir)  # a catalog without `connections`
    settings = tls_settings(world.settings, pki)
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        session = session_of(c, ANNA)
        client = reg(c)
        assert client.available() is False
        for read in (client.accounts, client.mandates, client.uses, client.overview):
            with pytest.raises(RegistryOff):
                c.portal.call(read, session)  # type: ignore[union-attr]
        with pytest.raises(RegistryOff):
            c.portal.call(client.end_mandate, session, ACCOUNT_A, "flow")  # type: ignore[union-attr]
    assert registry_requests(world) == []
    assert stand_in.asked == []
    assert not [e for e in world.idp.exchanges if "papaia-connections" in e["scope"]]


def test_without_any_catalog_nothing_is_called(world: World, pki: Pki) -> None:
    settings = tls_settings(world.settings, pki)
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        assert reg(c).available() is False
    assert registry_requests(world) == []


@pytest.mark.parametrize(
    "entry",
    [
        registry_entry(audience="papaia-other"),
        registry_entry(address="http://connections:8080"),
        registry_entry(identity=["service"]),
        registry_entry(kind="mcp", standard_operations=[]),
    ],
    ids=["other-audience", "plain-http", "no-person", "other-kind"],
)
def test_an_entry_the_client_cannot_use_is_off(
    world: World, pki: Pki, entry: dict[str, Any]
) -> None:
    write_catalog(world.config_dir, entry)
    client = RegistryClient(
        tls_settings(world.settings, pki),
        keeper=None,  # type: ignore[arg-type]
        audit=AuditLog("papaia-me"),
        catalog=lambda: services_of((entry,)),
        transport=world.net,
    )
    assert client.endpoint() is None
    assert client.available() is False


def test_a_stopped_registry_is_unavailable_without_a_request(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    write_catalog(world.config_dir, registry_entry(state="stopped"))
    client = RegistryClient(
        world.settings,
        keeper=app_client.app.state.connection_registry.keeper,  # type: ignore[attr-defined]
        audit=AuditLog("papaia-me"),
        catalog=lambda: services_of((registry_entry(state="stopped"),)),
        transport=world.net,
    )
    sign_in(app_client, world.idp, "anna")
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(client.accounts, session_of(app_client, ANNA))  # type: ignore[union-attr]
    assert caught.value.envelope.error_class is ErrorClass.UPSTREAM_UNAVAILABLE
    assert registry.asked == []


def test_unknown_and_oversized_fields_are_dropped() -> None:
    long_label = "x" * (MAX_LABEL + 1)
    payload = {
        "accounts": [
            {
                **ACCOUNTS[0],
                "secret": {"password": "never-shown"},
                "extra": "ignored",
                "services": ["flow", "bad id", 7, "s" * 65],
            },
            {"id": ACCOUNT_B, "label": long_label, "services": "flow", "target": "dms"},
            {"id": "../etc", "label": "bad id", "services": []},
            "not an object",
        ],
        "next": "ignored",
    }
    accounts = parse_accounts(payload)
    assert accounts == (
        Account(ACCOUNT_A, "Postfach Vertrieb", "mail-intern", ("flow",)),
        Account(ACCOUNT_B, None, None, ()),
    )
    assert "never-shown" not in repr(accounts)
    many = {"accounts": [{"id": f"a{i}", "services": []} for i in range(MAX_ACCOUNTS + 5)]}
    assert len(parse_accounts(many)) == MAX_ACCOUNTS
    services = {"accounts": [{"id": "a", "services": [f"s{i}" for i in range(MAX_SERVICES + 3)]}]}
    assert len(parse_accounts(services)[0].services) == MAX_SERVICES


def test_mandates_and_uses_outside_the_contract_are_dropped() -> None:
    mandates = parse_mandates(
        {
            "mandates": [
                {"account": ACCOUNT_A, "service": "flow", "expires_at": "", "token": "t"},
                {"account": ACCOUNT_A, "service": "assist", "expires_at": "not a time"},
                {"account": "a b", "service": "flow", "expires_at": ""},
                {
                    "account": ACCOUNT_A,
                    "service": "data",
                    "expires_at": "2027-01-01T00:00:00+00:00",
                    "granted_at": "2026-11-01T00:00:00Z",
                    "last_used_at": "2026-11-20T00:00:00Z",
                },
                {"account": ACCOUNT_A, "service": "naive", "expires_at": "2027-01-01T00:00:00"},
            ]
        }
    )
    assert [(m.service, m.ends_at) for m in mandates] == [
        ("flow", None),
        ("assist", None),
        ("data", datetime(2027, 1, 1, tzinfo=UTC)),
        ("naive", None),
    ]
    assert mandates[2].granted_at == datetime(2026, 11, 1, tzinfo=UTC)
    assert mandates[2].last_used_at == datetime(2026, 11, 20, tzinfo=UTC)
    uses = parse_uses(
        {
            "uses": [
                {"service": "flow", "account": ACCOUNT_A, "at": "2026-11-24T09:30:00Z"},
                {"service": "flow", "account": ACCOUNT_A, "at": "yesterday"},
                {"service": "", "account": ACCOUNT_A, "at": "2026-11-24T09:30:00Z"},
                {"service": "flow", "account": ACCOUNT_A, "at": "2026-11-24T09:30:00Z", "x": 1},
            ]
        }
    )
    assert len(uses) == 2


@pytest.mark.parametrize(
    "answer",
    [
        (200, ["not", "an", "object"]),
        (200, {"something": []}),
        (200, {"accounts": "no list"}),
        (500, {"broken": True}),
    ],
    ids=["list", "other-key", "no-list", "no-envelope"],
)
def test_an_answer_outside_the_contract_is_an_error(
    world: World, registry: StandInRegistry, app_client: TestClient, answer: tuple[int, Any]
) -> None:
    registry.answer["/api/v1/me/accounts"] = answer
    sign_in(app_client, world.idp, "anna")
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(reg(app_client).accounts, session_of(app_client, ANNA))  # type: ignore[union-attr]
    assert caught.value.envelope.error_class in (
        ErrorClass.CONTRACT_MISMATCH,
        ErrorClass.INTERNAL_ERROR,
    )


def test_an_oversized_answer_is_an_error(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    size = world.settings.max_response_bytes
    registry.answer["/api/v1/me/accounts"] = (200, {"accounts": [], "pad": "x" * size})
    sign_in(app_client, world.idp, "anna")
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(reg(app_client).accounts, session_of(app_client, ANNA))  # type: ignore[union-attr]
    assert caught.value.envelope.error_class is ErrorClass.CONTRACT_MISMATCH


def test_an_unreachable_registry_is_upstream_unavailable(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    world.net.down.add(HOST)
    sign_in(app_client, world.idp, "anna")
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(reg(app_client).uses, session_of(app_client, ANNA))  # type: ignore[union-attr]
    assert caught.value.envelope.error_class is ErrorClass.UPSTREAM_UNAVAILABLE


# --- ending a mandate -------------------------------------------------------


@pytest.mark.parametrize("status", [204, 404])
def test_ending_a_mandate_succeeds_on_204_and_404_with_one_audit_row(
    world: World,
    registry: StandInRegistry,
    app_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    registry.status = status
    sign_in(app_client, world.idp, "anna")
    caplog.set_level(logging.INFO, logger="papaia.audit")
    caplog.clear()
    cid = app_client.portal.call(  # type: ignore[union-attr]
        reg(app_client).end_mandate, session_of(app_client, ANNA), ACCOUNT_A, "flow"
    )
    asked = registry.asked[-1]
    assert (asked.method, asked.path) == ("DELETE", f"/api/v1/me/mandates/{ACCOUNT_A}/flow")
    assert asked.correlation_id == cid
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "end_mandate"]
    assert len(rows) == 1
    row = rows[0]
    assert row["result"] == "allowed"
    assert row["effect"] == "delete"
    assert row["sub"] == ANNA
    assert row["catalog_id"] == "connections"
    assert row["correlation_id"] == cid
    assert row["object_ref"] == {"type": "mandate", "id": ACCOUNT_A}
    assert_values_absent(row, ("Postfach",))


def test_ending_a_mandate_removes_it_at_the_registry(
    world: World, registry: StandInRegistry, app_client: TestClient
) -> None:
    sign_in(app_client, world.idp, "anna")
    session = session_of(app_client, ANNA)
    app_client.portal.call(reg(app_client).end_mandate, session, ACCOUNT_A, "flow")  # type: ignore[union-attr]
    left = app_client.portal.call(reg(app_client).mandates, session)  # type: ignore[union-attr]
    # The other module keeps its mandate (ME-13-A2).
    assert [(m.account, m.service) for m in left] == [(ACCOUNT_A, "assist")]


@pytest.mark.parametrize(
    ("status", "error_class"),
    [
        (403, ErrorClass.FORBIDDEN_OR_NOT_FOUND),
        (401, ErrorClass.UNAUTHENTICATED),
        (409, ErrorClass.CONFLICT),
        (500, ErrorClass.INTERNAL_ERROR),
        (502, ErrorClass.UPSTREAM_UNAVAILABLE),
        (503, ErrorClass.UPSTREAM_UNAVAILABLE),
    ],
)
def test_ending_a_mandate_fails_on_every_other_answer_without_an_audit_row(
    world: World,
    registry: StandInRegistry,
    app_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    *,
    status: int,
    error_class: ErrorClass,
) -> None:
    registry.status = status
    sign_in(app_client, world.idp, "anna")
    caplog.set_level(logging.INFO, logger="papaia.audit")
    caplog.clear()
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(  # type: ignore[union-attr]
            reg(app_client).end_mandate, session_of(app_client, ANNA), ACCOUNT_A, "flow"
        )
    assert caught.value.envelope.error_class is error_class
    assert caught.value.envelope.correlation_id == registry.asked[-1].correlation_id
    assert [r for r in audit_rows(caplog) if r.get("operation") == "end_mandate"] == []


@pytest.mark.parametrize(
    ("account", "service"),
    [
        ("../accounts", "flow"),
        (ACCOUNT_A, "flow/../x"),
        ("", "flow"),
        (ACCOUNT_A, ""),
        ("a" * 65, "flow"),
        (ACCOUNT_A, "fl ow"),
        (ACCOUNT_A, "flow%2F"),
        (ACCOUNT_A + "\n", "flow"),
        (7, "flow"),
        (ACCOUNT_A, None),
    ],
)
def test_the_path_is_built_from_validated_ids_only(
    world: World,
    registry: StandInRegistry,
    app_client: TestClient,
    caplog: pytest.LogCaptureFixture,
    *,
    account: Any,
    service: Any,
) -> None:
    sign_in(app_client, world.idp, "anna")
    caplog.set_level(logging.INFO, logger="papaia.audit")
    caplog.clear()
    before = len(registry_requests(world))
    with pytest.raises(RegistryError) as caught:
        app_client.portal.call(  # type: ignore[union-attr]
            reg(app_client).end_mandate, session_of(app_client, ANNA), account, service
        )
    assert caught.value.envelope.error_class is ErrorClass.INVALID_INPUT
    assert len(registry_requests(world)) == before
    assert [r for r in audit_rows(caplog) if r.get("operation") == "end_mandate"] == []


def test_valid_ids() -> None:
    assert valid_id(ACCOUNT_A)
    assert valid_id("flow")
    assert valid_id("papaia-flow.runner_1")
    for bad in ("", "-x", ".x", "a/b", "a b", "a" * 65, "ä", None, 1):
        assert not valid_id(bad)


# --- isolation (ME-13-A4) ---------------------------------------------------


def test_the_token_of_one_person_never_reaches_a_request_for_another(
    world: World, registry: StandInRegistry
) -> None:
    app = create_app(world.settings, transport=world.net)
    with (
        TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as anna,
        TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as ben,
    ):
        sign_in(anna, world.idp, "anna")
        sign_in(ben, world.idp, "ben")
        client = reg(anna)
        anna_session, ben_session = session_of(anna, ANNA), session_of(anna, BEN)
        start = len(registry.asked)
        a = anna.portal.call(client.overview, anna_session)  # type: ignore[union-attr]
        anna_asked = registry.asked[start:]
        start = len(registry.asked)
        b = ben.portal.call(client.overview, ben_session)  # type: ignore[union-attr]
        ben_asked = registry.asked[start:]
        assert {x.sub for x in anna_asked} == {ANNA}
        assert {x.sub for x in ben_asked} == {BEN}
        assert [x.id for x in a.accounts] == [ACCOUNT_A]
        assert [x.id for x in b.accounts] == [ACCOUNT_B]
        assert b.uses == ()
        assert all(m.account == ACCOUNT_B for m in b.mandates)
        # Ben naming Anna's account ends nothing of hers.
        ben.portal.call(client.end_mandate, ben_session, ACCOUNT_A, "flow")  # type: ignore[union-attr]
        assert registry.asked[-1].sub == BEN
        assert {(m["account"], m["service"]) for m in registry.mandates[ANNA]} == {
            (ACCOUNT_A, "flow"),
            (ACCOUNT_A, "assist"),
        }
        # Nothing names a person in a request: the registry answers for the token.
        for request in registry_requests(world):
            # Kept as a substring check: a fixed person id no clock or random id can spell.
            assert ANNA not in str(request.url)
            assert BEN not in str(request.url)


# --- mutual TLS -------------------------------------------------------------


class _Keeper:
    """Hands out a fixed token and records the audiences asked for."""

    def __init__(self) -> None:
        self.audiences: list[str] = []

    async def module_token(self, session: Session, audience: str) -> str:
        self.audiences.append(audience)
        return "stand-in-token"


def _person() -> Session:
    return Session(
        id="s1",
        sub=ANNA,
        name="Anna",
        created=0.0,
        seen=0.0,
        auth_time=0,
        refresh_token="r",
        access_token="a",
        access_expires_at=0.0,
    )


def _direct(settings: Settings, address: str) -> tuple[RegistryClient, _Keeper]:
    keeper = _Keeper()
    entry = registry_entry(address=address)
    client = RegistryClient(
        settings,
        keeper=keeper,  # type: ignore[arg-type]
        audit=AuditLog("papaia-me"),
        catalog=lambda: services_of((entry,)),
    )
    return client, keeper


def test_the_client_certificate_is_presented(tmp_path: Path, pki: Pki) -> None:
    settings = tls_settings(make_settings(tmp_path), pki)
    with tls_registry(pki) as (address, peers):
        client, keeper = _direct(settings, address)
        assert asyncio.run(client.accounts(_person())) == ()
    assert peers == ["me-web"]
    assert keeper.audiences == ["papaia-connections"]


def test_without_the_client_certificate_no_request_is_made(
    tmp_path: Path, pki: Pki, caplog: pytest.LogCaptureFixture
) -> None:
    settings = dataclasses.replace(
        tls_settings(make_settings(tmp_path), pki), connections_key_file=tmp_path / "missing.key"
    )
    with tls_registry(pki) as (address, peers):
        client, keeper = _direct(settings, address)
        with pytest.raises(RegistryError) as caught:
            asyncio.run(client.accounts(_person()))
    assert caught.value.envelope.error_class is ErrorClass.UPSTREAM_UNAVAILABLE
    assert peers == []
    assert keeper.audiences == []
    # Kept as a substring check: key material has no clock- or id-derived look-alike.
    assert "PRIVATE KEY" not in caplog.text


def test_a_registry_outside_the_platform_ca_is_refused(tmp_path: Path, pki: Pki) -> None:
    settings = dataclasses.replace(
        tls_settings(make_settings(tmp_path), pki), connections_ca_file=pki.other_ca
    )
    with tls_registry(pki) as (address, peers):
        client, _keeper = _direct(settings, address)
        with pytest.raises(RegistryError) as caught:
            asyncio.run(client.accounts(_person()))
    assert caught.value.envelope.error_class is ErrorClass.UPSTREAM_UNAVAILABLE
    assert peers == []


def test_tls_context_needs_all_three_files_and_never_logs_a_key(
    tmp_path: Path, pki: Pki, caplog: pytest.LogCaptureFixture
) -> None:
    settings = tls_settings(make_settings(tmp_path), pki)
    assert connections_tls(settings) is not None
    assert connections_tls(dataclasses.replace(settings, connections_cert_file=None)) is None
    # A key in place of the CA file is refused, and its content is not logged.
    wrong = dataclasses.replace(settings, connections_ca_file=pki.client_key)
    caplog.set_level(logging.DEBUG)
    assert connections_tls(wrong) is None
    key_text = pki.client_key.read_text(encoding="ascii")
    body = key_text.splitlines()[1]
    # Kept as a substring check: key material has no clock- or id-derived look-alike.
    assert body not in caplog.text


def test_the_settings_are_read_from_the_environment(tmp_path: Path) -> None:
    env = {
        "ME_OIDC_ISSUER": "https://id.test/realms/papaia",
        "ME_OIDC_CLIENT_SECRET": "stand-in-client-secret",
        "ME_SESSION_SECRET": "stand-in-session-key-of-at-least-32-bytes",
        "ME_PUBLIC_URL": "https://me.test",
        "PAPAIA_CONFIG_DIR": str(tmp_path),
        "ME_CONNECTIONS_CA_FILE": "/run/papaia/tls/ca.crt",
        "ME_CONNECTIONS_CERT_FILE": "/run/papaia/tls/client.crt",
        "ME_CONNECTIONS_KEY_FILE": "/run/papaia/tls/client.key",
    }
    s = Settings.from_env(env)
    assert s.connections_ca_file == Path("/run/papaia/tls/ca.crt")
    assert s.connections_cert_file == Path("/run/papaia/tls/client.crt")
    assert s.connections_key_file == Path("/run/papaia/tls/client.key")
    assert "client.key" not in repr(s)
