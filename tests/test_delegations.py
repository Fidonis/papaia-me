"""'In meinem Namen' (`/delegations`, MF-17): see and revoke the delegations of the holders.

Flow and the assistant hold the delegations; the area asks them with the
person's token, computes every expiry date from the installation's delegation
lifetime in the platform catalog (E-22, Ä-57) and revokes one purpose at the
holder after a pattern 4 dialog, without a fresh sign-in (ME-14-A5). Granting
and renewing link to the holder's grant page with `return_to` (RE-80).
All checks run against stand-ins.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from papaia_kit.catalog.delegations import DelegationLifetime
from value_checks import assert_values_absent

from app.core.delegations import HOLDERS, parse_grants, service_identities
from app.core.registry import Module, RegistryCache
from conftest import World, audit_rows, csrf, sign_in
from standins.idp import PEOPLE

FLOW_ID = "7d4a2c9e-3b1f-4e8a-9c6d-2f5b8a1e0c47"
ASSIST_ID = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
GRANTED = "2026-11-01T08:00:00+00:00"
LAST_USE = "2026-11-20T09:30:00+00:00"
FLOW_GRANT = f"/delegations/flow/{FLOW_ID}/flow.run/revoke"
# parse_grants reads only the module's name.
FLOW_MODULE = cast("Module", SimpleNamespace(module="flow"))


def surface(sid: str, targets: dict[str, Any], title: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": sid,
        "provider": f"papaia-{sid}",
        "version": "1.0.0",
        "kind": "ui",
        "title": {"de": title or sid, "en": title or sid},
        "identity": ["person"],
        "trust": "platform",
        "state": "running",
        "ui": [
            {
                "id": sid,
                "title": {"de": title or sid, "en": title or sid},
                "icon": sid,
                "order": 10,
                "public_url": f"https://{sid}.example.test/",
                "visible_for_roles": [],
                "opens_in": "same_tab",
                "targets": targets,
            }
        ],
    }
    entry["content_hash"] = content_hash(entry)
    return entry


def connection(
    cid: str, title: str, identity: list[str], azp: list[str] | None = None
) -> dict[str, Any]:
    """A connected system (`kind: mcp`) of the catalog, as the core renders it."""
    entry: dict[str, Any] = {
        "id": cid,
        "provider": cid.split(".", maxsplit=1)[0],
        "version": "1.0.0",
        "kind": "mcp",
        "title": {"de": title, "en": title},
        "identity": identity,
        "trust": "addon",
        "state": "running",
        "address": f"http://{cid.split('.', maxsplit=1)[0]}-mcp:8000/mcp",
        "audience": f"mcp-{cid.split('.', maxsplit=1)[0]}",
        "operations": [],
    }
    if azp is not None:
        entry["azp"] = azp
    entry["content_hash"] = content_hash(entry)
    return entry


def write_catalog(
    config_dir: Path, *, idle_days: int, max_days: int, extra: tuple[dict[str, Any], ...] = ()
) -> Path:
    doc = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-22T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "delegations": {"idle_days": idle_days, "max_days": max_days},
        "services": [
            surface("flow", {"delegation": {"pattern": "/delegation"}}, title="Flow"),
            surface("assistant", {"delegation": {"pattern": "/delegation"}}, title="Assistant"),
            surface("me", {"delegations": {"pattern": "/delegations"}}),
            *extra,
        ],
        "models": [],
    }
    path = config_dir / "platform" / "services.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


@pytest.fixture
def clock() -> list[float]:
    return [0.0]


@pytest.fixture
def held(world: World, client: TestClient, clock: list[float]) -> World:
    """Anna's delegations at both holders and the catalog with 90 / 180 days."""
    anna = PEOPLE["anna"].sub
    world.flow.held = {
        anna: [
            {
                "id": FLOW_ID,
                "module": "flow",
                "purposes": ["flow.run"],
                "granted_at": GRANTED,
                "last_redeemed_at": LAST_USE,
                "state": "active",
            }
        ]
    }
    world.assist.held = {
        anna: [
            {
                "id": ASSIST_ID,
                "purposes": ["assist.event", "assist.tools"],
                "granted_at": dt.datetime.fromisoformat(GRANTED).timestamp(),
                "last_redeemed_at": None,
            }
        ]
    }
    world.flow.waiting_runs = {anna: ["run-41"]}
    world.net.add("flow-api", world.flow.app())
    world.net.add("assist-api", world.assist.app())
    path = write_catalog(world.config_dir, idle_days=90, max_days=180)
    client.app.state.registry = RegistryCache(  # type: ignore[attr-defined]
        world.settings.registry_path, path, clock=lambda: clock[0]
    )
    sign_in(client, world.idp, "anna")
    return world


