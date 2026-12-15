"""'Meine Anbindungen' and the rights of the person per connection (MF-16).

ME-12, ME-15, PLT-10. Every connection of the platform catalog appears as a
list row of the same build; the rights come from the connection's own
`describe_access`, asked with the person's token for exactly that connection.
All checks run against stand-ins (an MCP stand-in per connection); the run
against the reference stack is listed in the pull request.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from papaia_kit.errors import ErrorClass

from app.auth.oidc import ModuleTokenError
from app.core.connections import (
    Access,
    Connection,
    ConnectionReader,
    State,
    connections_of,
    rights_of,
)
from conftest import World, sign_in
from standins.idp import CLIENT_ID, PEOPLE
from standins.mcp import SESSION, StandInMcp

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
CONTACT = "IT-Service Musterfirma"
TEAM_WRITE = [
    {"resource_type": "collection", "ids_or_pattern": ["c-team"], "rights": ["read", "write"]}
]
TEAM_READ = [{"resource_type": "collection", "ids_or_pattern": ["c-team"], "rights": ["read"]}]
DOCS_WRITE = [
    {"resource_type": "document", "ids_or_pattern": "*", "rights": ["read", "write", "delete"]}
]


def mcp_entry(entry_id: str, title: str, host: str, audience: str, **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": entry_id,
        "provider": entry_id.split(".", maxsplit=1)[0],
        "version": "1.0.0",
        "kind": "mcp",
        "state": "running",
        "trust": "addon",
        "title": {"de": title, "en": title},
        "address": f"http://{host}:8000/mcp",
        "audience": audience,
        "identity": ["person"],
        "standard_operations": ["describe_access", "check_access"],
        "operations": [],
    }
    entry.update(extra)
    entry["content_hash"] = content_hash(entry)
    return entry


PAPERLESS = mcp_entry(
    "paperless.documents",
    "Archiv",
    "paperless-mcp",
    "mcp-paperless",
    description={"de": "Dokumentenarchiv", "en": "Document archive"},
)
QDRANT = mcp_entry(
    "qdrant.collections",
    "Wissensdatenbank",
    "qdrant-mcp",
    "mcp-qdrant",
    description={"de": "Datenbank", "en": "Database"},
)
PROBE = mcp_entry("probe.echo", "Probe-Anbindung", "probe-mcp", "mcp-probe")


def catalog_doc(*entries: dict[str, Any], mail: str | None = None) -> dict[str, Any]:
    contact = {"name": CONTACT, **({"mail": mail} if mail else {})}
    return {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-22T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": list(entries),
        "models": [],
        "branding": {"name": "Musterfirma", "contact": contact},
    }


def write_catalog(config_dir: Path, *entries: dict[str, Any], mail: str | None = None) -> None:
    platform = config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    doc = catalog_doc(*entries, mail=mail)
    (platform / "services.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def servers(world: World) -> dict[str, StandInMcp]:
    out = {
        "paperless": StandInMcp(world.idp, "mcp-paperless", {ANNA: DOCS_WRITE}),
        "qdrant": StandInMcp(world.idp, "mcp-qdrant", {ANNA: TEAM_READ, BEN: TEAM_READ}),
        "probe": StandInMcp(world.idp, "mcp-probe", {ANNA: TEAM_READ}),
    }
    for host, server in out.items():
        world.net.add(f"{host}-mcp", server.app())
    write_catalog(world.config_dir, PAPERLESS, QDRANT)
    return out


def cards(client: TestClient) -> dict[str, Tag]:
    """The rows of the connections by name (one list row per connection, #88)."""
    r = client.get("/integrations")
    assert r.status_code == 200, r.text
    doc = BeautifulSoup(r.text, "html.parser")
    found = doc.select("main ul.pk-list > li.pk-list-row[data-me-connection]")
    assert len(found) == len(doc.select("[data-me-connection]"))
    return {_primary(c): c for c in found}


def _primary(row: Tag) -> str:
    primary = row.select_one(".pk-list-primary")
    return primary.get_text(strip=True) if primary else ""


def text(card: Tag) -> str:
    return card.get_text(" ", strip=True)


# -- ME-12: every connection appears the same --------------------------------------------


# ME-12-A1
def test_each_catalog_connection_is_a_card_of_the_same_build(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    found = cards(client)
    assert list(found) == ["Archiv", "Wissensdatenbank"]
    for card in found.values():
        labels = [dt.get_text(strip=True) for dt in card.select("dt")]
        assert labels == ["Zustand", "Was darf ich hier?"]
    assert "Dokumentenarchiv" in text(found["Archiv"])
    assert "Verbunden" in text(found["Archiv"])
    # No technical names on the page (ME-12-A5): no server, audience or entry id.
    page = client.get("/integrations").text
    for technical in ("paperless-mcp", "mcp-paperless", "qdrant.collections", "describe_access"):
        assert technical not in page


# ME-12-A2
# ME-12-A3
def test_probe_add_on_appears_and_disappears_with_the_catalog(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    assert "Probe-Anbindung" not in cards(client)
    write_catalog(world.config_dir, PAPERLESS, QDRANT, PROBE)
    world_reload(client)
    probe = cards(client)["Probe-Anbindung"]
    assert "Nur lesen" in text(probe)
    write_catalog(world.config_dir, PAPERLESS, QDRANT)
    world_reload(client)
    assert list(cards(client)) == ["Archiv", "Wissensdatenbank"]


def world_reload(client: TestClient) -> None:
    """The catalog is re-read at most every 30 s; the test does not wait for it."""
    cache = client.app.state.registry  # type: ignore[attr-defined]
    cache.catalog.refresh()


# ME-12-A4
def test_no_access_shows_the_card_without_any_names_of_the_system(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "ben")
    archive = cards(client)["Archiv"]
    assert "Kein Zugang" in text(archive)
    assert f"Sie haben keinen Zugang zu „Archiv“. Zugang erhalten Sie über {CONTACT}." in text(
        archive
    )
    page = client.get("/integrations").text
    assert "c-team" not in page and "document" not in page
    # Without a mail address of the contact point the sentence is the next step.
    assert archive.select_one('a[href^="mailto:"]') is None


def test_no_access_offers_a_prepared_request_for_access(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    write_catalog(world.config_dir, PAPERLESS, QDRANT, mail="it@musterfirma.example")
    sign_in(client, world.idp, "ben")
    archive = cards(client)["Archiv"]
    link = archive.select_one('a[href^="mailto:"]')
    assert link is not None and link.get_text(strip=True) == "Zugang anfragen"
    href = str(link["href"])
    assert href.startswith("mailto:it@musterfirma.example?subject=Zugang%20zu%20Archiv&body=")
    assert "Bitte%20geben%20Sie%20mir%20Zugang%20zu%20Archiv." in href
    # A connection the person can use offers no request.
    assert cards(client)["Wissensdatenbank"].select_one('a[href^="mailto:"]') is None


def test_the_page_explains_itself_with_a_way_to_the_words(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    doc = BeautifulSoup(client.get("/integrations").text, "html.parser")
    assert doc.select_one("main p.pk-lead") is not None
    explain = doc.select_one("main [data-me-explain]")
    assert explain is not None
    assert explain.select_one('a[href="/help#help-terms"]') is not None


# -- ME-15: rights per connection ----------------------------------------------------------


# ME-15-A1
def test_rights_are_shown_without_content(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    found = cards(client)
    assert "Lesen und schreiben" in text(found["Archiv"])
    assert "Nur lesen" in text(found["Wissensdatenbank"])
    assert "Lesen und schreiben" not in text(found["Wissensdatenbank"])


# ME-15-A2
def test_a_withdrawn_right_shows_on_the_next_load(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    assert "Lesen und schreiben" in text(cards(client)["Archiv"])
    servers["paperless"].scopes[ANNA] = [
        {"resource_type": "document", "ids_or_pattern": "*", "rights": ["read"]}
    ]
    assert "Nur lesen" in text(cards(client)["Archiv"])


# ME-15-A3
def test_rights_are_asked_with_the_persons_token_for_exactly_that_connection(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    cards(client)
    for name, audience in (("paperless", "mcp-paperless"), ("qdrant", "mcp-qdrant")):
        calls = servers[name].calls
        assert [c.method for c in calls] == [
            "initialize",
            "notifications/initialized",
            "tools/call",
        ]
        assert all(c.sub == ANNA and c.azp == CLIENT_ID and c.aud == audience for c in calls)
        assert calls[-1].tool == "describe_access"
        assert calls[-1].session == SESSION
        assert calls[-1].correlation_id
    # Besides the connections, only `prefs` for the page's own language and appearance.
    exchanged = [e["audience"] for e in world.idp.exchanges]
    assert sorted(set(exchanged)) == ["mcp-paperless", "mcp-qdrant", "papaia-prefs"]


# ME-15-A4
def test_a_connection_without_rights_information_says_so(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    quiet = mcp_entry("probe.echo", "Probe-Anbindung", "probe-mcp", "mcp-probe")
    quiet.pop("standard_operations")
    quiet["content_hash"] = content_hash({k: v for k, v in quiet.items() if k != "content_hash"})
    write_catalog(world.config_dir, PAPERLESS, quiet)
    sign_in(client, world.idp, "anna")
    probe = cards(client)["Probe-Anbindung"]
    assert "Keine Rechteauskunft verfügbar" in text(probe)
    assert servers["probe"].calls == []


def test_an_answer_outside_the_contract_is_no_guess(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    servers["qdrant"].raw_result = {"scopes": TEAM_READ, "as_of": "x", "names": ["Projekt X"]}
    sign_in(client, world.idp, "anna")
    card = cards(client)["Wissensdatenbank"]
    assert "Keine Rechteauskunft verfügbar" in text(card)
    assert "Projekt X" not in client.get("/integrations").text


def test_an_event_stream_answer_is_read(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    servers["qdrant"].event_stream = True
    sign_in(client, world.idp, "anna")
    assert "Nur lesen" in text(cards(client)["Wissensdatenbank"])


def test_an_unreachable_or_stopped_connection_is_shown_as_such(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    stopped = mcp_entry("qdrant.collections", "Wissensdatenbank", "qdrant-mcp", "mcp-qdrant")
    stopped["state"] = "stopped"
    stopped["content_hash"] = content_hash(
        {k: v for k, v in stopped.items() if k != "content_hash"}
    )
    write_catalog(world.config_dir, PAPERLESS, stopped)
    world.net.down.add("paperless-mcp")
    sign_in(client, world.idp, "anna")
    found = cards(client)
    for card in found.values():
        assert "Gerade nicht erreichbar" in text(card)
        # The next step of the state: try later, with a way to check again (#84).
        assert "Versuchen Sie es später erneut." in text(card)
        assert card.select_one('a[href="/integrations"]') is not None
        assert "Keine Rechteauskunft verfügbar" in text(card)
    assert servers["qdrant"].calls == []


def test_the_connections_are_one_labelled_list_with_the_state_in_words(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    sign_in(client, world.idp, "anna")
    doc = BeautifulSoup(client.get("/integrations").text, "html.parser")
    lists = doc.select("main ul.pk-list")
    assert len(lists) == 1
    assert lists[0].get("aria-label") == "Meine Anbindungen"
    rows = lists[0].select(":scope > li.pk-list-row")
    assert [_primary(r) for r in rows] == ["Archiv", "Wissensdatenbank"]
    # No card per connection any more; only the linked accounts keep their card.
    assert doc.select("main article.pk-card[data-me-connection]") == []
    for row in rows:
        assert row["data-me-connection"] == "connected"
        badge = row.select_one("dd .pk-badge")
        # The state is a word with a symbol, not a colour alone.
        assert badge is not None and badge.get_text(strip=True) == "Verbunden"
        assert badge.select_one("svg.pk-icon") is not None
        # A connection that works needs no next step.
        assert row.select_one("a.pk-btn") is None


# #88: a refused token exchange is a missing approval, not an outage.
def test_a_refused_exchange_reads_not_approved_yet_with_the_contact(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    world.idp.refused_audiences.add("mcp-paperless")
    sign_in(client, world.idp, "anna")
    found = cards(client)
    archive = found["Archiv"]
    assert archive["data-me-connection"] == "not_released"
    badge = archive.select_one("dd .pk-badge")
    assert badge is not None and badge.get_text(strip=True) == "Noch nicht freigegeben"
    assert "Sichtbar nach der Freigabe" in text(archive)
    assert (
        f"Mein Bereich darf „Archiv“ noch nicht nach Ihren Rechten fragen. "
        f"Bitten Sie {CONTACT} um die Freigabe." in text(archive)
    )
    for outage in ("nicht erreichbar", "Keine Rechteauskunft verfügbar", "später erneut"):
        assert outage not in text(archive)
    # No "check again" and, without a mail address of the contact point, no mail.
    assert archive.select_one("a.pk-btn") is None
    assert servers["paperless"].calls == []
    # The other connection is asked as before.
    assert "Verbunden" in text(found["Wissensdatenbank"])
    assert "mcp-paperless" in [e["audience"] for e in world.idp.exchanges]


def test_a_refused_exchange_offers_a_prepared_mail_for_the_approval(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    write_catalog(world.config_dir, PAPERLESS, QDRANT, mail="it@musterfirma.example")
    world.idp.refused_audiences.add("mcp-paperless")
    sign_in(client, world.idp, "anna")
    link = cards(client)["Archiv"].select_one('a[href^="mailto:"]')
    assert link is not None and link.get_text(strip=True) == "Um Freigabe bitten"
    href = str(link["href"])
    assert href.startswith(
        "mailto:it@musterfirma.example?subject=Freigabe%20von%20Mein%20Bereich%20f%C3%BCr%20Archiv"
    )
    assert "Mein%20Bereich%20Archiv%20nach%20meinen%20Rechten%20fragen%20darf." in href


def test_a_connection_that_does_not_answer_stays_not_reachable(
    client: TestClient, world: World, servers: dict[str, StandInMcp]
) -> None:
    world.net.down.add("paperless-mcp")
    sign_in(client, world.idp, "anna")
    archive = cards(client)["Archiv"]
    assert archive["data-me-connection"] == "unreachable"
    assert "Gerade nicht erreichbar" in text(archive)
    assert "Noch nicht freigegeben" not in text(archive)


def test_the_page_needs_a_session(client: TestClient, servers: dict[str, StandInMcp]) -> None:
    r = client.get("/integrations")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")
    assert all(not s.calls for s in servers.values())


def test_without_a_catalog_the_page_says_there_is_nothing(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/integrations")
    assert r.status_code == 200
    assert "Es sind keine Anbindungen eingerichtet." in r.text


# -- reading the catalog and the answer ------------------------------------------------------


def test_only_connections_for_persons_count() -> None:
    service_only = mcp_entry(
        "erp.sync", "Warenwirtschaft", "erp-mcp", "mcp-erp", identity=["service"]
    )
    rest = mcp_entry("flow.tasks", "Aufgaben", "flow-tasks", "flow", kind="rest")
    rest.pop("standard_operations")
    rest.pop("operations")
    rest["content_hash"] = content_hash({k: v for k, v in rest.items() if k != "content_hash"})
    catalog = parse_services(
        json.dumps(catalog_doc(QDRANT, service_only, rest, PAPERLESS)).encode()
    )
    assert [c.id for c in connections_of(catalog)] == ["paperless.documents", "qdrant.collections"]


@pytest.mark.parametrize(
    ("payload", "access"),
    [
        ({"scopes": DOCS_WRITE, "as_of": "t"}, Access.READ_WRITE),
        ({"scopes": TEAM_READ, "as_of": "t"}, Access.READ_ONLY),
        ({"scopes": [], "as_of": "t"}, Access.NONE),
        ({"scopes": [{**TEAM_READ[0], "rights": []}], "as_of": "t"}, Access.NONE),
        ({"scopes": [*TEAM_READ, *DOCS_WRITE], "as_of": "t"}, Access.PARTLY),
        ({"scopes": TEAM_READ}, Access.UNAVAILABLE),
        ({"scopes": TEAM_READ, "as_of": "t", "extra": 1}, Access.UNAVAILABLE),
        ({"scopes": [{**TEAM_READ[0], "title": "Projekt"}], "as_of": "t"}, Access.UNAVAILABLE),
        ({"scopes": [{**TEAM_READ[0], "rights": ["admin"]}], "as_of": "t"}, Access.UNAVAILABLE),
        (
            {"scopes": [{**TEAM_READ[0], "rights": ["read", "read"]}], "as_of": "t"},
            Access.UNAVAILABLE,
        ),
        ({"scopes": "all", "as_of": "t"}, Access.UNAVAILABLE),
        ([], Access.UNAVAILABLE),
    ],
)
def test_rights_follow_the_answer_and_nothing_else(payload: Any, access: Access) -> None:
    assert rights_of(payload) is access


class _Refusing:
    """A token keeper whose exchange the provider refuses with one error class."""

    def __init__(self, error_class: str | None) -> None:
        self.error_class = error_class

    async def module_token(self, session: object, audience: str) -> str:
        raise ModuleTokenError("exchange refused", "exchange_refused", self.error_class)


@pytest.mark.parametrize(
    ("error_class", "state", "access"),
    [
        (ErrorClass.FORBIDDEN_OR_NOT_FOUND, State.NOT_RELEASED, Access.PENDING),
        (ErrorClass.UPSTREAM_UNAVAILABLE, State.UNREACHABLE, Access.UNAVAILABLE),
        (None, State.UNREACHABLE, Access.UNAVAILABLE),
    ],
)
def test_only_a_refused_exchange_is_a_missing_approval(
    error_class: str | None, state: State, access: Access
) -> None:
    connection = Connection(
        id="paperless.documents",
        title={"de": "Archiv", "en": "Archive"},
        kind=None,
        url="https://paperless-mcp/mcp",
        audience="mcp-paperless",
        running=True,
        describes=True,
    )
    settings: Any = SimpleNamespace(security_profile="standard")
    keeper: Any = _Refusing(error_class)
    reader = ConnectionReader(settings, lambda _id: pytest.fail("nothing is sent"), keeper)
    session: Any = SimpleNamespace(sub=ANNA)
    card = asyncio.run(reader.card(session, connection))
    assert (card.state, card.access) == (state, access)
