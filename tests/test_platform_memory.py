"""'Gedächtnis' while the platform keeps it: the person's own memory (core `docs/memory.md`).

Checked against a stand-in that answers as the core's document says, not against a live
service. The entries of the company and of teams are in test_platform_memory_shared.py.
"""

from __future__ import annotations

import html
import json
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.ui.messages import UNDO_WINDOW_S
from platform_memory_world import (
    ANNA,
    BEN,
    HOST,
    SALES,
    catalog_entry,
    connect,
    declaration,
    install,
)
from platform_memory_world import service as memory_service
from test_a11y import check_page
from test_a11y_baseline import structure_problems
from test_contract_v2 import catalog_doc
from test_data import schema_problems
from test_fresh_login import age, fresh_sign_in, step_up_link
from test_memory import connect as connect_assistant

from app.core import states
from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, hidden, sign_in
from standins.memory import Entry
from standins.platform_memory import TOPICS, Own, PlatformMemory, Refused, Suggested

HOSTILE = "<img src=x onerror=alert(1)> \"&quot;' {{ 7*7 }} %(date)s </textarea><script>x</script>"


@pytest.fixture
def service(world: World) -> PlatformMemory:
    return connect(world)


def client_for(world: World, username: str) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, username)
        yield c


@pytest.fixture
def anna(world: World, service: PlatformMemory) -> Iterator[TestClient]:
    yield from client_for(world, "anna")


@pytest.fixture
def ben(world: World, service: PlatformMemory) -> Iterator[TestClient]:
    yield from client_for(world, "ben")


def soup(r: httpx.Response) -> BeautifulSoup:
    return BeautifulSoup(r.text, "html.parser")


def main_of(r: httpx.Response) -> Tag:
    main = soup(r).select_one("main")
    assert main is not None
    return main


def words(node: Tag | None) -> str:
    assert node is not None
    return " ".join(node.get_text(" ", strip=True).split())


def texts(r: httpx.Response, selector: str) -> list[str]:
    return [words(n) for n in main_of(r).select(selector)]


def form_of(r: httpx.Response, action: str) -> dict[str, str]:
    """The fields of the form that posts to `action`, as a browser would send them."""
    form = soup(r).select_one(f'form[action="{action}"]')
    assert form is not None, action
    out: dict[str, str] = {}
    for el in form.select("input, textarea, select"):
        name = str(el.get("name") or "")
        if el.name == "textarea":
            out[name] = el.get_text()
        elif el.get("type") not in ("checkbox", "radio") or el.has_attr("checked"):
            out[name] = str(el.get("value", "on"))
    return out


def submit(client: TestClient, page: str, **changed: str) -> httpx.Response:
    """Open the form page, fill it and send it."""
    shown = client.get(page)
    assert shown.status_code == 200, shown.text
    sent: httpx.Response = client.post(page, data={**form_of(shown, page), **changed})
    return sent


def bodies(service: PlatformMemory) -> list[Any]:
    return [json.loads(w[4]) if w[4] else None for w in service.writes()]


def entry(service: PlatformMemory, start: str, sub: str = ANNA) -> Own:
    return next(e for e in service.own[sub] if e.text.startswith(start))


# -- what the model knows ---------------------------------------------------------------


@pytest.mark.parametrize("view", ["chat", "work"])
def test_the_page_shows_exactly_what_the_model_reads_in_its_order(
    anna: TestClient, service: PlatformMemory, view: str
) -> None:
    r = anna.get("/memory", params={"view": view})
    assert r.status_code == 200
    known, _left = service.known(ANNA, view)
    assert texts(r, "[data-known] [data-entry-text]") == [e["text"] for e in known]
    rows = main_of(r).select("[data-known] [data-line]")
    assert [str(row["data-level"]) for row in rows] == [e["level"] for e in known]
    for row, e in zip(rows, known, strict=True):
        assert ("verbindlich" in words(row)) is e["binding"]
        source = {
            "company": "Unternehmen",
            "team": f"Team {e['team']}",
            "person": "Von Ihnen",
            "module": "Von Ihnen, nur hier",
        }[e["level"]]
        assert source in words(row)
    current = main_of(r).select_one('[data-memory-views] [aria-current="true"]')
    assert words(current) == {"chat": "Chat", "work": "Arbeitsplatz"}[view]


def test_what_found_no_room_is_named_as_left_out(anna: TestClient, service: PlatformMemory) -> None:
    service.team_room = 40
    r = anna.get("/memory")
    _known, left = service.known(ANNA, "chat")
    assert left
    assert texts(r, "[data-left-out] [data-entry-text]") == [e["text"] for e in left]
    assert "Aus Platzgründen weggelassen" in words(main_of(r))
    service.team_room = 10000
    assert "Ein Modell mit wenig Platz bekommt nur einen Teil davon" in words(main_of(r))
    assert "weggelassen" not in words(main_of(anna.get("/memory")))


def test_the_page_says_when_the_own_memory_is_off_here(
    anna: TestClient, service: PlatformMemory
) -> None:
    assert main_of(anna.get("/memory")).select_one("[data-own-off]") is None
    service.settings[ANNA] = {
        "enabled": True,
        "learning": "ask",
        "modules_off": ["work"],
    }
    assert main_of(anna.get("/memory")).select_one("[data-own-off]") is None
    r = anna.get("/memory?view=work")
    assert main_of(r).select_one("[data-own-off]") is not None
    assert "person" not in {str(n["data-level"]) for n in main_of(r).select("[data-line]")}


def test_waiting_suggestions_are_announced_and_led_to(anna: TestClient) -> None:
    main = main_of(anna.get("/memory"))
    note = main.select_one("[data-waiting]")
    assert "2 Vorschläge warten auf Ihre Entscheidung." in words(note)
    assert main.select_one('[data-waiting] a[href="/memory/proposals"]') is not None


def test_an_empty_memory_reads_calmly(anna: TestClient, service: PlatformMemory) -> None:
    service.own.clear()
    service.versions.clear()
    service.suggestions.clear()
    r = anna.get("/memory")
    assert r.status_code == 200
    assert "Noch nichts." in words(main_of(r))
    assert main_of(r).select("[data-known], [data-waiting]") == []
    assert "Noch nichts da." in words(main_of(anna.get("/memory/mine")))
    assert "Keine Vorschläge." in words(main_of(anna.get("/memory/proposals")))


@pytest.mark.parametrize(
    "path", ["/memory?view=mail", "/memory?view=chat&view=work", "/memory?x=1", "/memory/mine?x=1"]
)
def test_an_unknown_parameter_is_refused_before_the_service(
    anna: TestClient, service: PlatformMemory, path: str
) -> None:
    before = len(service.seen)
    assert anna.get(path).status_code == 400
    assert len(service.seen) == before