def doc(client: TestClient, path: str = "/delegations") -> BeautifulSoup:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def text_at(node: Tag | BeautifulSoup, selector: str) -> str:
    found = node.select_one(selector)
    assert found is not None, selector
    return found.get_text(" ", strip=True)


def rows(page: BeautifulSoup) -> list[str]:
    return [li.get_text(" ", strip=True) for li in page.select("li[data-me-delegation]")]


def deletes(world: World) -> list[str]:
    return [s.path for m in (world.flow, world.assist) for s in m.seen if s.method == "DELETE"]


# -- the list --------------------------------------------------------------------------


@pytest.mark.concept("MF-17", "ME-14-A1", "PLT-58-A7")
def test_the_page_lists_each_purpose_per_module_with_grant_last_use_and_end(
    client: TestClient, held: World
) -> None:
    page = doc(client)
    assert text_at(page, "h2#delegations-heading") == "Vollmachten"
    modules = [h.get_text(strip=True) for h in page.select("section[data-me-holder] h3")]
    assert modules == ["Flow", "Assistant"]
    shown = rows(page)
    assert len(shown) == 3  # noqa: PLR2004 - one row per purpose
    flow, event, tools = shown
    assert flow.startswith("Schritte Ihrer Abläufe ausführen")
    assert "Erteilt am 01.11.2026" in flow
    assert "Zuletzt verwendet am 20.11.2026, 10:30" in flow
    # "Gilt bis" = grant + max_days (180) in force.
    assert "Gilt bis 30.04.2027" in flow
    assert event.startswith("Erinnerungen bei Eingang prüfen")
    # The grant page of the assistant names the same uses.
    assert tools.startswith(
        "Funktionen und Abläufe im Gespräch nutzen, Verweise in Erinnerungen prüfen"
    )
    assert "Noch nicht verwendet" in event
    # The assistant's delegation ends at the earlier end: unused, grant + 90 days.
    assert "Gilt bis 30.01.2027" in event
    # Only Flow's delegation shows an end when unused (UXA-S14).
    assert len(page.select("li[data-me-delegation] [data-me-idle-until]")) == 1
    # No content, no technical names: no ids, purposes or audiences on the page.
    text = page.get_text(" ")
    for technical in (FLOW_ID, ASSIST_ID, "flow.run", "assist.event", "assist-api"):
        assert technical not in text
    assert any(a["href"] == "/delegations" for a in page.select("nav a"))


@pytest.mark.concept("E-22", "PLT-58-A6", "MF-17")
def test_expiry_when_unused_is_last_use_plus_the_idle_days_in_force_and_follows_a_change(
    client: TestClient, held: World, clock: list[float]
) -> None:
    idle = doc(client).select_one("[data-me-idle-until]")
    assert idle is not None
    # Last use 20.11.2026 + 90 days.
    assert idle.get_text(strip=True) == "Läuft ab am 18.02.2027, wenn ungenutzt"
    write_catalog(held.config_dir, idle_days=365, max_days=365)
    clock[0] += 31
    page = doc(client)
    idle = page.select_one("[data-me-idle-until]")
    assert idle is not None
    # Now the earlier of last use + 365 and grant + 365 days: grant 01.11.2026.
    assert idle.get_text(strip=True) == "Läuft ab am 01.11.2027, wenn ungenutzt"
    assert "Gilt bis 01.11.2027" in rows(page)[0]


@pytest.mark.concept("MF-17", "E-22")
def test_the_dates_come_from_the_kits_lifetime_and_never_from_the_holders_own_values() -> None:
    holder = HOLDERS["flow"]
    module = FLOW_MODULE
    row = {
        "id": FLOW_ID,
        "purposes": ["flow.run"],
        "granted_at": GRANTED,
        "last_redeemed_at": LAST_USE,
        # A holder's own end is not taken over.
        "idle_expires_at": "2030-01-01T00:00:00+00:00",
        "max_expires_at": "2030-01-01T00:00:00+00:00",
    }
    lifetime = DelegationLifetime(idle_days=7, max_days=30)
    found = parse_grants([row], module, holder, lifetime)
    assert found is not None
    (grant,) = found
    granted, used = dt.datetime.fromisoformat(GRANTED), dt.datetime.fromisoformat(LAST_USE)
    assert grant.valid_until == lifetime.max_expires_at(granted)
    assert grant.idle_until == lifetime.expires_at(granted, used)


