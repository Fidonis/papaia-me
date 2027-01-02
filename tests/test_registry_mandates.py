"""'Zugangskonten' (`/integrations/connections`, MF-16, MF-17): accounts, delegations, uses.

ME-13 (A2, A4). The page shows per linked account of the connection registry
its name and target, per module that may use it the dates of the delegation
and the action to end it, and the last uses below. Ending asks first (pattern
5, no fresh sign-in), needs the form token and is checked by the registry for
the person of the token; the page is no control. Without the catalog entry
`connect` or without the area's client certificate (the pairing with the
registry) the page, its card on "Meine Anbindungen" and its rows on "In meinem
Namen" are absent. Every check runs against the registry stand-in.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_a11y import check_page
from test_connection_registry import (
    ACCOUNT_A,
    ACCOUNT_B,
    ACCOUNTS,
    BEN_ACCOUNTS,
    HOST,
    USES,
    registry_entry,
    registry_requests,
    tls_settings,
)
from test_delegations import surface

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, hidden, sign_in
from standins.connect import StandInRegistry
from standins.idp import PEOPLE
from standins.pki import Pki, make_pki

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
PAGE = "/integrations/connections"
END_FLOW = f"{PAGE}/{ACCOUNT_A}/flow/end"
END_ASSIST = f"{PAGE}/{ACCOUNT_A}/assist/end"
GRANTED = "2026-11-01T08:00:00Z"
MANDATES = [
    {
        "account": ACCOUNT_A,
        "service": "flow",
        "granted_at": GRANTED,
        "expires_at": "2027-02-01T00:00:00Z",
    },
    {"account": ACCOUNT_A, "service": "assist", "granted_at": GRANTED, "expires_at": ""},
]
# What the page must never show: credentials, hosts, client ids, audiences, scopes.
TECHNICAL = (
    "vertrieb",
    "/INBOX",
    "mail.example.test",
    "dms.example.test",
    "imap",
    "papaia-connect",
    "papaia-me",
    "connect:8443",
)


def write_catalog(config_dir: Path, *entries: dict[str, Any]) -> None:
    doc = {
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
    platform = config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    (platform / "services.json").write_text(json.dumps(doc), encoding="utf-8")


def modules() -> tuple[dict[str, Any], ...]:
    """Flow and the assistant with their display names, as the catalog names them."""
    return (
        surface("flow", {}, title="Flow"),
        surface("assist", {}, title="Assistant"),
    )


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
            BEN: [{"account": ACCOUNT_B, "service": "flow", "granted_at": GRANTED}],
        },
        uses={ANNA: [dict(u) for u in USES]},
    )
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir, registry_entry(), *modules())
    world.settings = tls_settings(world.settings, pki)
    return stand_in


@pytest.fixture
def anna(world: World, registry: StandInRegistry) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        yield c


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def main_text(html: str) -> str:
    main = soup(html).find("main")
    assert main is not None
    return main.get_text(" ", strip=True)


def end_form(client: TestClient, path: str) -> dict[str, str]:
    """The fields the confirmation dialog sends."""
    page = client.get(path)
    assert page.status_code == 200, page.text
    return {"csrf_token": hidden(page.text, "csrf_token"), "_confirmed": "yes"}


def ends(registry: StandInRegistry) -> list[str]:
    return [a.path for a in registry.asked if a.method == "DELETE"]


# --- the page -----------------------------------------------------------------


@pytest.mark.concept("ME-13-A2")
def test_me_13_a2_the_page_shows_each_account_its_modules_and_the_last_uses(
    anna: TestClient,
) -> None:
    r = anna.get(PAGE)
    assert r.status_code == 200
    doc = soup(r.text)
    accounts = doc.select("main [data-me-account]")
    assert len(accounts) == 1
    account = accounts[0]
    assert account.find("h2").get_text(strip=True) == "Postfach Vertrieb"  # type: ignore[union-attr]
    assert "mail-intern" in account.get_text(" ", strip=True)
    rows = account.select("[data-me-account-module]")
    assert [row.select_one(".pk-list-primary").get_text(strip=True) for row in rows] == [  # type: ignore[union-attr]
        "Assistant",
        "Flow",
    ]
    flow = rows[1].get_text(" ", strip=True)
    assert "Erteilt am 01.11.2026" in flow
    assert "Zuletzt verwendet am 24.11.2026, 10:30" in flow
    assert "Gilt bis 01.02.2027" in flow
    assistant = rows[0].get_text(" ", strip=True)
    assert "Zuletzt verwendet am 22.11.2026, 08:15" in assistant
    assert "Ohne Ende" in assistant
    # Each row ends its own module's delegation, after a dialog.
    assert rows[1].select_one(f'a[href="{END_FLOW}"]').get_text(strip=True) == "Erlaubnis beenden"  # type: ignore[union-attr]
    assert rows[0].select_one(f'a[href="{END_ASSIST}"]') is not None
    # The last uses below: module and time, newest first.
    uses = [u.get_text(" ", strip=True) for u in doc.select("main [data-me-use]")]
    assert len(uses) == 3  # noqa: PLR2004
    assert uses[0].startswith("Flow") and "24.11.2026, 10:30" in uses[0]
    assert uses[2].startswith("Assistant") and "22.11.2026, 08:15" in uses[2]
    assert check_page(r.text) == []


def test_the_page_shows_no_technical_names(anna: TestClient) -> None:
    html = anna.get(PAGE).text
    for word in TECHNICAL:
        assert word not in html, word
    text = main_text(html)
    # The ids of accounts and modules are part of the action addresses only.
    assert ACCOUNT_A not in text
    assert "flow" not in text.split()
    assert "assist" not in text.split()


def test_a_module_the_catalog_does_not_name_is_shown_without_its_id(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    registry.mandates[ANNA].append({"account": ACCOUNT_A, "service": "x-import", "granted_at": ""})
    text = main_text(anna.get(PAGE).text)
    assert "x-import" not in text
    assert "Ein anderes Modul der Installation" in text


def test_the_page_reads_in_english(anna: TestClient) -> None:
    anna.post("/_kit/language", data={"pk_csrf": csrf(anna), "language": "en"})
    text = main_text(anna.get(PAGE).text)
    assert "Granted on 1 Nov 2026" in text
    assert "End permission" in text
    assert "Last uses" in text
    assert "Erteilt" not in text


def test_without_an_account_the_page_says_so(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    registry.accounts[ANNA] = []
    registry.mandates[ANNA] = []
    registry.uses[ANNA] = []
    r = anna.get(PAGE)
    assert r.status_code == 200
    assert soup(r.text).select("main [data-me-account]") == []
    assert "Noch keine Zugangskonten. Ein Modul legt eines an" in main_text(r.text)


NOT_RELEASED = (
    "Zugangskonten sind in dieser Installation noch nicht freigeschaltet. "
    "Die Verwaltung schaltet sie frei."
)


def test_a_refused_exchange_reads_not_released_not_an_error(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    """No pairing papaia-me -> papaia-connect approved yet: a calm state, no reference."""
    world.idp.refused_audiences.add("papaia-connect")
    r = anna.get(PAGE)
    assert r.status_code == 200
    main = soup(r.text).select_one("main")
    assert main is not None
    assert main.select(".pk-error") == []
    assert "Kennung" not in main.get_text()
    state = main.select_one("[data-me-registry-state=not_released]")
    assert state is not None and NOT_RELEASED in state.get_text(" ", strip=True)
    assert "Noch keine Zugangskonten" not in main.get_text()
    assert registry_requests(world) == []


def test_in_my_name_names_a_refused_exchange_without_a_link(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    world.idp.refused_audiences.add("papaia-connect")
    r = anna.get("/delegations")
    assert r.status_code == 200
    section = soup(r.text).select_one("main [data-me-registry]")
    assert section is not None
    assert section.select(".pk-error") == []
    assert NOT_RELEASED in section.get_text(" ", strip=True)
    assert section.select_one(f'a[href="{PAGE}"]') is None


def test_an_unreachable_registry_shows_the_kit_error_text(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    world.net.down.add(HOST)
    r = anna.get(PAGE)
    assert r.status_code == 200
    error = soup(r.text).select_one("main .pk-error")
    assert error is not None
    assert "Ein beteiligter Dienst ist gerade nicht erreichbar." in error.get_text()
    assert error.select_one("[data-pk-part=id]") is not None


@pytest.mark.parametrize("fault", ["no connection", "HTTP 503"])
def test_an_unreachable_provider_reads_not_reachable_not_forbidden(
    world: World, registry: StandInRegistry, anna: TestClient, fault: str
) -> None:
    """The area has no token for the registry then; nobody refused anything."""
    for s in anna.app.state.sessions.all():  # type: ignore[attr-defined]
        s.access_expires_at = 0
        s.module_tokens.clear()
    if fault == "no connection":
        world.net.down.add("idp.test")
    else:
        world.idp.refresh_status = 503
    r = anna.get(PAGE)
    assert r.status_code == 200
    error = soup(r.text).select_one("main .pk-error")
    assert error is not None
    assert "Ein beteiligter Dienst ist gerade nicht erreichbar." in error.get_text()
    assert registry_requests(world) == []


# --- absent without the registry --------------------------------------------------


def _without(world: World, pki: Pki, *, entry: bool, paired: bool) -> TestClient:
    stand_in = StandInRegistry(world.idp, accounts={ANNA: [dict(a) for a in ACCOUNTS]})
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir, *((registry_entry(),) if entry else ()), *modules())
    if paired:
        world.settings = tls_settings(world.settings, pki)
    app = create_app(world.settings, transport=world.net)
    return TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)


@pytest.mark.parametrize(("entry", "paired"), [(False, True), (True, False)])
def test_without_the_catalog_entry_or_the_pairing_the_section_is_absent(
    world: World, pki: Pki, *, entry: bool, paired: bool
) -> None:
    with _without(world, pki, entry=entry, paired=paired) as c:
        sign_in(c, world.idp, "anna")
        assert c.get(PAGE).status_code == 404
        assert c.get(f"{END_FLOW}").status_code == 404
        integrations = c.get("/integrations").text
        assert f'href="{PAGE}"' not in integrations
        delegations = c.get("/delegations").text
        assert "data-me-registry" not in delegations
        assert f'href="{PAGE}"' not in delegations
        # No empty state either: the section is simply not there.
        assert "Zugangskonten" not in main_text(delegations)
    assert registry_requests(world) == []


def test_my_connections_has_a_card_leading_to_the_page(anna: TestClient) -> None:
    doc = soup(anna.get("/integrations").text)
    card = doc.select_one("main [data-me-registry]")
    assert card is not None
    assert card.find("h3").get_text(strip=True) == "Verbindungen"  # type: ignore[union-attr]
    link = card.select_one(f'a[href="{PAGE}"]')
    assert link is not None and link.get_text(strip=True) == "Zugangskonten ansehen"


def test_in_my_name_lists_the_registry_delegations_with_a_link_to_the_page(
    anna: TestClient,
) -> None:
    doc = soup(anna.get("/delegations").text)
    section = doc.select_one("main [data-me-registry]")
    assert section is not None
    rows = [r.get_text(" ", strip=True) for r in section.select("[data-me-account-module]")]
    assert rows == [
        "Assistant nutzt das Zugangskonto „Postfach Vertrieb“",
        "Flow nutzt das Zugangskonto „Postfach Vertrieb“",
    ]
    assert section.select_one(f'a[href="{PAGE}"]') is not None
    # With delegations at the registry the page does not say that nobody acts.
    assert "Niemand handelt in Ihrem Namen." not in main_text(str(doc))


# --- ending a delegation ----------------------------------------------------------


def test_ending_asks_first_and_names_module_and_account(
    registry: StandInRegistry, anna: TestClient
) -> None:
    r = anna.get(END_FLOW)
    assert r.status_code == 200
    doc = soup(r.text)
    dialog = doc.select_one("main dialog")
    assert dialog is not None
    text = dialog.get_text(" ", strip=True)
    assert "Flow" in text and "Postfach Vertrieb" in text
    cancel = dialog.select_one("button[autofocus]")
    assert cancel is not None and cancel.get_text(strip=True) == "Abbrechen"
    assert dialog.select_one('form[method="post"]')["action"] == END_FLOW  # type: ignore[index]
    # No fresh sign-in: the dialog posts straight to the end.
    assert "prompt=login" not in r.text
    assert ends(registry) == []
    assert check_page(r.text) == []


def test_ending_without_the_form_token_is_refused(
    registry: StandInRegistry, anna: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    for data in ({"_confirmed": "yes"}, {"_confirmed": "yes", "csrf_token": "x" * 43}):
        assert anna.post(END_FLOW, data=data).status_code == 403
    assert ends(registry) == []
    assert [r for r in audit_rows(caplog) if r.get("operation") == "end_mandate"] == []


def test_ending_refuses_unknown_and_oversized_fields(
    registry: StandInRegistry, anna: TestClient
) -> None:
    form = end_form(anna, END_FLOW)
    # Too many fields end at the form parser, an oversized one at the check.
    assert anna.post(END_FLOW, data={**form, "service": "assist"}).status_code in (400, 403)
    assert anna.post(END_FLOW, data={**form, "_confirmed": "y" * 200}).status_code == 403
    assert ends(registry) == []


def test_without_confirmation_nothing_is_sent(registry: StandInRegistry, anna: TestClient) -> None:
    form = end_form(anna, END_FLOW)
    r = anna.post(END_FLOW, data={"csrf_token": form["csrf_token"]})
    assert r.status_code == 303
    assert r.headers["location"] == END_FLOW
    assert ends(registry) == []


@pytest.mark.parametrize(
    "path",
    [
        f"{PAGE}/{ACCOUNT_A}/x%2F..%2Fy/end",
        f"{PAGE}/{'a' * 65}/flow/end",
        f"{PAGE}/{ACCOUNT_A}/data/end",
        f"{PAGE}/{ACCOUNT_B}/flow/end",
    ],
)
def test_ending_a_delegation_the_person_does_not_hold_is_not_found(
    registry: StandInRegistry, anna: TestClient, path: str
) -> None:
    assert anna.get(path).status_code == 404
    form = end_form(anna, END_FLOW)
    assert anna.post(path, data=form).status_code == 404
    assert ends(registry) == []


@pytest.mark.concept("ME-13-A2")
def test_me_13_a2_after_ending_the_row_is_gone_with_a_status_and_one_audit_row(
    registry: StandInRegistry, anna: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    form = end_form(anna, END_FLOW)
    caplog.set_level(logging.INFO, logger="papaia.audit")
    caplog.clear()
    r = anna.post(END_FLOW, data=form)
    assert r.status_code == 303
    assert r.headers["location"] == PAGE
    assert ends(registry) == [f"/api/v1/me/mandates/{ACCOUNT_A}/flow"]
    rows = [row for row in audit_rows(caplog) if row.get("operation") == "end_mandate"]
    assert len(rows) == 1
    assert rows[0]["sub"] == ANNA
    page = anna.get(PAGE).text
    doc = soup(page)
    status = doc.select_one("main [role=status]")
    assert status is not None
    assert "Erlaubnis beendet." in status.get_text()
    assert rows[0]["correlation_id"] in status.get_text()
    modules = [
        row.select_one(".pk-list-primary").get_text(strip=True)  # type: ignore[union-attr]
        for row in doc.select("main [data-me-account] [data-me-account-module]")
    ]
    assert modules == ["Assistant"]
    # The status line shows once.
    assert "Erlaubnis beendet." not in anna.get(PAGE).text


def test_a_failed_end_shows_the_kit_error_and_keeps_the_row(
    registry: StandInRegistry, anna: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    form = end_form(anna, END_FLOW)
    registry.status = 503
    caplog.set_level(logging.INFO, logger="papaia.audit")
    caplog.clear()
    r = anna.post(END_FLOW, data=form)
    assert r.status_code == 502
    doc = soup(r.text)
    error = doc.select_one("main .pk-error")
    assert error is not None
    assert "Ein beteiligter Dienst ist gerade nicht erreichbar." in error.get_text()
    ended = [a for a in registry.asked if a.method == "DELETE"]
    assert len(ended) == 1
    assert ended[0].correlation_id in error.get_text()
    modules = [
        row.select_one(".pk-list-primary").get_text(strip=True)  # type: ignore[union-attr]
        for row in doc.select("main [data-me-account] [data-me-account-module]")
    ]
    assert modules == ["Assistant", "Flow"]
    assert [row for row in audit_rows(caplog) if row.get("operation") == "end_mandate"] == []


@pytest.mark.concept("ME-13-A2")
def test_me_13_a2_after_ending_module_x_its_use_fails_and_module_y_keeps_working(
    registry: StandInRegistry, anna: TestClient
) -> None:
    now = "2026-11-25T08:00:00Z"
    assert registry.redeem(ANNA, ACCOUNT_A, "flow", now)
    assert registry.redeem(ANNA, ACCOUNT_A, "assist", now)
    assert anna.post(END_FLOW, data=end_form(anna, END_FLOW)).status_code == 303
    later = "2026-11-25T08:05:00Z"
    assert not registry.redeem(ANNA, ACCOUNT_A, "flow", later)
    assert registry.redeem(ANNA, ACCOUNT_A, "assist", later)
    # The page shows the remaining module and its use just now.
    doc = soup(anna.get(PAGE).text)
    uses = [u.get_text(" ", strip=True) for u in doc.select("main [data-me-use]")]
    assert uses[0].startswith("Assistant") and "25.11.2026, 09:05" in uses[0]


# --- separation ---------------------------------------------------------------------


@pytest.mark.concept("ME-13-A4")
def test_me_13_a4_ben_sees_neither_annas_accounts_nor_her_uses(
    world: World, registry: StandInRegistry
) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as ben:
        sign_in(ben, world.idp, "ben")
        page = ben.get(PAGE).text
        text = main_text(page)
        assert "Bens Ablage" in text
        assert "Postfach Vertrieb" not in text
        assert ACCOUNT_A not in page
        assert soup(page).select("main [data-me-use]") == []
        delegations = main_text(ben.get("/delegations").text)
        assert "Postfach Vertrieb" not in delegations
    # Every read was for Ben's own token.
    assert {a.sub for a in registry.asked} == {BEN}


@pytest.mark.concept("ME-13-A4")
def test_me_13_a4_ben_cannot_end_annas_delegation(world: World, registry: StandInRegistry) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as ben:
        sign_in(ben, world.idp, "ben")
        assert ben.get(END_FLOW).status_code == 404
        form = end_form(ben, f"{PAGE}/{ACCOUNT_B}/flow/end")
        assert ben.post(END_FLOW, data=form).status_code == 404
    assert ends(registry) == []
    assert {(m["account"], m["service"]) for m in registry.mandates[ANNA]} == {
        (ACCOUNT_A, "flow"),
        (ACCOUNT_A, "assist"),
    }


def test_the_page_needs_a_session(world: World, registry: StandInRegistry) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        assert c.get(PAGE).status_code in (302, 303, 401)
        assert c.post(END_FLOW, data={"_confirmed": "yes"}).status_code in (302, 303, 401, 403)
    assert registry_requests(world) == []


def test_in_my_name_shows_the_kit_error_when_the_registry_does_not_answer(
    world: World, registry: StandInRegistry, anna: TestClient
) -> None:
    world.net.down.add(HOST)
    r = anna.get("/delegations")
    assert r.status_code == 200
    section = soup(r.text).select_one("main [data-me-registry]")
    assert section is not None
    error = section.select_one(".pk-error")
    assert error is not None
    assert "Ein beteiligter Dienst ist gerade nicht erreichbar." in error.get_text()
    assert section.select("[data-me-account-module]") == []
