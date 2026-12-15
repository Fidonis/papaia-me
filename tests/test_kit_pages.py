"""Overview, Meine Daten, search and help built from the kit's components (MF-06, MF-07).

ME-01, PLT-71, ME-42, PLT-75; oberfl 2.6, UXB-P16, UXA-P13. The pages use the
macros of `pk/components.html` (tiles, section heads, list rows, cards,
description lists, empty states, the welcome); texts and the order of the
blocks stay as they were. The browser checks (reference images, `pk-conform
--design`, axe, 320 px) run in the design check of the pull request.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from test_data import categories
from test_shell_pages import ANNA_ROLES, CONTACT, page, tasks_app, token, write_catalog
from value_checks import assert_values_absent

from conftest import World, audit_rows, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
SEEN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def section(doc: BeautifulSoup, heading_id: str) -> Tag:
    """The `section` a kit section head (or welcome target) labels with `heading_id`."""
    found = doc.select_one(f'main section[aria-labelledby="{heading_id}"]')
    assert isinstance(found, Tag), heading_id
    return found


def seen(world: World) -> None:
    """Anna has seen the welcome before, on another device."""
    world.prefs.set(ANNA, welcome_seen={"me": "2026-11-20T08:00:00Z"})


@pytest.fixture
def catalog(world: World) -> Iterator[Path]:
    """The catalog of the reference system, Anna's module roles and two task sources,
    one of which (Data) is down."""
    PEOPLE["anna"].roles = ANNA_ROLES
    world.net.add("flow-tasks", tasks_app([]))
    world.net.down.add("data-tasks")
    try:
        yield write_catalog(world.config_dir)
    finally:
        PEOPLE["anna"].roles = ()


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


# -- overview: tiles, tasks, cards ---------------------------------------------------------


def test_modules_are_kit_tiles_with_symbol_purpose_and_lock(
    catalog: Path, anna: TestClient, world: World
) -> None:
    seen(world)
    doc = page(anna, "/")
    tiles = section(doc, "modules").select("ul.pk-tiles > li.pk-tile")
    by_name = {t.select_one(".pk-tile-name").get_text(" ", strip=True): t for t in tiles}
    assert list(by_name) == [
        "Chat (öffnet in neuem Tab)",
        "Flow",
        "Assistant",
        "Studio",
        "Data",
    ]
    flow = by_name["Flow"]
    assert flow["data-me-tile"] == flow["data-pk-state"] == "open"
    assert flow.select_one(".pk-tile-symbol svg")["data-pk-symbol"] == "flow"
    assert flow.select_one("a.pk-tile-link")["href"] == "https://flow.example.test/"
    assert flow.select_one(".pk-tile-purpose").get_text(strip=True) == (
        "Abläufe starten und freigeben."
    )
    assert "Urlaubsantrag stellen." in flow.select_one(".pk-tile-example").get_text()
    chat = by_name["Chat (öffnet in neuem Tab)"]
    assert chat.select_one("a.pk-tile-link")["target"] == "_blank"
    assert chat.select_one(".pk-tile-go svg")["data-pk-symbol"] == "external-link"
    for name in ("Studio", "Data"):
        tile = by_name[name]
        assert tile["data-me-tile"] == tile["data-pk-state"] == "no_access"
        assert tile.select_one("a") is None
        assert tile.select_one(".pk-tile-status svg")["data-pk-symbol"] == "lock"
        assert tile.select_one(".pk-tile-contact").get_text(strip=True) == (
            f"Zugang erhalten Sie über {CONTACT}."
        )
    # A tile without a sentence in the catalog still says what the module is for.
    assert by_name["Studio"].select_one(".pk-tile-purpose") is None
    assert by_name["Assistant"].select_one(".pk-tile-purpose").get_text(strip=True)


def test_my_tasks_are_list_rows_with_module_and_weekday(
    catalog: Path, anna: TestClient, world: World
) -> None:
    seen(world)
    block = section(page(anna, "/"), "tasks")
    head = block.select_one(".pk-section-head")
    assert head.select_one("h2").get_text(strip=True) == "Meine Aufgaben"
    count = head.select_one(".pk-section-count data[data-me-count]")
    assert count["value"] == "2" and count.get_text(strip=True) == "2"
    rows = block.select("ul.pk-list > li.pk-list-row")
    assert [r.select_one("a.pk-list-link").get_text(strip=True) for r in rows] == [
        "Urlaubsantrag Cem freigeben",
        "Rechnung Y prüfen",
    ]
    first = rows[0].select_one(".pk-list-meta")
    assert first.get_text(" ", strip=True).startswith("in Flow · fällig Mo.")
    assert first.select_one("span[data-pk-weekday]").get_text(strip=True) == "Mo."
    assert first.select_one("time")["datetime"] == "2026-11-23T09:00:00+01:00"
    assert rows[1].select_one(".pk-list-meta").get_text(" ", strip=True) == "in Flow"
    # An unreachable source is an info alert of the kit, never a silent gap.
    alert = block.select_one('.pk-alert[data-pk-tone="info"]')
    assert alert.get_text(" ", strip=True) == (
        "Data ist gerade nicht erreichbar. Aufgaben aus Data sind gerade nicht abrufbar."
    )


def test_no_tasks_is_the_kit_empty_state(anna: TestClient, world: World) -> None:
    seen(world)
    block = section(page(anna, "/"), "tasks")
    assert block.select_one("data[data-me-count]")["value"] == "0"
    empty = block.select_one('.pk-empty[data-pk-state="empty"]')
    assert empty.get_text(strip=True) == "Keine offenen Aufgaben."


def test_groups_are_cards_in_a_grid_in_the_fixed_order(
    catalog: Path, anna: TestClient, world: World
) -> None:
    seen(world)
    doc = page(anna, "/")
    headings = [h.get_text(strip=True) for h in doc.select("main h2")]
    # Order of the blocks unchanged (UXB-P16): modules, tasks, then the settings.
    assert headings == ["Module", "Meine Aufgaben", "Einstellungen"]
    cards = section(doc, "settings").select(".pk-grid > article.pk-card")
    titles = [c.select_one("h3").get_text(strip=True) for c in cards]
    assert titles[-1] == "Was die Plattform über mich weiß"
    assert "Benachrichtigungen" in titles and "Dokumente" in titles
    by_title = {c.select_one("h3").get_text(strip=True): c for c in cards}
    notify = by_title["Benachrichtigungen"]
    assert notify.select_one(".pk-card-foot").get_text(strip=True) == "Flow"
    action = notify.select_one(".pk-card-head a.pk-btn")
    assert action.get_text(strip=True) == "Ändern"
    assert action["href"] == "/m/flow/notifications"
    assert notify.select_one(".pk-card-body p").get_text(strip=True)
    deputies = by_title["Vertretung"]
    assert deputies.select_one(".pk-card-head a.pk-btn").get_text(strip=True) == "Einrichten"
    data = by_title["Was die Plattform über mich weiß"]
    assert data.select_one(".pk-card-head a.pk-btn")["href"] == "/data"
    assert data.select_one(".pk-card-head a.pk-btn").get_text(strip=True) == "Ansehen"


def test_an_unreachable_module_is_an_unavailable_card_within_five_seconds(
    anna: TestClient, world: World
) -> None:
    seen(world)
    world.net.delay["assist-api"] = 10.0  # hangs, next to `docs`, which is down
    started = time.monotonic()
    doc = page(anna, "/")
    assert time.monotonic() - started < 5  # noqa: PLR2004
    cards = {c.select_one("h3").get_text(strip=True): c for c in doc.select("article.pk-card")}
    for name in ("Dokumente", "Assistant"):
        card = cards[name]
        assert card["data-pk-state"] == "unavailable"
        assert card.select_one(".pk-card-status").get_text(" ", strip=True) == (
            f"{name} ist gerade nicht erreichbar."
        )
        assert "Es werden keine Werte angezeigt." in card.select_one(".pk-card-body").get_text()
        # The state first, then its consequence and the way on, as on every unreachable state.
        parts = [c for c in card.find_all(recursive=False) if c.name in ("div", "p")]
        assert [p.get("class")[0] for p in parts] == [
            "pk-card-head",
            "pk-card-status",
            "pk-card-body",
        ]
    # The group pages stay reachable through the card's one action (notice pattern).
    action = cards["Dokumente"].select_one(".pk-card-head a.pk-btn")
    assert (action.get_text(strip=True), action["href"]) == ("Ansehen", "/groups/docs")
    assert not cards["Dokumente"].select(".pk-card-body ul, .pk-list")
    del world.net.delay["assist-api"]


# -- welcome (UXA-P13, PLT-58-A5) -------------------------------------------------------------


def test_the_welcome_leads_through_its_steps_without_script(
    catalog: Path, anna: TestClient, world: World
) -> None:
    doc = page(anna, "/")
    welcome = doc.select_one("main section.pk-welcome")
    assert welcome is not None
    # The block comes first in `main`, every step at the same place.
    assert doc.select_one("main > *") is welcome
    assert welcome["data-pk-welcome-step"] == "1"
    assert welcome.select_one("h2").get_text(strip=True) == "Das sind Ihre Module"
    assert "Schritt 1 von 6" in welcome.get_text()
    target = doc.select_one("[data-pk-welcome-target]")
    assert target.select_one("h2")["id"] == "modules"
    assert target.select("li.pk-tile")
    forms = welcome.select("form")
    assert [(f["method"], f["action"]) for f in forms] == [
        ("post", "/welcome/next"),
        ("post", "/welcome/skip"),
    ]
    labels = [f.select_one("button").get_text(strip=True) for f in forms]
    assert labels == ["Weiter", "Überspringen"]

    expected = {2: ("Hier finden Sie Ihre Aufgaben", "tasks"), 3: (None, "settings")}
    for step in (1, 2):
        r = anna.post("/welcome/next", data={"pk_csrf": token(anna), "step": str(step)})
        assert r.status_code == 303
        assert r.headers["location"] == f"/?welcome={step + 1}"
        doc = page(anna, r.headers["location"])
        welcome = doc.select_one("section.pk-welcome")
        assert welcome["data-pk-welcome-step"] == str(step + 1)
        title, heading = expected[step + 1]
        if title:
            assert welcome.select_one("h2").get_text(strip=True) == title
        assert doc.select_one("[data-pk-welcome-target] h2")["id"] == heading
        # The marked block keeps the head of a section, with the count on the tasks.
        head = doc.select_one("[data-pk-welcome-target] > .pk-section-head")
        assert head is not None and head.select_one("h2")["id"] == heading
        if heading == "tasks":
            assert head.select_one(".pk-section-count data[data-me-count]")["value"] == "2"
    assert welcome.select_one("h2").get_text(strip=True) == (
        "Hier stellen Sie Sprache und Benachrichtigungen ein"
    )
    # Then the pages of the area and the way to access (#84): no block of the
    # overview is marked, the text names the page in the navigation.
    later = {
        4: ("Ihre Anbindungen", "Meine Anbindungen"),
        5: ("Was über Sie gespeichert ist", "Meine Daten"),
        6: ("Wenn Ihnen der Zugang fehlt", "Rolle"),
    }
    for step in (3, 4, 5):
        r = anna.post("/welcome/next", data={"pk_csrf": token(anna), "step": str(step)})
        assert r.headers["location"] == f"/?welcome={step + 1}"
        doc = page(anna, r.headers["location"])
        welcome = doc.select_one("section.pk-welcome")
        title, named = later[step + 1]
        assert welcome.select_one("h2").get_text(strip=True) == title
        assert named in welcome.get_text()
        assert f"Schritt {step + 1} von 6" in welcome.get_text()
        if named == "Meine Daten":
            # The step promises no correction or deletion: business records offer neither.
            text = " ".join(welcome.get_text(" ").split())
            assert "exportieren Sie es und sehen, was Sie damit tun können." in text
            assert "berichtigen" not in text and "löschen" not in text
        assert doc.select_one("[data-pk-welcome-target]") is None
    # Nothing was written until the last step.
    assert world.prefs.writes == []
    r = anna.post("/welcome/next", data={"pk_csrf": token(anna), "step": "6"})
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert SEEN.match(world.prefs.records[ANNA]["welcome_seen"]["me"])
    assert page(anna, "/").select_one("section.pk-welcome") is None


def test_without_a_contact_point_the_welcome_says_to_ask_the_it(
    catalog: Path, world: World, client: TestClient
) -> None:
    """A greyed tile names nobody without a contact point: the steps do not promise it."""
    doc = json.loads(catalog.read_text(encoding="utf-8"))
    doc["branding"].pop("contact", None)
    catalog.write_text(json.dumps(doc), encoding="utf-8")
    sign_in(client, world.idp, "anna")
    first = page(client, "/?welcome=1").select_one("section.pk-welcome")
    assert first is not None
    text = " ".join(first.get_text(" ").split())
    assert "Fragen Sie Ihre IT nach Zugang." in text
    assert "nennt, wer Ihnen Zugang gibt" not in text
    last = page(client, "/?welcome=6").select_one("section.pk-welcome")
    assert last is not None
    text = " ".join(last.get_text(" ").split())
    assert "Fragen Sie Ihre IT nach Zugang" in text and "Die Seite nennt" not in text


def test_the_settings_step_names_both_buttons(catalog: Path, anna: TestClient) -> None:
    welcome = page(anna, "/?welcome=3").select_one("section.pk-welcome")
    assert welcome is not None
    assert "‚Ansehen‘ oder ‚Ändern‘ öffnet die Seite dazu." in welcome.get_text()


def test_skip_writes_welcome_seen_through_prefs_and_ends_the_welcome(
    anna: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    assert page(anna, "/").select_one("section.pk-welcome") is not None
    r = anna.post("/welcome/skip", data={"pk_csrf": token(anna)})
    assert r.status_code == 303 and r.headers["location"] == "/"
    # One PUT with only the area's own key, sent with the person's token for prefs.
    [(sub, if_match, body, cid)] = world.prefs.writes
    assert sub == ANNA and if_match.startswith('"') and cid
    assert list(body) == ["welcome_seen"] and list(body["welcome_seen"]) == ["me"]
    assert SEEN.match(body["welcome_seen"]["me"])
    assert ("PUT", ANNA, "papaia-me") in world.prefs.calls
    [row] = [r for r in audit_rows(caplog) if r["operation"] == "welcome"]
    assert row["result"] == "allowed" and row["correlation_id"] == cid
    assert row["catalog_id"] == "prefs"
    assert_values_absent(row.get("detail"), ("welcome_seen",), what="row detail")
    # Not shown again, also not after a new sign-in: the record in prefs decides.
    assert page(anna, "/").select_one("section.pk-welcome") is None
    anna.cookies.clear()
    sign_in(anna, world.idp, "anna")
    assert page(anna, "/").select_one("section.pk-welcome") is None


def test_the_welcome_keeps_nothing_in_the_area(anna: TestClient, world: World) -> None:
    anna.post("/welcome/skip", data={"pk_csrf": token(anna)})
    store = anna.app.state.sessions  # type: ignore[attr-defined]
    [session] = list(store._sessions.values())
    assert "welcome" not in repr(vars(session)).lower()


def test_help_starts_the_welcome_again(anna: TestClient, world: World) -> None:
    seen(world)
    doc = page(anna, "/help")
    form = doc.select_one('main form[action="/help/welcome"]')
    assert form["method"] == "post"
    assert form.select_one("button").get_text(strip=True) == "Begrüßung erneut zeigen"
    r = anna.post("/help/welcome", data={"pk_csrf": token(anna)})
    assert r.status_code == 303 and r.headers["location"] == "/?welcome=1"
    welcome = page(anna, "/?welcome=1").select_one("section.pk-welcome")
    assert welcome["data-pk-welcome-step"] == "1"
    assert world.prefs.writes == []


@pytest.mark.parametrize(
    ("path", "data"),
    [
        ("/welcome/next", {"step": "1"}),
        ("/welcome/next", {"step": "0", "pk_csrf": None}),
        ("/welcome/next", {"step": "7", "pk_csrf": None}),
        ("/welcome/next", {"step": "x", "pk_csrf": None}),
        ("/welcome/next", {"pk_csrf": None}),
        ("/welcome/skip", {"pk_csrf": None, "extra": "1"}),
        ("/welcome/skip", {}),
        ("/help/welcome", {"pk_csrf": None, "step": "1"}),
        ("/help/welcome", {"pk_csrf": "wrong"}),
    ],
)
def test_welcome_forms_refuse_a_wrong_token_and_unknown_fields(
    anna: TestClient, world: World, path: str, data: dict[str, str | None]
) -> None:
    form = {k: (token(anna) if v is None else v) for k, v in data.items()}
    r = anna.post(path, data=form)
    assert r.status_code in (400, 403)
    assert world.prefs.writes == []


def test_welcome_forms_need_a_session(client: TestClient) -> None:
    r = client.post("/welcome/skip", data={"pk_csrf": "x"})
    assert r.status_code in (302, 303)
    assert r.headers["location"].startswith("/auth/login")


@pytest.mark.parametrize("value", ["0", "7", "abc", "1x", ""])
def test_an_invalid_step_in_the_address_is_ignored(
    anna: TestClient, world: World, value: str
) -> None:
    seen(world)
    assert page(anna, f"/?welcome={value}").select_one("section.pk-welcome") is None


def test_prefs_down_shows_no_welcome_and_skip_says_not_saved(
    anna: TestClient, world: World
) -> None:
    world.prefs.fail_with = 503
    assert page(anna, "/").select_one("section.pk-welcome") is None
    r = anna.post("/welcome/skip", data={"pk_csrf": token(anna)})
    assert r.status_code == 503
    assert "Nicht gespeichert" in r.text


# -- Meine Daten ------------------------------------------------------------------------------


def test_my_data_is_one_card_per_module_with_a_table(anna: TestClient, world: World) -> None:
    world.flow.set(
        ANNA, "notifications", {"channels": ["mail"], "quiet_hours": True, "digest": "off"}
    )
    doc = page(anna, "/data")
    actions = doc.select_one("main .pk-cluster")
    assert [a.get_text(strip=True) for a in actions.select("a.pk-btn")] == [
        "Alle Daten exportieren",
        "Gedächtnis exportieren",
    ]
    cards = {c.select_one("h3").get_text(strip=True): c for c in doc.select("article.pk-card")}
    # One card per row: its table gets the full width of the content.
    assert {c.parent.get("class")[0] for c in cards.values()} == {"pk-stack"}
    flow = cards["Abläufe"]
    rows = categories(flow)
    assert "Einstellungen" in rows and "Einträge" in rows
    assert rows["Einstellungen"]["Anzahl"] == "1"
    assert rows["Einstellungen"]["Wozu"] == "Ihre Einstellungen."
    assert rows["Einstellungen"]["Aufbewahrung"] == "Bis Sie sie ändern."
    assert "Ansprechstelle für Datenschutz auf Antrag" in rows["Einstellungen"]["Löschen"]
    assert rows["Einträge"]["Wozu"] == "nicht angegeben"
    assert flow.select_one(".pk-card-body a.pk-btn")["href"] == "/data/flow"
    assist = cards["Assistant"]
    assert "Sie können diese Daten selbst löschen." in assist.get_text()
    docs = cards["Dokumente"]
    assert docs["data-pk-state"] == "unavailable"
    assert "Die Übersicht ist deshalb unvollständig." in docs.get_text()
    others = doc.select_one('main section[aria-labelledby="data-others"] ul.pk-list')
    assert len(others.select("li.pk-list-row")) == 2  # noqa: PLR2004


# -- search ----------------------------------------------------------------------------------


def test_search_hits_are_list_rows_with_module_and_group(anna: TestClient) -> None:
    doc = page(anna, "/search?q=Vertretung")
    form = doc.select_one('main [role="search"] form')
    assert form["method"] == "get" and form["action"] == "/search"
    assert form.select_one("input#q")["value"] == "Vertretung"
    rows = doc.select("main ul.pk-list > li.pk-list-row")
    hits = {r.select_one("a.pk-list-link")["href"]: r for r in rows}
    assert "/m/flow/deputies" in hits
    assert (
        hits["/m/flow/deputies"]
        .select_one(".pk-list-meta")
        .get_text(strip=True)
        .startswith("Abläufe")
    )


def test_search_without_hits_is_the_empty_state_with_the_term(anna: TestClient) -> None:
    doc = page(anna, "/search?q=Zeppelin")
    empty = doc.select_one('main .pk-empty[data-pk-state="empty"]')
    assert empty.get_text(strip=True) == "Keine Treffer für „Zeppelin“."
    assert doc.select("main li.pk-list-row") == []


# -- help ------------------------------------------------------------------------------------


def test_help_sections_are_cards_and_the_glossary_a_description_list(
    catalog: Path, anna: TestClient, world: World
) -> None:
    doc = page(anna, "/help")
    cards = {c.select_one("h3").get_text(strip=True): c for c in doc.select("article.pk-card")}
    assert list(cards) == ["Begriffe", "Ansprechstelle", "Begrüßung"]
    assert len(cards["Begriffe"].select("dl.pk-dl dt")) == 10  # noqa: PLR2004
    assert CONTACT in cards["Ansprechstelle"].get_text()