@pytest.mark.concept("MF-17")
def test_rows_outside_the_shape_and_purposes_of_another_holder_are_left_out() -> None:
    module = FLOW_MODULE
    lifetime = DelegationLifetime(idle_days=90, max_days=180)
    good = {"id": FLOW_ID, "purposes": ["flow.run"], "granted_at": GRANTED}
    bad = [
        {**good, "purposes": ["assist.event"]},  # purpose of the assistant
        {**good, "purposes": ["flow.everything"]},  # no purpose of the kit
        {**good, "id": "../x"},
        {**good, "granted_at": "2026-11-01T08:00:00"},  # no offset
        {**good, "granted_at": True},
        {**good, "last_redeemed_at": "2026-10-01T08:00:00+00:00"},  # before the grant
        {**good, "last_redeemed_at": "yesterday"},
        {**good, "state": "revoked"},
        "not a row",
    ]
    found = parse_grants([*bad, good], module, HOLDERS["flow"], lifetime)
    assert found is not None and [g.id for g in found] == [FLOW_ID]
    assert parse_grants({"rows": []}, module, HOLDERS["flow"], lifetime) is None
    wrapped = parse_grants({"delegations": [good]}, module, HOLDERS["flow"], lifetime)
    assert wrapped is not None and len(wrapped) == 1


@pytest.mark.concept("MF-17", "3.6")
@pytest.mark.parametrize(
    "purposes",
    [[["flow.run"]], [{"a": 1}], ["flow.run", ["x"]], [1], [None], ["flow.run", "x" * 65]],
)
def test_a_row_with_a_purpose_that_is_no_short_string_is_left_out(purposes: list[Any]) -> None:
    lifetime = DelegationLifetime(idle_days=90, max_days=180)
    good = {"id": FLOW_ID, "purposes": ["flow.run"], "granted_at": GRANTED}
    found = parse_grants(
        [{**good, "id": "row-2", "purposes": purposes}, good],
        FLOW_MODULE,
        HOLDERS["flow"],
        lifetime,
    )
    assert found is not None and [g.id for g in found] == [FLOW_ID]


@pytest.mark.concept("MF-17", "MF-45", "3.6")
def test_a_holder_answer_with_unhashable_purposes_leaves_the_other_holder_working(
    client: TestClient, held: World
) -> None:
    assert held.assist.held is not None
    anna = PEOPLE["anna"].sub
    held.assist.held[anna] = [
        {"id": ASSIST_ID, "purposes": [["assist.event"]], "granted_at": GRANTED},
        {"id": "a" * 32, "purposes": [{"a": 1}], "granted_at": GRANTED},
    ]
    held.net.add("assist-api", held.assist.app())
    page = doc(client)
    states = {text_at(s, "h3"): s["data-me-holder"] for s in page.select("section[data-me-holder]")}
    assert states == {"Flow": "ok", "Assistant": "ok"}
    assert len(rows(page)) == 1
    assert doc(client, FLOW_GRANT).select_one("dialog") is not None
    token = csrf(client, FLOW_GRANT)
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "_confirmed": "yes"})
    assert r.status_code == 303 and r.headers["location"] == "/delegations"
    assert deletes(held) == [f"/api/v1/me/delegations/{FLOW_ID}/flow.run"]