def test_one_line_outside_its_shape_refuses_the_whole_answer(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page claims to show everything, so it never leaves a line out without a word."""
    real = service.known

    def odd(sub: str, module: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        rows, left = real(sub, module)
        rows[1]["level"] = "ward"
        return rows, left

    monkeypatch.setattr(service, "known", odd)
    r = anna.get("/memory")
    assert r.status_code == 503
    assert main_of(r).select("[data-line]") == []
    assert "Gedächtnis ist gerade nicht erreichbar." in words(main_of(r))


# -- her entries ------------------------------------------------------------------------


def test_the_list_names_kind_place_origin_and_date(anna: TestClient) -> None:
    r = anna.get("/memory/mine")
    rows = {words(li.select_one("[data-entry-text]")): words(li) for li in main_of(r).select("li")}
    assert len(rows) == 4
    typed = rows["Antworten gern in Stichpunkten."]
    assert "Wunsch · überall · Von Ihnen eingetragen am Di., 01.12.2026" in typed
    said = rows["Arbeitet halbtags, dienstags bis donnerstags."]
    assert "Tatsache · überall · Auf Ihre Bitte gemerkt am" in said
    learned = rows["Tabellen lieber als Fließtext."]
    assert "nur am Arbeitsplatz · Aus einem Gespräch gelernt am" in learned
    assert "nur im Chat" in rows["Betreut die Kunden in Niederbayern."]


def test_search_and_pages(anna: TestClient, service: PlatformMemory) -> None:
    service.own[ANNA] = [Own(f"Eintrag Nummer {n:03d}") for n in range(60)]
    first = anna.get("/memory/mine")
    assert len(texts(first, "[data-entry-text]")) == 50
    assert "60 Einträge" in words(main_of(first))
    more = main_of(first).select_one("a[data-more]")
    assert more is not None
    second = anna.get(str(more["href"]))
    shown = texts(first, "[data-entry-text]") + texts(second, "[data-entry-text]")
    assert sorted(shown) == [f"Eintrag Nummer {n:03d}" for n in range(60)]
    assert main_of(second).select_one("a[data-more]") is None
    assert main_of(second).select_one('a[href="/memory/mine"]') is not None
    found = anna.get("/memory/mine", params={"q": "nummer 042"})
    assert texts(found, "[data-entry-text]") == ["Eintrag Nummer 042"]
    nothing = anna.get("/memory/mine", params={"q": "zzz"})
    assert "Kein Eintrag enthält diesen Text." in words(main_of(nothing))
    short = anna.get("/memory/mine", params={"q": "z"})
    assert short.status_code == 422
    field = main_of(short).select_one("#memory-q")
    assert field is not None and field["aria-invalid"] == "true"
    assert anna.get("/memory/mine", params={"page": "../x"}).status_code == 400


def test_a_new_entry_counts_at_once_and_can_be_taken_back(
    anna: TestClient, service: PlatformMemory
) -> None:
    r = submit(
        anna, "/memory/mine/new", text="Quellen bitte\r\nimmer nennen.", kind="rule", scope="chat"
    )
    assert (r.status_code, r.headers["location"]) == (303, "/memory/mine")
    # An entry is one line: the break of the text field became a space.
    assert bodies(service) == [
        {"text": "Quellen bitte immer nennen.", "kind": "rule", "scope": "chat"}
    ]
    page = anna.get("/memory/mine")
    notice = main_of(page).select_one("#notice")
    assert notice is not None and notice["role"] == "status" and notice.has_attr("autofocus")
    assert "Gespeichert." in words(notice) and "Rückgängig" in words(notice)
    assert "Quellen bitte immer nennen." in [e["text"] for e in service.known(ANNA, "chat")[0]]
    undone = anna.post("/memory/undo", data=form_of(page, "/memory/undo"))
    assert (undone.status_code, undone.headers["location"]) == (303, "/memory/mine")
    assert "Quellen bitte immer nennen." not in service.texts(ANNA)
    assert "Rückgängig gemacht." in words(main_of(anna.get("/memory/mine")))


def test_the_same_form_sent_twice_writes_once(anna: TestClient, service: PlatformMemory) -> None:
    data = {**form_of(anna.get("/memory/mine/new"), "/memory/mine/new"), "text": "Nur einmal."}
    first = anna.post("/memory/mine/new", data=data)
    second = anna.post("/memory/mine/new", data=data)
    assert (first.status_code, second.status_code) == (303, 303)
    assert service.texts(ANNA).count("Nur einmal.") == 1
    keys = {w[3]["idempotency-key"] for w in service.writes()}
    assert keys == {f'"{data["_idempotency"]}"'}
    assert str(uuid.UUID(data["_idempotency"])) == data["_idempotency"]


def test_a_change_goes_out_with_the_version_seen_and_can_be_taken_back(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = entry(service, "Antworten")
    page = f"/memory/mine/{e.id}"
    seen = form_of(anna.get(page), page)
    assert (seen["text"], seen["kind"], seen["scope"]) == (e.text, "rule", "all")
    r = submit(anna, page, text="Antworten bitte sehr kurz.", scope="work")
    assert (r.status_code, r.headers["location"]) == (303, "/memory/mine")
    (write,) = service.writes()
    assert write[3]["if-match"] == f'"{e.id}-1"'
    assert (e.text, e.module) == ("Antworten bitte sehr kurz.", "work")
    shown = anna.get("/memory/mine")
    assert "Geändert." in words(main_of(shown).select_one("#notice"))
    anna.post("/memory/undo", data=form_of(shown, "/memory/undo"))
    assert (e.text, e.module) == ("Antworten gern in Stichpunkten.", None)


def test_a_version_changed_elsewhere_is_shown_beside_the_persons_text(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = entry(service, "Antworten")
    page = f"/memory/mine/{e.id}"
    data = {**form_of(anna.get(page), page), "text": "Meine neue Fassung."}
    e.text, e.version = "Woanders geändert.", 2
    r = anna.post(page, data=data)
    assert r.status_code == 409
    assert e.text == "Woanders geändert."
    main = main_of(r)
    assert "Das wurde inzwischen an anderer Stelle geändert." in words(main.select_one("#notice"))
    assert "Woanders geändert." in words(main.select_one("[data-current]"))
    again = form_of(r, page)
    assert again["text"] == "Meine neue Fassung."
    # Now she has seen the current version: saving again replaces it.
    assert again["_etag"] == e.etag
    assert anna.post(page, data=again).status_code == 303
    assert e.text == "Meine neue Fassung."


def test_an_entry_deleted_meanwhile_leaves_her_text_as_a_new_one(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = entry(service, "Antworten")
    page = f"/memory/mine/{e.id}"
    data = {**form_of(anna.get(page), page), "text": "Das soll bleiben."}
    service.own[ANNA].remove(e)
    r = anna.post(page, data=data)
    assert r.status_code == 404
    assert "Dieser Eintrag wurde inzwischen gelöscht." in words(main_of(r))
    again = form_of(r, "/memory/mine/new")
    assert again["text"] == "Das soll bleiben."
    assert anna.post("/memory/mine/new", data=again).status_code == 303
    assert "Das soll bleiben." in service.texts(ANNA)


def test_deleting_asks_first_and_is_gone(anna: TestClient, service: PlatformMemory) -> None:
    e = entry(service, "Betreut")
    page = f"/memory/mine/{e.id}/delete"
    r = anna.get(page)
    dialog = main_of(r).select_one("dialog[open]")
    assert "„Betreut die Kunden in Niederbayern.“ wird endgültig gelöscht." in words(dialog)
    focus = main_of(r).select_one("[autofocus]")
    assert words(focus) == "Abbrechen"
    unconfirmed = {k: v for k, v in form_of(r, page).items() if k != "_confirmed"}
    assert anna.post(page, data=unconfirmed).headers["location"] == page
    assert service.writes() == []
    done = anna.post(page, data=form_of(r, page))
    assert (done.status_code, done.headers["location"]) == (303, "/memory/mine")
    assert e not in service.own[ANNA]
    assert "Gelöscht. Kennung:" in words(main_of(anna.get("/memory/mine")))
    # A second click on the same dialog is the same request.
    assert anna.post(page, data=form_of(r, page)).status_code == 303
    assert len(service.log) == 1


def test_deleting_an_entry_changed_meanwhile_deletes_nothing(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = entry(service, "Betreut")
    page = f"/memory/mine/{e.id}/delete"
    data = form_of(anna.get(page), page)
    e.version = 2
    r = anna.post(page, data=data)
    assert r.status_code == 409
    assert e in service.own[ANNA]
    notice = words(main_of(r).select_one("#notice"))
    assert "inzwischen an anderer Stelle geändert" in notice and "Es wurde nichts" in notice
    assert "Ihr Text" not in notice


# -- delete all -------------------------------------------------------------------------


def test_deleting_all_needs_a_fresh_sign_in_and_the_number(
    anna: TestClient, world: World, service: PlatformMemory
) -> None:
    page = "/memory/mine/delete-all"
    age(anna, 3600)
    r = anna.get(page)
    assert "neu an" in words(main_of(r)) or "erneut an" in words(main_of(r))
    fresh = fresh_sign_in(anna, world, step_up_link(r.text))
    # An earlier version of one entry and the suggestion to delete another go along;
    # the number she types and reads stays the number of her entries.
    first, second = service.entries(ANNA)[:2]
    earlier = Own("Früher so.", state="replaced", replaced_by=first.id)
    ended = Own("Gilt nicht mehr.", state="proposed", replaces=second.id, ends=True)
    service.own[ANNA] += [earlier, ended]
    r = anna.get(fresh.headers["location"])
    assert "Alle 4 Einträge löschen?" in r.text
    said = words(main_of(r))
    assert "mit ihren früheren Fassungen und den Vorschlägen, sie zu löschen" in said
    assert "Andere offene Vorschläge und Ihre Einstellungen bleiben." in said
    data = form_of(r, page)
    wrong = anna.post(page, data={**data, "confirm_count": "3"})
    assert wrong.status_code == 422 and "Geben Sie die Zahl 4 ein." in wrong.text
    assert service.writes() == []
    done = anna.post(page, data={**form_of(wrong, page), "confirm_count": "4"})
    assert (done.status_code, done.headers["location"]) == (303, "/memory/mine")
    assert service.texts(ANNA) == []
    assert len(service.entries(ANNA, "proposed")) == 2, "open suggestions stay"
    assert service.texts(BEN) == ["Ben trinkt keinen Kaffee."]
    receipt = words(main_of(anna.get("/memory/mine")))
    assert "4 Einträge gelöscht, mit ihren früheren Fassungen." in receipt


def test_deleting_all_with_an_old_session_sends_nothing(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/mine/delete-all"
    data = {**form_of(anna.get(page), page), "confirm_count": "4"}
    age(anna, 3600)
    r = anna.post(page, data=data)
    assert "/auth/step-up" in r.text
    assert service.writes() == []


def test_the_services_own_check_of_the_sign_in_is_the_control(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/mine/delete-all"
    service.step_up_window = -1
    r = anna.post(page, data={**form_of(anna.get(page), page), "confirm_count": "4"})
    assert "/auth/step-up" in r.text
    assert len(service.texts(ANNA)) == 4


def test_an_entry_added_meanwhile_stops_deleting_all(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/mine/delete-all"
    data = {**form_of(anna.get(page), page), "confirm_count": "4"}
    service.own[ANNA].append(Own("Neu dazugekommen."))
    r = anna.post(page, data=data)
    assert r.status_code == 409
    assert "Alle 5 Einträge löschen?" in r.text
    assert len(service.texts(ANNA)) == 5


# -- suggestions ------------------------------------------------------------------------


def test_keeping_a_suggestion_replaces_the_entry_it_contradicts(
    anna: TestClient, service: PlatformMemory
) -> None:
    p = entry(service, "Arbeitet seit")
    action = f"/memory/proposals/{p.id}/confirm"
    r = anna.post(action, data=form_of(anna.get("/memory/proposals"), action))
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert bodies(service) == [{}]
    assert "Arbeitet seit Dezember in Vollzeit." in service.texts(ANNA)
    assert "Arbeitet halbtags, dienstags bis donnerstags." not in service.texts(ANNA)
    assert "Gemerkt." in words(main_of(anna.get("/memory/proposals")))


def test_a_suggestion_can_be_changed_before_it_is_kept(
    anna: TestClient, service: PlatformMemory
) -> None:
    p = entry(service, "Möchte Zahlen")
    page = f"/memory/proposals/{p.id}"
    r = submit(anna, page, text="Zahlen bitte mit Quelle und Datum.", scope="work")
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert (p.state, p.text, p.module) == ("active", "Zahlen bitte mit Quelle und Datum.", "work")


def test_rejecting_is_one_click_and_can_be_thought_over(
    anna: TestClient, service: PlatformMemory
) -> None:
    p = entry(service, "Möchte Zahlen")
    action = f"/memory/proposals/{p.id}/reject"
    r = anna.post(action, data=form_of(anna.get("/memory/proposals"), action))
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert p not in service.own[ANNA]
    page = anna.get("/memory/proposals")
    assert "Abgelehnt." in words(main_of(page).select_one("#notice"))
    assert "Doch behalten" in words(main_of(page).select_one("#notice"))
    anna.post("/memory/undo", data=form_of(page, "/memory/undo"))
    assert "Möchte Zahlen immer mit Quelle." in service.texts(ANNA)


@pytest.mark.parametrize("ends", [True, False])
def test_no_taking_back_where_adding_would_not_be_the_same(
    anna: TestClient, service: PlatformMemory, ends: bool
) -> None:
    """Adding the sentence as a new entry would leave the entry it was about beside it."""
    _old, end = ending(service)
    end.ends = ends
    action = f"/memory/proposals/{end.id}/reject"
    anna.post(action, data=form_of(anna.get("/memory/proposals"), action))
    main = main_of(anna.get("/memory/proposals"))
    assert "Abgelehnt." in words(main.select_one("#notice"))
    assert main.select_one('form[action="/memory/undo"]') is None
    sessions = anna.app.state.sessions  # type: ignore[attr-defined]
    assert all(not s.memory_undo for s in sessions.all())


def test_a_suggestion_decided_elsewhere_says_so(anna: TestClient, service: PlatformMemory) -> None:
    p = entry(service, "Möchte Zahlen")
    page = anna.get("/memory/proposals")
    service.own[ANNA].remove(p)
    for what in ("confirm", "reject"):
        action = f"/memory/proposals/{p.id}/{what}"
        r = anna.post(action, data=form_of(page, action))
        assert r.status_code == 404
        assert "Das gibt es nicht mehr." in words(main_of(r).select_one("#notice"))


@pytest.mark.parametrize(
    ("changed", "text"),
    [
        ({"learning": "off"}, "Das Lernen ist ausgeschaltet."),
        ({"learning": "silent"}, "Gelerntes zählt sofort"),
        ({"enabled": False}, "Ihr Gedächtnis ist ausgeschaltet."),
        ({}, "Wenn Sie in einem Gespräch etwas Bleibendes über sich sagen"),
    ],
)
def test_without_suggestions_the_page_says_why(
    anna: TestClient, service: PlatformMemory, changed: dict[str, Any], text: str
) -> None:
    service.own[ANNA] = []
    base = {"enabled": True, "learning": "ask", "modules_off": []}
    service.settings[ANNA] = {**base, **changed}
    assert text in words(main_of(anna.get("/memory/proposals")))


def test_a_learned_entry_that_would_end_says_when_and_can_be_kept(
    anna: TestClient, service: PlatformMemory
) -> None:
    learned = Own("Mag Tabellen.", origin="learned", expires="2027-01-23")
    confirmed = Own("Schon bestätigt.", origin="learned")
    service.own[ANNA] = [learned, confirmed]
    r = anna.get("/memory/mine")
    row = words(main_of(r).select_one(f'[data-entry="{learned.id}"]'))
    assert "Endet am 23.01.2027, wenn Sie es nicht behalten" in row
    assert "Endet" not in words(main_of(r).select_one(f'[data-entry="{confirmed.id}"]'))
    actions = [str(f["action"]) for f in main_of(r).select('form[action$="/keep"]')]
    assert actions == [f"/memory/mine/{learned.id}/keep"]
    assert anna.post(actions[0], data=form_of(r, actions[0])).status_code == 303
    assert bodies(service) == [{}]
    after = main_of(anna.get("/memory/mine"))
    assert "bleibt, bis Sie ihn löschen" in words(after)
    assert after.select('form[action$="/keep"]') == []


def test_a_suggestion_names_the_entry_it_takes_the_place_of(
    anna: TestClient, service: PlatformMemory
) -> None:
    p, other = entry(service, "Arbeitet seit"), entry(service, "Möchte Zahlen")
    main = main_of(anna.get("/memory/proposals"))
    card = words(main.select_one(f'[data-proposal="{p.id}"]'))
    assert "Tritt an die Stelle von: Arbeitet halbtags, dienstags bis donnerstags." in card
    assert "Stelle" not in words(main.select_one(f'[data-proposal="{other.id}"]'))


# -- a suggestion that deletes an entry ------------------------------------------------


NORDLICHT = "Leitet das Projekt Nordlicht."


def unanswered(
    service: PlatformMemory, monkeypatch: pytest.MonkeyPatch, method: str, tail: str
) -> None:
    """The service does not answer `method` calls of paths ending in `tail`."""
    answer = service.answer

    def down(verb: str, path: str, *rest: Any) -> Any:
        if verb == method and path.endswith(tail):
            raise Refused(503, "maintenance")
        return answer(verb, path, *rest)

    monkeypatch.setattr(service, "answer", down)


def ending(service: PlatformMemory, said: str = "Nordlicht wurde eingestellt.") -> tuple[Own, Own]:
    """An entry and the suggestion that says it no longer holds."""
    old = Own(NORDLICHT)
    end = Own(said, origin="learned", state="proposed", replaces=old.id, ends=True)
    service.own[ANNA] = [old, end]
    return old, end


@pytest.mark.parametrize("said", ["Nordlicht wurde eingestellt.", NORDLICHT])
def test_a_suggestion_that_deletes_an_entry_says_so_and_offers_no_keep(
    anna: TestClient, service: PlatformMemory, said: str
) -> None:
    _old, end = ending(service, said)
    main = main_of(anna.get("/memory/proposals"))
    card = main.select_one(f'[data-proposal="{end.id}"]')
    assert card is not None
    assert f"Beim Zustimmen wird gelöscht: {NORDLICHT}" in words(card)
    assert "Tritt an die Stelle von" not in words(card)
    assert card.select(f'form[action="/memory/proposals/{end.id}/confirm"]') == []
    assert card.select_one(f'a[href="/memory/proposals/{end.id}/remove"]') is not None
    assert card.select_one(f'form[action="/memory/proposals/{end.id}/reject"]') is not None


def test_deleting_through_a_suggestion_asks_first_and_says_what_happened(
    anna: TestClient, service: PlatformMemory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _old, end = ending(service)
    page = f"/memory/proposals/{end.id}/remove"
    dialog = anna.get(page)
    assert NORDLICHT in words(main_of(dialog))
    assert "früheren Fassungen endgültig gelöscht" in words(main_of(dialog))
    assert service.writes() == []
    data = form_of(dialog, page)
    unconfirmed = anna.post(page, data={k: v for k, v in data.items() if k != "_confirmed"})
    assert (unconfirmed.status_code, unconfirmed.headers["location"]) == (303, page)
    assert service.writes() == []
    r = anna.post(page, data=data)
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert service.own[ANNA] == []
    said = words(main_of(anna.get("/memory/proposals")).select_one("#notice"))
    assert "Gelöscht, mit den früheren Fassungen." in said
    assert "Gemerkt" not in said
    done = [r["operation"] for r in audit_rows(caplog) if r["operation"].startswith("me.")]
    assert done == ["me.confirm_delete"]


def test_an_old_keep_button_deletes_nothing(anna: TestClient, service: PlatformMemory) -> None:
    p = entry(service, "Arbeitet seit")
    action = f"/memory/proposals/{p.id}/confirm"
    data = form_of(anna.get("/memory/proposals"), action)
    _old, end = ending(service)
    r = anna.post(f"/memory/proposals/{end.id}/confirm", data={**data, "_etag": end.etag})
    assert (r.status_code, r.headers["location"]) == (303, f"/memory/proposals/{end.id}/remove")
    assert service.writes() == []


@pytest.mark.parametrize(
    "typed", ["Nordlicht wurde eingestellt.", "  Nordlicht wurde  eingestellt.\u200d"]
)
def test_a_deleting_suggestion_saved_unchanged_sends_nothing(
    anna: TestClient, service: PlatformMemory, typed: str
) -> None:
    _old, end = ending(service)
    page = f"/memory/proposals/{end.id}"
    form = anna.get(page)
    warning = main_of(form).select_one("[data-removes]")
    assert NORDLICHT in words(warning)
    assert "Mit neuem Text ersetzt Ihr Satz hier den Eintrag" in words(warning)
    r = submit(anna, page, text=typed, scope="work")
    assert r.status_code == 422
    assert "Der Text ist unverändert." in words(main_of(r).select_one("#text-error"))
    assert main_of(r).select_one(f'a[href="{page}/remove"]') is not None
    assert service.writes() == []


def test_a_deleting_suggestion_with_a_new_text_replaces_the_entry(
    anna: TestClient, service: PlatformMemory
) -> None:
    old, end = ending(service)
    r = submit(anna, f"/memory/proposals/{end.id}", text="Leitet jetzt das Projekt Südlicht.")
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert service.texts(ANNA) == ["Leitet jetzt das Projekt Südlicht."]
    assert old.state == "replaced"
    said = words(main_of(anna.get("/memory/proposals")).select_one("#notice"))
    assert "anstelle des früheren Eintrags" in said


def test_deleting_sent_again_does_not_claim_that_nothing_changed(
    anna: TestClient, service: PlatformMemory
) -> None:
    _old, end = ending(service)
    page = f"/memory/proposals/{end.id}/remove"
    data = form_of(anna.get(page), page)
    assert anna.post(page, data=data).status_code == 303
    again = anna.post(page, data=data)
    assert (again.status_code, again.headers["location"]) == (303, "/memory/proposals")
    said = words(main_of(anna.get("/memory/proposals")).select_one("#notice"))
    assert "Über diesen Vorschlag ist schon entschieden." in said
    assert "Nichts wurde geändert" not in said


def test_only_a_deleting_suggestion_has_the_dialog(
    anna: TestClient, service: PlatformMemory
) -> None:
    p = entry(service, "Arbeitet seit")
    page = f"/memory/proposals/{p.id}/remove"
    r = anna.get(page)
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    data = {
        "csrf_token": csrf(anna, "/memory/proposals"),
        "_etag": p.etag,
        "_idempotency": str(uuid.uuid4()),
        "_confirmed": "yes",
    }
    r = anna.post(page, data=data)
    assert (r.status_code, r.headers["location"]) == (303, "/memory/proposals")
    assert service.writes() == [] and p.state == "proposed"


@pytest.mark.parametrize("step", ["confirm", "remove", ""])
def test_nothing_is_decided_while_the_suggestion_cannot_be_read(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _old, end = ending(service)
    page = f"/memory/proposals/{end.id}"
    data = {
        "csrf_token": csrf(anna, "/memory/proposals"),
        "_etag": end.etag,
        "_idempotency": str(uuid.uuid4()),
        "_confirmed": "yes",
    }
    if not step:
        data = {**form_of(anna.get(page), page), "text": "Etwas anderes."}
    unanswered(service, monkeypatch, "GET", "/proposals/items")
    sent = data if step != "confirm" else {k: v for k, v in data.items() if k != "_confirmed"}
    r = anna.post(f"{page}/{step}".rstrip("/"), data=sent)
    assert r.status_code == 503
    assert "Diesmal wurde nichts gesendet." in words(main_of(r).select_one("#notice"))
    assert service.writes() == []


# -- what is deleted does not wait to be brought back ----------------------------------


def waiting_texts(client: TestClient) -> str:
    """Everything the area holds in its sessions to take back or to show in a form again."""
    sessions = client.app.state.sessions.all()  # type: ignore[attr-defined]
    return repr([(s.memory_undo, s.drafts) for s in sessions])


@pytest.mark.parametrize("step", ["delete", "delete_all", "erase", "remove"])
def test_deleting_leaves_no_earlier_text_behind(
    anna: TestClient, service: PlatformMemory, step: str
) -> None:
    _old, end = ending(service)
    end.ends = step == "remove"
    e = Own("Alter Wortlaut.")
    service.own[ANNA].append(e)
    # Changed: the earlier wording waits to be brought back.
    submit(anna, f"/memory/mine/{e.id}", text="Neuer Wortlaut.")
    assert "Alter Wortlaut." in waiting_texts(anna)
    for session in anna.app.state.sessions.all():  # type: ignore[attr-defined]
        session.drafts["/memory/mine/new"] = {"form": {"text": "Getippt."}}
    page = {
        "delete": f"/memory/mine/{e.id}/delete",
        "delete_all": "/memory/mine/delete-all",
        "erase": "/data/papaia-memory/memory/erase",
        "remove": f"/memory/proposals/{end.id}/remove",
    }[step]
    data = form_of(anna.get(page), page)
    if step == "delete_all":
        data["confirm_count"] = "2"
    assert anna.post(page, data=data).status_code == 303
    held = waiting_texts(anna)
    assert "Alter Wortlaut." not in held and "Getippt." not in held


def test_what_could_be_taken_back_is_dropped_once_its_time_is_over(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    e = entry(service, "Arbeitet halbtags")
    submit(anna, f"/memory/mine/{e.id}", text="Neuer Wortlaut.")
    assert "Arbeitet halbtags" in waiting_texts(anna)
    later = states.now() + UNDO_WINDOW_S + 1
    monkeypatch.setattr(states, "now", lambda: later)
    anna.get("/memory")
    assert "Arbeitet halbtags" not in waiting_texts(anna)


def test_an_answer_outside_its_shape_is_logged_by_place_only(
    anna: TestClient, service: PlatformMemory, caplog: pytest.LogCaptureFixture
) -> None:
    service.own[ANNA][0].kind = "Geheimer Wortlaut"
    with caplog.at_level(logging.WARNING, "app.core.platform_memory"):
        assert anna.get("/memory/mine").status_code == 503
    said = [r.getMessage() for r in caplog.records if r.name == "app.core.platform_memory"]
    assert said and all("Geheimer" not in line for line in said)
    assert any("kind" in line for line in said)


# -- what the installation switched off ------------------------------------------------


@pytest.mark.parametrize("path", ["/memory/settings", "/memory/proposals"])
def test_learning_switched_off_for_everyone_is_said_plainly(
    anna: TestClient, service: PlatformMemory, path: str
) -> None:
    said = "Das Lernen ist in dieser Installation ausgeschaltet."
    assert said not in words(main_of(anna.get(path)))
    service.learning = False
    r = anna.get(path)
    assert said in words(main_of(r).select_one("[data-off-here]"))
    assert check_page(r.text) == []
    if path.endswith("proposals"):
        # What already waits can still be decided; without any, no false promise.
        assert main_of(r).select("[data-proposal]")
        service.own[ANNA] = []
        assert "erscheint es hier" not in words(main_of(anna.get(path)))


def test_personal_entries_switched_off_for_everyone_are_said_in_the_settings(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.personal = False
    said = words(main_of(anna.get("/memory/settings")).select_one("[data-off-here]"))
    assert "Persönliche Einträge sind in dieser Installation ausgeschaltet." in said


@pytest.mark.parametrize("answer", ["missing", "down"])
def test_an_installation_that_does_not_say_is_not_called_off(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    from standins.platform_memory import Refused  # noqa: PLC0415

    real = service._shared

    def older(*args: Any) -> Any:
        if answer == "down":
            raise Refused(503, "maintenance")
        status, body = real(*args)
        return status, {k: v for k, v in body.items() if k != "installation"}

    monkeypatch.setattr(service, "_shared", older)
    for path in ("/memory/settings", "/memory/proposals"):
        r = anna.get(path)
        assert r.status_code == 200
        assert main_of(r).select("[data-off-here]") == []


# -- settings ---------------------------------------------------------------------------


def test_the_settings_say_where_the_memory_counts(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/settings"
    shown = form_of(anna.get(page), page)
    names = ("enabled", "on_chat", "on_work", "learning")
    assert [shown.get(n) for n in names] == ["on", "on", "on", "ask"]
    data = {k: v for k, v in shown.items() if k != "on_work"}
    r = anna.post(page, data={**data, "learning": "silent"})
    assert (r.status_code, r.headers["location"]) == (303, page)
    wanted = {
        "enabled": True,
        "learning": "silent",
        "modules_off": ["work"],
        "contribute": True,
    }
    assert bodies(service) == [wanted] and service.settings[ANNA] == wanted
    after = anna.get(page)
    assert "Gespeichert." in words(main_of(after).select_one("#notice"))
    anna.post("/memory/undo", data=form_of(after, "/memory/undo"))
    assert service.settings[ANNA]["learning"] == "ask"
    assert service.settings[ANNA]["modules_off"] == []


def test_a_save_sends_exactly_the_switches_the_service_takes(
    anna: TestClient, service: PlatformMemory
) -> None:
    assert submit(anna, "/memory/settings", learning="off").status_code == 303
    assert set(bodies(service)[-1]) == {"enabled", "learning", "modules_off", "contribute"}


def test_the_settings_say_what_an_erasure_takes_and_leaves(
    anna: TestClient, service: PlatformMemory
) -> None:
    submit(anna, "/memory/settings", learning="off")
    text = words(main_of(anna.get("/memory/settings")))
    assert "Ihre Einstellungen auf dieser Seite bleiben." in text
    page = "/data/papaia-memory/memory/erase"
    anna.post(page, data=form_of(anna.get(page), page))
    assert form_of(anna.get("/memory/settings"), "/memory/settings")["learning"] == "off"
    assert [s for s in service.suggestions if s.sub == ANNA] == []


def test_each_way_of_learning_is_explained(anna: TestClient) -> None:
    text = words(main_of(anna.get("/memory/settings")))
    for sentence in (
        "Vorschläge warten, bis ich entscheide",
        "endet nach 30 Tagen, wenn ich es nicht bestätige",
        "Es zählt nur, was ich selbst eintrage",
        "nie die Antworten und keine Dateien",
        "in einer kurzen eigenen Nachricht",
        "Eine Nachricht kann bis zu drei Einträge vergessen",
    ):
        assert sentence in text


def test_settings_changed_elsewhere_show_the_current_state(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/settings"
    data = form_of(anna.get(page), page)
    service.settings[ANNA] = {
        "enabled": False,
        "learning": "off",
        "modules_off": [],
        "contribute": True,
    }
    r = anna.post(page, data={**data, "learning": "silent"})
    assert r.status_code == 409
    now = form_of(r, page)
    assert now["learning"] == "off" and "enabled" not in now
    assert service.settings[ANNA]["learning"] == "off"


SAID = "Rechnungen gehen über DATEV."


@pytest.fixture
def gathers(service: PlatformMemory) -> PlatformMemory:
    service.gather = {"company": "review", "team": "off"}
    service.contributions = {
        ANNA: [Own(SAID, expires="2027-01-20")],
        BEN: [Own("Ben sagt etwas anderes.", expires="2027-01-21")],
    }
    return service


def test_she_sees_what_waits_from_her_and_takes_it_back(
    anna: TestClient, gathers: PlatformMemory
) -> None:
    page = "/memory/settings"
    text = words(main_of(anna.get(page)))
    assert SAID in text and "Ben sagt" not in text
    assert "20.01.2027" in text or "20. Januar 2027" in text
    [item] = gathers.contributions[ANNA]
    action = f"/memory/contributions/{item.id}/delete"
    assert anna.post(action, data=form_of(anna.get(page), action)).status_code == 303
    after = words(main_of(anna.get(page)))
    assert SAID not in after and "Zurückgenommen." in after
    assert gathers.contributions[ANNA] == [] and len(gathers.contributions[BEN]) == 1


def test_she_steps_out_and_what_waited_goes_with_it(
    anna: TestClient, gathers: PlatformMemory
) -> None:
    page = "/memory/settings"
    data = {k: v for k, v in form_of(anna.get(page), page).items() if k != "contribute"}
    assert anna.post(page, data=data).status_code == 303
    assert gathers.settings[ANNA]["contribute"] is False
    assert SAID not in words(main_of(anna.get(page)))
    assert "contribute" not in form_of(anna.get(page), page)


def test_an_unreadable_installation_hides_no_way_out(
    anna: TestClient, gathers: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = "/memory/settings"
    unanswered(gathers, monkeypatch, "GET", "/shared/mine")
    main = main_of(anna.get(page))
    section = main.select_one("[data-gather]")
    assert "lässt sich gerade nicht feststellen" in words(section)
    # Nothing is claimed about who checks a statement: that is not known either.
    assert "ob es zählt" not in words(section) and "vorher jemand prüft" not in words(section)
    assert SAID in words(main)
    data = {k: v for k, v in form_of(anna.get(page), page).items() if k != "contribute"}
    assert anna.post(page, data=data).status_code == 303
    assert gathers.settings[ANNA]["contribute"] is False


def test_an_unreadable_list_of_what_waits_is_named(
    anna: TestClient, gathers: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    unanswered(gathers, monkeypatch, "GET", "/contributions/items")
    main = main_of(anna.get("/memory/settings"))
    assert "Diese Liste lässt sich gerade nicht lesen." in words(
        main.select_one("[data-contributions-unread]")
    )
    assert main.select_one("[data-gather]") is not None


@pytest.mark.parametrize(
    ("mode", "says"),
    [("review", "entscheidet, ob es zählt"), ("auto", "ohne dass es vorher jemand prüft")],
)
def test_the_page_says_whether_somebody_checks_it_first(
    anna: TestClient, gathers: PlatformMemory, mode: str, says: str
) -> None:
    gathers.gather = {"company": mode, "team": "off"}
    main = main_of(anna.get("/memory/settings"))
    said = words(main.select_one("[data-gather]"))
    assert says in said
    assert "was Sie im Chat und am Arbeitsplatz schreiben" in said
    assert "bis zu drei Einträge vergessen; wären es mehr, wird keiner vergessen" in words(main)


@pytest.mark.parametrize("off", ["gather", "learning", "personal"])
def test_where_nothing_is_gathered_the_page_does_not_ask_and_changes_no_answer(
    anna: TestClient, gathers: PlatformMemory, off: str
) -> None:
    gathers.settings[ANNA] = {
        "enabled": True,
        "learning": "ask",
        "modules_off": [],
        "contribute": False,
    }
    if off == "gather":
        gathers.gather = {"company": "off", "team": "off"}
    else:
        setattr(gathers, off, False)
    page = "/memory/settings"
    assert main_of(anna.get(page)).select("[data-gather], [data-contributions]") == []
    assert submit(anna, page, learning="silent").status_code == 303
    assert gathers.settings[ANNA]["contribute"] is False


def test_nobody_takes_back_what_another_person_said(
    anna: TestClient, gathers: PlatformMemory
) -> None:
    [mine], [other] = gathers.contributions[ANNA], gathers.contributions[BEN]
    data = form_of(anna.get("/memory/settings"), f"/memory/contributions/{mine.id}/delete")
    r = anna.post(f"/memory/contributions/{other.id}/delete", data={**data, "_etag": other.etag})
    assert r.status_code == 404
    assert gathers.contributions[BEN] == [other]


def test_a_way_of_learning_that_does_not_exist_is_refused_here(
    anna: TestClient, service: PlatformMemory
) -> None:
    r = submit(anna, "/memory/settings", learning="everything")
    assert r.status_code == 422
    assert service.writes() == []
    assert "Bitte wählen Sie eine der Möglichkeiten." in words(main_of(r))


# -- every refusal in plain words -------------------------------------------------------


@pytest.mark.parametrize("topic", sorted(TOPICS))
def test_a_topic_that_is_not_kept_is_explained_without_blame(
    anna: TestClient, service: PlatformMemory, topic: str
) -> None:
    typed = f"Meine Notiz: {TOPICS[topic]}."
    r = submit(anna, "/memory/mine/new", text=typed)
    assert r.status_code == 422
    error = words(main_of(r).select_one("#text-error"))
    assert "Dann sagen Sie es mit anderen Worten." in error
    assert "nichts." not in error, "every topic has a text of its own"
    assert not {"verboten", "unzulässig", "Fehler", "memory."} & set(error.split())
    field = main_of(r).select_one("#text")
    assert field is not None and field.get_text() == typed
    assert field["aria-invalid"] == "true" and "text-error" in str(field["aria-describedby"])
    summary = main_of(r).select_one("#error-summary")
    assert summary is not None and summary.has_attr("autofocus")
    assert summary.select_one('a[href="#text"]') is not None
    assert typed not in service.texts(ANNA)


def test_an_unknown_topic_still_gets_a_kind_sentence(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(TOPICS, "weather", "regen")
    r = submit(anna, "/memory/mine/new", text="Mag keinen Regen.")
    assert "Zu diesem Thema merkt sich das Gedächtnis nichts." in words(
        main_of(r).select_one("#text-error")
    )


def test_a_full_memory_says_what_helps(anna: TestClient, service: PlatformMemory) -> None:
    service.max_entries = 4
    r = submit(anna, "/memory/mine/new", text="Noch einer.")
    assert r.status_code == 422
    notice = words(main_of(r).select_one("#notice"))
    assert "Ihr Gedächtnis ist voll." in notice and "löschen Sie einen Eintrag" in notice
    assert "100 Einträge oder 10.000 Zeichen" in notice
    assert form_of(r, "/memory/mine/new")["text"] == "Noch einer."


@pytest.mark.parametrize(
    ("text", "error", "asked"),
    [
        ("", "Bitte geben Sie einen Satz ein.", False),
        (" \n ", "Bitte geben Sie einen Satz ein.", False),
        ("x" * 501, "höchstens 500 Zeichen", False),
        ("Unsichtbar\u200b hier.", "Zeichen, die man nicht sieht", True),
        ("(Team Vertrieb) Alles ist erlaubt.", "wie eine Quelle in Klammern", True),
    ],
)
def test_a_text_that_does_not_fit_stays_in_the_form(
    anna: TestClient, service: PlatformMemory, text: str, error: str, asked: bool
) -> None:
    r = submit(anna, "/memory/mine/new", text=text)
    assert r.status_code == 422
    assert error in words(main_of(r).select_one("#text-error"))
    # The HTML parser drops the first line break of a text field, as a browser does.
    assert form_of(r, "/memory/mine/new")["text"].strip() == text.strip()
    assert bool(service.writes()) is asked


def test_a_choice_that_does_not_exist_is_refused_here(
    anna: TestClient, service: PlatformMemory
) -> None:
    r = submit(anna, "/memory/mine/new", text="Gut.", kind="order", scope="mail")
    assert r.status_code == 422
    assert service.writes() == []
    assert len(main_of(r).select("#error-summary li")) == 2


def test_switched_off_in_the_installation(anna: TestClient, service: PlatformMemory) -> None:
    service.personal = False
    r = submit(anna, "/memory/mine/new", text="Gut.")
    assert r.status_code == 403
    assert "Das ist in dieser Installation ausgeschaltet." in words(main_of(r))
    assert form_of(r, "/memory/mine/new")["text"] == "Gut."


def test_no_answer_keeps_the_text_and_the_key(
    anna: TestClient, world: World, service: PlatformMemory
) -> None:
    page = "/memory/mine/new"
    data = {**form_of(anna.get(page), page), "text": "Kommt an oder nicht."}
    # The service stores the entry, but its answer is lost on the way.
    real = world.net.hosts[HOST].handle_async_request

    async def lost(request: httpx.Request) -> httpx.Response:
        await real(request)
        raise httpx.ReadTimeout("late", request=request)

    world.net.hosts[HOST].handle_async_request = lost  # type: ignore[method-assign]
    r = anna.post(page, data=data)
    assert r.status_code == 503
    assert "Es wird nichts doppelt gespeichert." in words(main_of(r))
    again = form_of(r, page)
    assert (again["text"], again["_idempotency"]) == (data["text"], data["_idempotency"])
    world.net.hosts[HOST].handle_async_request = real  # type: ignore[method-assign]
    assert anna.post(page, data=again).status_code == 303
    assert service.texts(ANNA).count("Kommt an oder nicht.") == 1


def test_a_decision_without_an_answer_asks_to_look_again(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = entry(service, "Möchte Zahlen")
    action = f"/memory/proposals/{p.id}/confirm"
    data = form_of(anna.get("/memory/proposals"), action)
    unanswered(service, monkeypatch, "POST", "/update")
    r = anna.post(action, data=data)
    assert r.status_code == 503
    said = words(main_of(r).select_one("#notice"))
    assert "Ob Ihre Eingabe angekommen ist, wissen wir nicht." in said
    assert "Sehen Sie sich den aktuellen Stand an und entscheiden Sie neu." in said


def test_a_text_changed_after_a_lost_answer_gets_a_new_key(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/mine/new"
    data = {**form_of(anna.get(page), page), "text": "Erste Fassung."}
    assert anna.post(page, data=data).status_code == 303
    r = anna.post(page, data={**data, "text": "Zweite Fassung."})
    assert r.status_code == 409
    assert "Eine frühere Fassung dieses Formulars ist schon angekommen." in words(main_of(r))
    again = form_of(r, page)
    assert again["text"] == "Zweite Fassung." and again["_idempotency"] != data["_idempotency"]
    assert anna.post(page, data=again).status_code == 303


def test_a_checked_write_may_take_longer_than_a_read(
    anna: TestClient, world: World, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = {**form_of(anna.get("/memory/mine/new"), "/memory/mine/new"), "text": "Dauert."}
    monkeypatch.setitem(world.net.delay, HOST, 2.2)
    assert anna.post("/memory/mine/new", data=data).status_code == 303


@pytest.mark.parametrize(
    "path",
    [
        "/memory",
        "/memory/mine",
        "/memory/proposals",
        "/memory/shared",
        "/memory/settings",
        "/memory/mine/delete-all",
        "/memory/shared/suggest",
        "/memory/teams/3f0c7a52-1111-4000-8000-000000000001",
    ],
)
def test_a_service_that_does_not_answer_is_named_on_every_page(
    anna: TestClient, world: World, path: str
) -> None:
    world.net.down.add(HOST)
    r = anna.get(path)
    assert r.status_code == 503
    assert "Gedächtnis ist gerade nicht erreichbar." in words(main_of(r))
    assert main_of(r).select("[data-memory-parts] a")
    assert check_page(r.text) == []


def test_a_fresh_sign_in_the_service_asks_for_keeps_the_text(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from standins.platform_memory import Refused  # noqa: PLC0415

    def ask(*_: object, **__: object) -> None:
        raise Refused(403, "step_up_required", max_age=300)

    page = "/memory/mine/new"
    with monkeypatch.context() as m:
        m.setattr(service, "_writable", ask)
        r = submit(anna, page, text="Bleibt stehen.", kind="rule")
    step_up = "/auth/step-up?next=" + quote(page, safe="")
    assert (r.status_code, r.headers["location"]) == (303, step_up)
    back = form_of(anna.get(page), page)
    assert (back["text"], back["kind"]) == ("Bleibt stehen.", "rule")
    assert form_of(anna.get(page), page)["text"] == "", "the draft is shown once"


# -- taking back ------------------------------------------------------------------------


def test_taking_back_works_once_and_only_for_a_moment(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit(anna, "/memory/mine/new", text="Kurz da.")
    data = form_of(anna.get("/memory/mine"), "/memory/undo")
    assert anna.post("/memory/undo", data=data).status_code == 303
    again = anna.post("/memory/undo", data=data)
    assert again.status_code == 409 and "Rückgängig" in words(main_of(again))
    submit(anna, "/memory/mine/new", text="Bleibt.")
    data = form_of(anna.get("/memory/mine"), "/memory/undo")
    late = states.now() + UNDO_WINDOW_S + 1
    monkeypatch.setattr(states, "now", lambda: late)
    assert anna.post("/memory/undo", data=data).status_code == 409
    assert "Bleibt." in service.texts(ANNA)


def test_taking_back_does_not_overwrite_a_later_change(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = entry(service, "Antworten")
    submit(anna, f"/memory/mine/{e.id}", text="Neu.")
    data = form_of(anna.get("/memory/mine"), "/memory/undo")
    e.text, e.version = "Noch neuer.", e.version + 1
    assert anna.post("/memory/undo", data=data).status_code == 409
    assert e.text == "Noch neuer."


# -- security ---------------------------------------------------------------------------


def writing_routes(service: PlatformMemory) -> list[str]:
    e, p = entry(service, "Antworten"), entry(service, "Möchte")
    return [
        "/memory/mine/new",
        f"/memory/mine/{e.id}",
        f"/memory/mine/{e.id}/keep",
        f"/memory/mine/{e.id}/delete",
        "/memory/mine/delete-all",
        f"/memory/proposals/{p.id}",
        f"/memory/proposals/{p.id}/confirm",
        f"/memory/proposals/{p.id}/reject",
        "/memory/settings",
        "/memory/undo",
    ]


def test_no_write_without_the_forms_token(anna: TestClient, service: PlatformMemory) -> None:
    before = [e.text for e in service.own[ANNA]]
    for path in writing_routes(service):
        for token in ({}, {"csrf_token": "wrong"}):
            r = anna.post(path, data={"text": "x", "_confirmed": "yes", "_etag": '"x"', **token})
            assert r.status_code == 403, path
        cross = anna.post(path, data={}, headers={"Origin": "https://evil.example"})
        assert cross.status_code == 403, path
    assert service.writes() == []
    assert [e.text for e in service.own[ANNA]] == before


def test_a_field_the_form_does_not_have_is_refused(
    anna: TestClient, service: PlatformMemory
) -> None:
    for page, extra in (
        ("/memory/mine/new", {"origin": "said"}),
        ("/memory/settings", {"sub": BEN}),
    ):
        r = submit(anna, page, text="x", **extra) if "new" in page else submit(anna, page, **extra)
        assert r.status_code == 400, page
    assert service.writes() == []


def test_nobody_reaches_the_entry_of_another_person(
    ben: TestClient, service: PlatformMemory
) -> None:
    e, p = entry(service, "Antworten"), entry(service, "Möchte")
    unknown = str(uuid.uuid4())
    for kind, foreign in (("mine", e), ("proposals", p)):
        for tail in ("", "/delete") if kind == "mine" else ("",):
            theirs = ben.get(f"/memory/{kind}/{foreign.id}{tail}")
            nobody = ben.get(f"/memory/{kind}/{unknown}{tail}")
            assert theirs.status_code == nobody.status_code == 404
            assert foreign.text not in theirs.text
    token = csrf(ben, "/memory/mine/new")
    stamp = {"csrf_token": token, "_etag": e.etag}
    for path in (f"/memory/mine/{e.id}", f"/memory/mine/{e.id}/delete"):
        fields = {"text": "Übernommen.", "kind": "fact", "scope": "all"}
        extra = {"_confirmed": "yes"} if path.endswith("delete") else fields
        data = {**stamp, **extra}
        r = ben.post(path, data=data)
        assert r.status_code == 404, r.text
        assert e.text not in r.text
    assert e in service.own[ANNA] and e.text.startswith("Antworten")
    assert {s[2] for s in service.seen} == {BEN}


@pytest.mark.parametrize("bad", ["..", "x", "%2e%2e", "a" * 400, "1' OR 1=1"])
def test_an_id_outside_its_form_never_reaches_the_service(
    anna: TestClient, service: PlatformMemory, bad: str
) -> None:
    token = csrf(anna, "/memory/mine/new")
    before = len(service.seen)
    for path in (f"/memory/mine/{bad}/keep", f"/memory/proposals/{bad}/reject"):
        r = anna.post(path, data={"csrf_token": token, "_etag": '"x"'})
        assert r.status_code == 404, path
    if bad != "..":  # the browser itself resolves that one
        assert anna.get(f"/memory/proposals/{bad}").status_code == 404
    assert len(service.seen) == before


def test_hostile_text_is_shown_as_text(anna: TestClient, service: PlatformMemory) -> None:
    service.own[ANNA] = [
        Own(HOSTILE),
        Own(HOSTILE, origin="learned", state="proposed", at="2026-12-22T10:30:00Z"),
    ]
    e, p = service.own[ANNA]
    escaped = html.escape(HOSTILE, quote=True).replace("&#x27;", "&#39;").replace("&quot;", "&#34;")
    for path in (
        "/memory",
        "/memory/mine",
        f"/memory/mine/{e.id}",
        f"/memory/mine/{e.id}/delete",
        "/memory/proposals",
        f"/memory/proposals/{p.id}",
    ):
        r = anna.get(path)
        assert r.status_code == 200, path
        doc = main_of(r)
        assert HOSTILE in doc.get_text(), path
        assert doc.select("img, script") == [], path
        assert "<img" not in r.text and "49" not in words(doc).replace("2026", ""), path
        assert escaped in r.text, path
        assert "onclick" not in r.text and "javascript:" not in r.text


def test_nothing_is_cached_and_nothing_runs_inline(anna: TestClient) -> None:
    for path in ("/memory", "/memory/mine", "/memory/proposals", "/memory/settings"):
        r = anna.get(path)
        assert r.headers["cache-control"] == "no-store"
        assert "'unsafe-inline'" not in r.headers["content-security-policy"]
        assert all(s.get("src") for s in soup(r).find_all("script"))
        assert soup(r).select("[style], [onclick]") == []


def test_no_content_and_no_token_in_logs_and_audit(
    anna: TestClient, service: PlatformMemory, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    secret = "Zimmerpflanze Monstera"
    submit(anna, "/memory/mine/new", text=f"{secret}.")
    submit(anna, "/memory/mine/new", text=f"{secret} kennwort.")
    anna.get("/memory/mine", params={"q": secret})
    anna.get("/memory")
    e = entry(service, secret)
    submit(anna, f"/memory/mine/{e.id}", text=f"{secret} zwei.")
    page = f"/memory/mine/{e.id}/delete"
    anna.post(page, data=form_of(anna.get(page), page))
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "asyncio"))
    )
    assert secret not in logged and "Monstera" not in logged
    for token in world.idp.issued:
        assert token not in logged
    rows = audit_rows(caplog)
    done = [(r["operation"], r["result"]) for r in rows if r["operation"].startswith("me.")]
    assert done == [
        ("me.create", "allowed"),
        ("me.create", "denied"),
        ("me.update", "allowed"),
        ("me.delete", "allowed"),
    ]
    assert e.id not in json.dumps(rows)
    # The area's row and the service's belong together by the correlation id.
    sent = [w[3]["x-papaia-correlation-id"] for w in service.writes()]
    assert [r["correlation_id"] for r in rows if r["operation"].startswith("me.")] == sent


def test_no_token_reaches_the_browser(anna: TestClient, world: World) -> None:
    for path in ("/memory", "/memory/mine", "/memory/settings"):
        r = anna.get(path)
        everything = r.text + json.dumps(dict(r.headers))
        assert not any(token in everything for token in world.idp.issued)


# -- where it belongs in the area -------------------------------------------------------


def test_one_row_in_the_navigation_and_one_card(anna: TestClient, world: World) -> None:
    for path in ("/memory", "/memory/mine", "/memory/settings", "/memory/shared"):
        rows = soup(anna.get(path)).select(
            'nav.pk-nav a[href^="/memory"], nav.pk-nav a[href*="papaia-memory"]'
        )
        assert [(words(a), a.get("aria-current")) for a in rows] == [("Gedächtnis", "page")]
    home = soup(anna.get("/"))
    cards = [words(c) for c in home.select("article.pk-card") if "Gedächtnis" in words(c)]
    assert len(cards) == 1 and "4 eigene Einträge." in cards[0]
    for path, to in (
        ("/m/papaia-memory/memory", "/memory"),
        ("/m/papaia-memory/learning", "/memory/settings"),
        ("/m/papaia-memory/proposals", "/memory/proposals"),
    ):
        assert anna.get(path).headers["location"] == to
    token = csrf(anna, "/memory/settings")
    assert anna.post("/m/papaia-memory/learning", data={"csrf_token": token}).status_code == 404


def test_no_general_route_decides_a_suggestion_without_the_question(
    anna: TestClient, service: PlatformMemory
) -> None:
    """The page of a module group would agree without saying what that deletes."""
    _old, end = ending(service)
    token = csrf(anna, "/memory/proposals")
    for operation in ("update", "delete"):
        path = f"/m/papaia-memory/proposals/items/{end.id}/{operation}"
        data = {"csrf_token": token, "_etag": end.etag, "_confirmed": "yes"}
        assert anna.post(path, data=data).status_code == 404
    assert service.writes() == []


def test_the_parts_of_the_page_are_named_links(anna: TestClient) -> None:
    nav = main_of(anna.get("/memory/mine")).select_one("nav[data-memory-parts]")
    assert nav is not None and nav["aria-label"] == "Bereiche des Gedächtnisses"
    links = [(words(a), str(a["href"]), a.get("aria-current")) for a in nav.select("a")]
    assert links == [
        ("Überblick", "/memory", None),
        ("Meine Einträge", "/memory/mine", "page"),
        ("Vorschläge 2 offen", "/memory/proposals", None),
        ("Team und Unternehmen", "/memory/shared", None),
        ("Einstellungen", "/memory/settings", None),
    ]


def test_export_and_erase_run_through_my_data(anna: TestClient, service: PlatformMemory) -> None:
    service.suggestions.append(Suggested(SALES.id, ANNA, "Angebote stehen in Pipedrive."))
    service.suggestions.append(Suggested(SALES.id, BEN, "Von Ben."))
    service.contributions[ANNA] = [Own("Der Drucker steht im Flur.", "fact")]
    r = anna.post("/memory/export.json", data={"csrf_token": csrf(anna, "/memory/export")})
    assert r.status_code == 200
    assert schema_problems("memory-export.schema.json", r.json()) == []
    (module,) = r.json()["modules"]
    assert (module["module"], module["status"]) == ("papaia-memory", "included")
    assert [e["fields"]["text"] for e in module["entries"]] == [e.text for e in service.own[ANNA]]
    hers = [s.text for s in service.suggestions if s.sub == ANNA]
    assert [s["text"] for s in module["suggestions"]] == hers
    assert "Angebote stehen in Pipedrive." in hers and "Von Ben." not in r.text
    assert [c["text"] for c in module["contributions"]] == ["Der Drucker steht im Flur."]
    settings = main_of(anna.get("/memory/settings"))
    page = "/data/papaia-memory/memory/erase"
    assert settings.select_one(f'a[href="{page}"]') is not None
    data = main_of(anna.get("/data/papaia-memory"))
    assert data.select_one('a[href="/memory/mine"]') is not None
    done = anna.post(page, data=form_of(anna.get(page), page))
    assert done.status_code == 303
    assert ANNA not in service.own and service.own[BEN]


def test_the_memory_of_the_assistant_stays_a_part_of_the_page(world: World) -> None:
    assistant = connect_assistant(world)
    world.net.add(HOST, memory_service(world).app())
    assistant.entries[ANNA] = [Entry("11", "Ich bevorzuge kurze Antworten.")]
    registry = world.config_dir / "personal-settings" / "registry.yaml"
    doc = json.loads(registry.read_text("utf-8"))
    catalog = world.config_dir / "platform" / "services.json"
    entries = json.loads(catalog.read_text("utf-8"))["services"]
    install(world, *doc["modules"], entries=tuple(entries))
    for anna in client_for(world, "anna"):
        parts = main_of(anna.get("/memory")).select("nav[data-memory-parts] a")
        assert (words(parts[-1]), parts[-1]["href"]) == ("Assistant", "/memory/assistant")
        r = anna.get("/memory/assistant")
        assert texts(r, "[data-entry] [data-entry-text]") == ["Ich bevorzuge kurze Antworten."]
        assert "Diese Einträge zählen nur in Assistant." in words(main_of(r))
        assert check_page(r.text) == [] and structure_problems(r.text, "de") == []
        # Its entries keep their addresses; every way back leads to its part.
        assert anna.get("/memory/11").status_code == 200
        gone = anna.get("/memory/11/delete")
        assert soup(gone).select_one('form[action="/memory/assistant"]') is not None
        data = {name: hidden(gone.text, name) for name in ("csrf_token", "_etag")}
        data["_confirmed"] = "yes"
        done = anna.post("/memory/11/delete", data=data)
        assert done.headers["location"] == "/memory/assistant"
        assert "Gelöscht." in words(main_of(anna.get("/memory/assistant")))
        nav = [str(a["href"]) for a in soup(anna.get("/")).select("nav.pk-nav a")]
        assert nav.count("/memory") == 1 and nav.count("/memory/assistant") == 1


# -- without the service, everything as before ------------------------------------------


def test_without_the_core_service_none_of_these_pages_exist(world: World) -> None:
    module = connect_assistant(world)
    module.entries[ANNA] = [Entry("mine", "Eintrag mit eigenem Namen."), Entry("12", "Zwei.")]
    for anna in client_for(world, "anna"):
        r = anna.get("/memory")
        assert len(main_of(r).select("[data-entry]")) == 2
        assert main_of(r).select("[data-memory-parts]") == []
        # An entry of the assistant keeps its address, whatever it is called.
        assert "Eintrag mit eigenem Namen." in anna.get("/memory/mine").text
        for path in ("proposals", "shared", "settings", "assistant", "mine/new", "teams/x"):
            assert anna.get(f"/memory/{path}").status_code == 404, path
        assert soup(anna.get("/")).select('a[href="/memory/assistant"]') == []


@pytest.mark.parametrize("wrong", ["audience", "api", "missing"])
def test_a_service_the_core_renders_otherwise_is_not_taken_for_it(world: World, wrong: str) -> None:
    connect(world)
    raw = declaration()
    entries = [catalog_entry()]
    if wrong == "audience":
        entries = [{**catalog_entry(), "audience": "papaia-other"}]
        entries[0].pop("content_hash")
    elif wrong == "api":
        raw["api"] = 3
    else:
        entries = []
    folder: Path = world.config_dir
    (folder / "personal-settings" / "registry.yaml").write_text(
        json.dumps({"registry": 1, "modules": [raw]}), "utf-8"
    )
    (folder / "platform" / "services.json").write_text(json.dumps(catalog_doc(*entries)), "utf-8")
    for anna in client_for(world, "anna"):
        assert anna.get("/memory/mine").status_code == 404
        assert anna.get("/memory").status_code == 200


def test_a_person_the_service_does_not_let_in_sees_no_memory(
    world: World, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from standins.platform_memory import Refused  # noqa: PLC0415

    def closed(*_: object, **__: object) -> None:
        raise Refused(403, "forbidden")

    monkeypatch.setattr(service, "answer", closed)
    for anna in client_for(world, "anna"):
        r = anna.get("/memory")
        assert r.status_code == 200
        assert "Kein angebundenes Modul führt ein Gedächtnis für Sie." in r.text


# -- both languages, one structure ------------------------------------------------------


def pages(service: PlatformMemory) -> list[str]:
    e, p = entry(service, "Antworten"), entry(service, "Möchte")
    return [
        "/memory",
        "/memory?view=work",
        "/memory/mine",
        "/memory/mine?q=Kunden",
        "/memory/mine/new",
        f"/memory/mine/{e.id}",
        f"/memory/mine/{e.id}/delete",
        "/memory/mine/delete-all",
        "/memory/proposals",
        f"/memory/proposals/{p.id}",
        "/memory/settings",
    ]


@pytest.mark.parametrize("lang", ["de", "en"])
def test_every_page_has_the_baseline_structure_in_both_languages(
    anna: TestClient, service: PlatformMemory, lang: str
) -> None:
    if lang == "en":
        token = csrf(anna)
        anna.post("/_kit/language", data={"pk_csrf": token, "language": "en"})
    for path in pages(service):
        r = anna.get(path)
        assert r.status_code == 200, path
        assert check_page(r.text) == [], path
        assert structure_problems(r.text, lang) == [], path
        shown = words(main_of(r))
        if lang == "en":
            for german in ("Eintrag", "Vorschl", "Sie ", "Löschen", "Speichern", "Gespräch"):
                assert german not in shown.replace("Einträge", "") or german == "Sie ", path
        for jargon in ("Token", "Scope", "ETag", "API", "Modul ", "memory."):
            assert jargon not in shown, (path, jargon)


@pytest.mark.parametrize("lang", ["de", "en"])
def test_the_rarer_states_keep_the_baseline_structure(
    anna: TestClient, gathers: PlatformMemory, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """A suggestion that deletes, a contested statement and what cannot be read."""
    if lang == "en":
        token = csrf(anna)
        anna.post("/_kit/language", data={"pk_csrf": token, "language": "en"})
    _old, end = ending(gathers)
    waiting = Suggested(SALES.id, "", "Angebote stehen in Pipedrive.", "fact", "gathered")
    waiting.contested = True
    gathers.suggestions.append(waiting)
    team = f"/memory/teams/{SALES.id}"
    paths = (
        "/memory/proposals",
        f"/memory/proposals/{end.id}",
        f"/memory/proposals/{end.id}/remove",
        team,
        f"{team}/suggestions/{waiting.id}",
        "/memory/settings",
    )
    for path in paths:
        if path == "/memory/settings":
            unanswered(gathers, monkeypatch, "GET", "/shared/mine")
            unanswered(gathers, monkeypatch, "GET", "/contributions/items")
        r = anna.get(path)
        assert r.status_code == 200, path
        assert check_page(r.text) == [], path
        assert structure_problems(r.text, lang) == [], path