@pytest.mark.concept("MF-17", "MF-45")
def test_an_unexpected_parse_error_marks_only_that_holder_invalid(
    client: TestClient, held: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def parse(body: object, module: Module, *rest: Any) -> Any:
        if module.module == "assist":
            raise TypeError("unhashable type: 'list'")
        return parse_grants(body, module, *rest)

    monkeypatch.setattr("app.core.modules.parse_grants", parse)
    page = doc(client)
    states = {text_at(s, "h3"): s["data-me-holder"] for s in page.select("section[data-me-holder]")}
    assert states == {"Flow": "ok", "Assistant": "invalid"}
    assert len(rows(page)) == 1


@pytest.mark.concept("MF-17", "MF-08")
def test_without_delegations_the_page_says_nobody_acts_in_your_name(
    client: TestClient, held: World
) -> None:
    held.flow.held = {}
    held.assist.held = {}
    held.net.add("flow-api", held.flow.app())
    held.net.add("assist-api", held.assist.app())
    page = doc(client)
    assert rows(page) == []
    assert "Niemand handelt in Ihrem Namen." in page.get_text(" ")


@pytest.mark.concept("MF-17", "MF-45")
def test_a_holder_that_is_down_is_named_and_the_other_still_shows(
    client: TestClient, held: World
) -> None:
    held.net.down.add("assist-api")
    page = doc(client)
    states = {text_at(s, "h3"): s["data-me-holder"] for s in page.select("section[data-me-holder]")}
    assert states == {"Flow": "ok", "Assistant": "unreachable"}
    assert len(rows(page)) == 1


@pytest.mark.concept("MF-17", "3.3")
def test_a_holder_that_refuses_the_person_is_not_shown(client: TestClient, held: World) -> None:
    held.assist.forbidden = True
    page = doc(client)
    modules = [h.get_text(strip=True) for h in page.select("section[data-me-holder] h3")]
    assert modules == ["Flow"]


# -- granting and renewing at the holder -----------------------------------------------


@pytest.mark.concept("RE-80", "RE-69", "UXA-S06", "ME-14-A5")
def test_grant_and_renew_lead_to_the_holders_grant_page_with_return_to(
    client: TestClient, held: World
) -> None:
    page = doc(client)
    links = {a.get_text(strip=True): a["href"] for a in page.select("section a.pk-btn")}
    flow = "https://flow.example.test/delegation?return_to=me:delegations:-"
    assistant = "https://assistant.example.test/delegation?return_to=me:delegations:-"
    hrefs = [str(a["href"]) for a in page.select("section[data-me-holder] a.pk-btn")]
    assert flow in hrefs and assistant in hrefs
    assert links["Erneuern"] in (flow, assistant)
    assert links["Vollmacht erteilen"] in (flow, assistant)
    # The area runs no sign-in of its own for granting: no link to /auth here.
    assert not [h for h in hrefs if h.startswith("/auth")]


# -- revoking ------------------------------------------------------------------------


@pytest.mark.concept("MF-17", "PLT-59-A1", "MF-44")
def test_revoking_asks_first_and_sends_nothing_before_the_confirmation(
    client: TestClient, held: World
) -> None:
    page = doc(client, FLOW_GRANT)
    dialog = page.select_one("dialog")
    assert dialog is not None
    title = text_at(dialog, "h2")
    assert title == "Vollmacht ‚Schritte Ihrer Abläufe ausführen‘ für Flow entziehen?"
    assert "Ihre Abläufe halten beim nächsten Schritt an, der in Ihrem Namen läuft." in (
        dialog.get_text(" ")
    )
    assert text_at(dialog, "button[autofocus]") == "Abbrechen"
    r = client.post(FLOW_GRANT, data={"csrf_token": csrf(client, FLOW_GRANT)})
    assert r.status_code == 303 and r.headers["location"] == FLOW_GRANT
    assert deletes(held) == []


@pytest.mark.concept("ME-14-A2", "ME-14-A5", "PLT-58-A4", "KE-12")
def test_revocation_without_fresh_sign_in_stops_a_waiting_run_within_300_s(
    client: TestClient, held: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    for s in client.app.state.sessions.all():  # type: ignore[attr-defined]
        s.auth_time = int(time.time()) - 3600  # signed in an hour ago
    token = csrf(client, FLOW_GRANT)
    start = time.time()
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "_confirmed": "yes"})
    assert r.status_code == 303 and r.headers["location"] == "/delegations"
    assert deletes(held) == [f"/api/v1/me/delegations/{FLOW_ID}/flow.run"]
    # The holder halted Anna's waiting run, well within 300 s of the revocation.
    assert set(held.flow.halted) == {"run-41"}
    assert held.flow.halted["run-41"] - start <= 300  # noqa: PLR2004
    # Per module: the assistant's delegation is untouched.
    assert held.assist.held is not None
    assert held.assist.held[PEOPLE["anna"].sub][0]["purposes"] == ["assist.event", "assist.tools"]
    # Receipt with the correlation id of the audit row and of the call to the holder.
    page = doc(client)
    receipt = page.select_one("[data-pk-receipt]")
    assert receipt is not None
    assert receipt.get_text(" ", strip=True).startswith("Entzogen. Wirkt spätestens in 5 Minuten.")
    cid = text_at(receipt, "code")
    call = next(s for s in held.flow.seen if s.method == "DELETE")
    assert call.headers["x-papaia-correlation-id"] == cid
    (row,) = [x for x in audit_rows(caplog) if x.get("operation") == "me.delegation_revoke"]
    assert row["correlation_id"] == cid and row["effect"] == "delete"
    assert row["result"] == "allowed" and row["sub"] == PEOPLE["anna"].sub
    assert_values_absent(row, (FLOW_ID,))
    assert rows(page)[0].startswith("Erinnerungen bei Eingang prüfen")


@pytest.mark.concept("ME-32", "MF-17")
def test_a_revocation_of_an_unknown_or_foreign_delegation_is_not_found(
    client: TestClient, held: World
) -> None:
    ben = PEOPLE["ben"].sub
    assert held.flow.held is not None
    held.flow.held[ben] = [{"id": "ben-1", "purposes": ["flow.run"], "granted_at": GRANTED}]
    token = csrf(client)
    for path in (
        "/delegations/flow/ben-1/flow.run/revoke",
        f"/delegations/flow/{FLOW_ID}/assist.event/revoke",
        f"/delegations/assist/{FLOW_ID}/flow.run/revoke",
        f"/delegations/files/{FLOW_ID}/flow.run/revoke",
        "/delegations/flow/..%2Fx/flow.run/revoke",
    ):
        assert client.get(path).status_code == 404, path
        r = client.post(path, data={"csrf_token": token, "_confirmed": "yes"})
        assert r.status_code == 404, path
    assert deletes(held) == []


@pytest.mark.concept("MF-17", "3.6")
def test_a_revoke_form_without_its_token_or_with_unknown_fields_is_refused(
    client: TestClient, held: World
) -> None:
    token = csrf(client)
    assert client.post(FLOW_GRANT, data={"_confirmed": "yes"}).status_code == 403  # noqa: PLR2004
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "_confirmed": "yes", "purpose": "x"})
    assert r.status_code in (400, 403)
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "purpose": "x"})
    assert r.status_code == 403  # noqa: PLR2004
    assert deletes(held) == []


@pytest.mark.concept("MF-17", "MF-09")
def test_a_holder_that_fails_the_revocation_names_it_with_the_correlation_id(
    client: TestClient, held: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    token = csrf(client, FLOW_GRANT)
    held.net.down.add("flow-api")
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "_confirmed": "yes"})
    # The holder is down: the row cannot be read again, nothing is sent.
    assert r.status_code == 404  # noqa: PLR2004
    held.net.down.discard("flow-api")
    held.flow.forbidden = False
    assert held.flow.held is not None
    held.flow.held[PEOPLE["anna"].sub][0]["purposes"] = ["flow.run"]

    async def refuse(*_args: Any, **_kwargs: Any) -> Any:
        from app.core.modules import WriteResult  # noqa: PLC0415

        return WriteResult("unreachable", correlation_id="cid-test-1")

    client.app.state.modules.revoke_delegation = refuse  # type: ignore[attr-defined]
    r = client.post(FLOW_GRANT, data={"csrf_token": token, "_confirmed": "yes"})
    assert r.status_code == 502  # noqa: PLR2004
    assert "Die Vollmacht wurde nicht entzogen." in r.text
    assert "cid-test-1" in r.text


# -- service identities (ME-14-A4) -------------------------------------------------------

# Clients of the platform that may call a connected system without a person; the
# area names the module a client belongs to, never the client itself.
SERVICE_SYSTEMS = (
    surface("studio", {}, title="Studio"),
    connection(
        "paperless.documents",
        "Dokumente",
        ["person", "service"],
        ["flow-engine", "papaia-studio-gateway", "nightly-import", "flow-console"],
    ),
    connection("qdrant.collections", "Wissenssammlungen", ["person"], ["flow-engine"]),
    connection("mail.inbox", "Postfach", ["service"], ["flow-engine"]),
    connection("wiki.pages", "Wiki", ["person", "service"]),
)
NOT_IN_YOUR_NAME = "handelt nicht in Ihrem Namen."


def services_section(page: BeautifulSoup) -> Tag | None:
    return page.select_one('section[aria-labelledby="services-heading"]')


def with_services(held: World, clock: list[float], *extra: dict[str, Any]) -> None:
    """The core renders the catalog anew; the area reads it on its next look."""
    write_catalog(held.config_dir, idle_days=90, max_days=180, extra=extra)
    clock[0] += 31


@pytest.mark.concept("ME-14-A4")
def test_me_14_a4_each_connected_system_names_its_service_identities_as_information(
    client: TestClient, held: World, clock: list[float]
) -> None:
    with_services(held, clock, *SERVICE_SYSTEMS)
    r = client.get("/delegations")
    assert r.status_code == 200
    page = BeautifulSoup(r.text, "html.parser")
    section = services_section(page)
    assert section is not None
    assert text_at(section, "h2") == "Dienste ohne Person"
    systems = {
        text_at(li, ".pk-list-primary"): [
            p.get_text(" ", strip=True) for p in li.select(".pk-list-meta")
        ]
        for li in section.select("li[data-me-service-system]")
    }
    # Per connected system that admits a service identity, in catalog order; one line
    # per module, a client the catalog names no module for as one more service.
    assert systems == {
        "Postfach": [f"Flow {NOT_IN_YOUR_NAME}"],
        "Dokumente": [
            f"Flow {NOT_IN_YOUR_NAME}",
            f"Studio {NOT_IN_YOUR_NAME}",
            f"Ein weiterer Dienst der Installation {NOT_IN_YOUR_NAME}",
        ],
    }
    assert list(systems) == ["Postfach", "Dokumente"]
    # Information only: no control of any kind.
    controls = "a, button, form, input, select, textarea, summary, details, [tabindex]"
    assert section.select(controls) == []
    # Only names from the catalog: no client, audience, address or scope reaches the page.
    for technical in (
        "flow-engine",
        "flow-console",
        "papaia-studio-gateway",
        "nightly-import",
        "mcp-paperless",
        "paperless-mcp",
        "paperless.documents",
        "Wissenssammlungen",
        "Wiki",
    ):
        assert technical not in section.get_text(" "), technical
    for technical in ("flow-engine", "papaia-studio-gateway", "nightly-import", "mcp-paperless"):
        assert technical not in r.text, technical
    # The delegations stay where they were, with their own controls.
    assert len(rows(page)) == 3  # noqa: PLR2004


@pytest.mark.concept("ME-14-A4")
def test_me_14_a4_without_delegations_the_services_still_show_beside_the_empty_state(
    client: TestClient, held: World, clock: list[float]
) -> None:
    held.flow.held = {}
    held.assist.held = {}
    held.net.add("flow-api", held.flow.app())
    held.net.add("assist-api", held.assist.app())
    with_services(held, clock, *SERVICE_SYSTEMS)
    page = doc(client)
    assert "Niemand handelt in Ihrem Namen." in page.get_text(" ")
    section = services_section(page)
    assert section is not None
    assert len(section.select("li[data-me-service-system]")) == 2  # noqa: PLR2004


@pytest.mark.concept("ME-14-A4")
def test_me_14_a4_without_a_service_identity_in_the_catalog_there_is_no_such_section(
    client: TestClient, held: World, clock: list[float]
) -> None:
    with_services(
        held,
        clock,
        connection("qdrant.collections", "Wissenssammlungen", ["person"], ["flow-engine"]),
    )
    page = doc(client)
    assert services_section(page) is None
    assert "Dienste ohne Person" not in page.get_text(" ")


@pytest.mark.concept("ME-14-A4")
def test_me_14_a4_the_services_read_in_english(
    client: TestClient, held: World, clock: list[float]
) -> None:
    with_services(held, clock, *SERVICE_SYSTEMS)
    r = client.post("/_kit/language", data={"pk_csrf": csrf(client), "language": "en"})
    assert r.status_code == 303  # noqa: PLR2004
    page = doc(client)
    section = services_section(page)
    assert section is not None
    assert text_at(section, "h2") == "Services without a person"
    texts = [p.get_text(" ", strip=True) for p in section.select(".pk-list-meta")]
    assert "Flow does not act in your name." in texts
    assert "Another service of the installation does not act in your name." in texts


@pytest.mark.concept("ME-14-A4")
def test_me_14_a4_service_identities_are_read_from_the_catalog_entries_only(
    tmp_path: Path,
) -> None:
    path = write_catalog(tmp_path, idle_days=90, max_days=180, extra=SERVICE_SYSTEMS)
    catalog = parse_services(path.read_bytes())
    found = [
        (s.id, [n["de"] if n else None for n in s.services]) for s in service_identities(catalog)
    ]
    assert found == [
        ("mail.inbox", ["Flow"]),
        ("paperless.documents", ["Flow", "Studio", None]),
    ]
    assert service_identities(None) == []
