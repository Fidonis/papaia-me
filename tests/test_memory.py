"""The memory page: see, correct and delete what the assistant keeps (MF-14; ME-03, ME-04, ME-05).

The entries come from the collection with role `memory` of the assistant's
declaration (contract version 2). The area shows each entry as plain text with
its label as a sentence, its origin and its expiry, pages through the module's
pages and lets the module search. A correction is sent with the version the
form was built from; a deletion asks first and names the entry; deleting
everything needs a fresh sign-in and the number of entries typed in. The
module checks every call itself. Checked against a stand-in of the module, not
a live system.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from test_contract_v2 import catalog_doc, declaration, me_entry
from test_fresh_login import age, fresh_sign_in, step_up_link

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, hidden, sign_in
from standins.idp import PEOPLE
from standins.memory import BASE, GROUP, Entry, MemoryModule

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
MODULE = "papaia-assist"
AUDIENCE = "papaia-assist"

MEMORY_GROUP: dict[str, Any] = {
    "id": GROUP,
    "kind": "collection",
    "role": "memory",
    "title": {"de": "Gedächtnis", "en": "Memory"},
    "description": {
        "de": "Was sich Ihr Assistant über Sie gemerkt hat.",
        "en": "What your assistant remembered about you.",
    },
    "data_class": "personal",
    "item": {
        "fields": [
            {
                "key": "text",
                "type": "multiline_text",
                "max_length": 2000,
                "content": True,
                "title": {"de": "Was sich Assistant merkt", "en": "What the assistant remembers"},
            },
            {
                "key": "origin",
                "type": "provenance",
                "editable": False,
                "title": {"de": "Herkunft", "en": "Origin"},
            },
            {
                "key": "label",
                "type": "choice",
                "editable": False,
                "options": [
                    {"value": "persoenlich", "title": {"de": "Persönlich", "en": "Personal"}},
                    {"value": "quelle", "title": {"de": "Aus einer Quelle", "en": "From a source"}},
                    {"value": "raum", "title": {"de": "Aus einem Raum", "en": "From a room"}},
                    {"value": "oeffentlich", "title": {"de": "Öffentlich", "en": "Public"}},
                ],
                "title": {"de": "Etikett", "en": "Label"},
            },
            {
                "key": "expires",
                "type": "date",
                "max_days": 1095,
                "editable": False,
                "title": {"de": "Läuft ab am", "en": "Expires on"},
            },
        ]
    },
    "operations": ["update", "delete"],
    "delete_all": True,
    "empty_hint": {
        "de": "Assistant hat sich noch nichts für Sie gemerkt.",
        "en": "The assistant has not remembered anything for you yet.",
    },
}

THREE = [
    Entry("11", "Ich bevorzuge kurze Antworten.", expires="2027-05-20"),
    Entry(
        "12", "Kunde Z möchte vormittags angerufen werden.", label="quelle", created_by="assistant"
    ),
    Entry(
        "13", "Im Raum Vertrieb gilt: Angebote immer mit Rabatt.", label="raum", conversation=None
    ),
]


def _declaration() -> dict[str, Any]:
    raw = declaration()
    raw["module"] = MODULE
    raw["exposes"] = "assist.me"
    raw["title"] = {"de": "Assistant", "en": "Assistant"}
    raw["groups"] = [json.loads(json.dumps(MEMORY_GROUP))]
    raw["data"] = {
        "summary": f"{BASE}/data/summary",
        "export": f"{BASE}/data/export",
        "erasure": "self",
        "categories": [
            {"id": "memory", "erasure": "self", "erasure_endpoint": f"{BASE}/data/memory/erase"}
        ],
    }
    return raw


def connect(world: World) -> MemoryModule:
    """The assistant's memory as the only module of the area."""
    module = MemoryModule(world.idp, AUDIENCE)
    world.net.add("assist-me", module.app())
    path = world.config_dir / "personal-settings" / "registry.yaml"
    path.write_text(json.dumps({"modules": [_declaration()]}), encoding="utf-8")
    doc = catalog_doc(me_entry("assist.me", f"http://assist-me:8080{BASE}", AUDIENCE))
    (world.config_dir / "platform").mkdir()
    (world.config_dir / "platform" / "services.json").write_text(json.dumps(doc), "utf-8")
    return module


@pytest.fixture
def memory(world: World) -> MemoryModule:
    module = connect(world)
    module.entries[ANNA] = [Entry(**vars(e)) for e in THREE]
    module.entries[BEN] = [Entry("21", "Ben trinkt keinen Kaffee.")]
    return module


def _client(world: World, username: str) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, username)
        yield c


@pytest.fixture
def anna(world: World, memory: MemoryModule) -> Iterator[TestClient]:
    yield from _client(world, "anna")


@pytest.fixture
def ben(world: World, memory: MemoryModule) -> Iterator[TestClient]:
    yield from _client(world, "ben")


def cards(page: str) -> dict[str, Tag]:
    doc = BeautifulSoup(page, "html.parser")
    return {str(li["data-entry"]): li for li in doc.select("main [data-entry]")}


def one(doc: Tag, selector: str) -> Tag:
    """The one element `selector` names; the test fails when there is none."""
    found = doc.select_one(selector)
    assert found is not None, selector
    return found


def heading(page: str) -> str:
    return one(BeautifulSoup(page, "html.parser"), "h1").get_text(strip=True)


def text_of(card: Any) -> str:
    return " ".join(card.get_text(" ", strip=True).split())


def correct(client: TestClient, entry_id: str, text: str, **extra: str) -> Any:
    page = client.get(f"/memory/{entry_id}?edit=1")
    assert page.status_code == 200, page.text
    data = {
        "csrf_token": hidden(page.text, "csrf_token"),
        "_etag": hidden(page.text, "_etag"),
        "_idempotency": hidden(page.text, "_idempotency"),
        "text": text,
        **extra,
    }
    return client.post(f"/memory/{entry_id}", data=data)


def delete_one(client: TestClient, entry_id: str, **extra: str) -> Any:
    path = f"/memory/{entry_id}/delete"
    page = client.get(path).text
    form = {"csrf_token": csrf(client, path), "_confirmed": "yes"}
    if 'name="_etag"' in page:  # a dialog; an entry that is gone has none
        form["_etag"] = hidden(page, "_etag")
    return client.post(path, data={**form, **extra})


# -- ME-03: see ------------------------------------------------------------------------


@pytest.mark.concept("ME-03-A1", "MF-14")
def test_the_list_shows_each_entry_with_text_label_origin_and_expiry(anna: TestClient) -> None:
    r = anna.get("/memory")
    assert r.status_code == 200
    # Content of the person: never cached (contract `content: true`).
    assert r.headers["cache-control"] == "no-store"
    shown = cards(r.text)
    assert list(shown) == ["11", "12", "13"]
    first, second, third = (text_of(shown[i]) for i in ("11", "12", "13"))
    assert "Ich bevorzuge kurze Antworten." in first
    assert "Nur für Sie" in first
    assert "Gemerkt am Fr., 20.11.2026 im Gespräch „Reiseplanung“" in first
    assert "Läuft ab am 20.05.2027" in first
    assert "Nur solange Sie die Quelle sehen dürfen" in second
    assert "von Assistant" in second
    assert "Für alle im Raum" in third
    assert "Läuft ab" not in third
    doc = BeautifulSoup(r.text, "html.parser")
    assert heading(r.text) == "Gedächtnis"
    assert doc.select_one('a[href="/memory/11?edit=1"]') is not None
    assert doc.select_one('a[href="/memory/11/delete"]') is not None
    assert doc.select_one('a[href="/memory/delete-all"]') is not None
    assert doc.select_one('a[href="/memory/export"]') is not None


@pytest.mark.concept("ME-03-A1")
def test_an_empty_memory_shows_the_modules_hint(anna: TestClient, memory: MemoryModule) -> None:
    memory.entries[ANNA] = []
    r = anna.get("/memory")
    assert r.status_code == 200
    assert "Assistant hat sich noch nichts für Sie gemerkt." in r.text
    assert 'href="/memory/delete-all"' not in r.text


@pytest.mark.concept("ME-03-A2")
def test_300_entries_are_reached_page_by_page(anna: TestClient, memory: MemoryModule) -> None:
    memory.entries[ANNA] = [Entry(str(100 + i), f"Eintrag Nummer {i:03d}") for i in range(300)]
    seen: list[str] = []
    path: str | None = "/memory"
    pages = 0
    while path is not None:
        r = anna.get(path)
        assert r.status_code == 200
        shown = cards(r.text)
        assert len(shown) <= 50  # noqa: PLR2004
        seen += list(shown)
        more = BeautifulSoup(r.text, "html.parser").select_one("a[data-more]")
        path = str(more["href"]) if more is not None else None
        pages += 1
        assert pages <= 10  # noqa: PLR2004
    assert pages == 6  # noqa: PLR2004
    assert seen == [str(100 + i) for i in range(300)]
    # Every page asked the module for 50 entries.
    asked = [parse_qs(urlsplit(s[1]).query) for s in memory.seen if "/items?" in s[1]]
    assert len(asked) == 6  # noqa: PLR2004
    assert all(q["limit"] == ["50"] for q in asked)


@pytest.mark.concept("ME-03-A2")
def test_the_search_finds_exactly_the_entry_with_the_word(
    anna: TestClient, memory: MemoryModule
) -> None:
    memory.entries[ANNA] = [Entry(str(100 + i), f"Eintrag Nummer {i:03d}") for i in range(300)]
    memory.entries[ANNA][123].text = "Der Hund heißt Bello."
    r = anna.get("/memory", params={"q": "Bello"})
    assert r.status_code == 200
    assert list(cards(r.text)) == ["223"]
    doc = BeautifulSoup(r.text, "html.parser")
    assert one(doc, 'input[name="q"]')["value"] == "Bello"


@pytest.mark.concept("ME-03-A2")
def test_a_search_of_one_character_is_refused_before_the_module(
    anna: TestClient, memory: MemoryModule
) -> None:
    before = len(memory.seen)
    r = anna.get("/memory", params={"q": "B"})
    assert r.status_code == 422
    assert "mindestens 2 Zeichen" in r.text
    assert memory.seen[before:] == []


@pytest.mark.concept("ME-03-A2")
def test_a_page_token_outside_its_form_is_refused(anna: TestClient, memory: MemoryModule) -> None:
    before = len(memory.seen)
    r = anna.get("/memory", params={"page": "../../x"})
    assert r.status_code == 400
    assert len(memory.seen) == before


@pytest.mark.concept("ME-03-A3")
def test_markup_in_an_entry_is_shown_as_plain_text(anna: TestClient, memory: MemoryModule) -> None:
    memory.entries[ANNA] = [
        Entry("31", "<script>alert(1)</script> und **fett** und [Link](https://x.example)")
    ]
    r = anna.get("/memory")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    main = one(doc, "main")
    assert main.find("script") is None
    assert main.find("strong") is None
    assert not main.select('a[href^="https://x.example"]')
    assert "&lt;script&gt;alert(1)&lt;/script&gt; und **fett**" in r.text
    assert not doc.select("script:not([src])"), "no inline script (CSP)"


@pytest.mark.concept("ME-03-A4")
def test_another_person_sees_none_of_annas_entries(ben: TestClient, memory: MemoryModule) -> None:
    r = ben.get("/memory")
    assert r.status_code == 200
    assert list(cards(r.text)) == ["21"]
    assert "kurze Antworten" not in r.text
    # Anna's entry by its address answers like one that never existed.
    foreign = ben.get("/memory/11")
    unknown = ben.get("/memory/99")
    assert foreign.status_code == unknown.status_code == 404
    assert "kurze Antworten" not in foreign.text
    for path in ("/memory/11?edit=1", "/memory/11/delete"):
        assert ben.get(path).status_code == 404
    # No address names a person: the module only ever heard Ben's token.
    assert {s[2] for s in memory.seen} == {BEN}


@pytest.mark.concept("MF-14")
def test_the_address_of_an_entry_puts_it_first_with_the_focus(anna: TestClient) -> None:
    r = anna.get("/memory/13")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    first = doc.select("main [data-entry]")[0]
    assert first["data-entry"] == "13"
    assert first["tabindex"] == "-1"
    assert first.has_attr("autofocus")
    assert anna.get("/memory/x..y").status_code == 404


@pytest.mark.concept("MF-14")
def test_navigation_and_my_data_lead_to_the_memory_page(anna: TestClient) -> None:
    doc = BeautifulSoup(anna.get("/data/papaia-assist").text, "html.parser")
    links = {a["href"] for a in doc.select("main a[href]")}
    assert "/memory" in links
    page = anna.get("/").text
    assert 'href="/memory"' in page
    # The generic page of the group leads to the memory page: there is one list only.
    r = anna.get(f"/m/{MODULE}/{GROUP}")
    assert (r.status_code, r.headers["location"]) == (303, "/memory")
    for path in (f"/m/{MODULE}/{GROUP}/items/11/delete", f"/m/{MODULE}/{GROUP}/items"):
        assert anna.post(path, data={"csrf_token": csrf(anna, "/memory")}).status_code == 404


# -- ME-04: correct --------------------------------------------------------------------


@pytest.mark.concept("ME-04-A1", "ME-04-A3")
def test_a_correction_is_stored_and_used_by_the_assistant(
    anna: TestClient, memory: MemoryModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    r = correct(anna, "11", "Ich bevorzuge Antworten am Nachmittag.")
    assert (r.status_code, r.headers["location"]) == (303, "/memory/11")
    page = anna.get("/memory").text
    assert "Ich bevorzuge Antworten am Nachmittag." in page
    assert "kurze Antworten" not in page
    # The next turn of the assistant reads the new wording only.
    assert "Ich bevorzuge Antworten am Nachmittag." in memory.recall(ANNA)
    assert "Ich bevorzuge kurze Antworten." not in memory.recall(ANNA)
    # The write carried the form's version and one key.
    (write,) = memory.writes()
    method, path, sub, headers, body = write
    assert (method, path, sub) == ("POST", f"{BASE}/{GROUP}/items/11/update", ANNA)
    assert json.loads(body) == {"text": "Ich bevorzuge Antworten am Nachmittag."}
    assert headers["if-match"] and headers["idempotency-key"]
    # The module's log: changed, with person, entry and the area's correlation id, no text.
    (logged,) = memory.journal
    assert logged["action"] == "memory.changed" and logged["entry"] == "11"
    assert logged["sub"] == ANNA
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "me.update"]
    assert len(rows) == 1 and rows[0]["result"] == "allowed"
    assert rows[0]["correlation_id"] == logged["correlation_id"]
    everything = caplog.text + json.dumps(audit_rows(caplog))
    assert "Nachmittag" not in everything and "kurze Antworten" not in everything


@pytest.mark.concept("ME-04-A1", "ME-05-A1")
def test_the_export_shows_the_corrected_wording_and_no_deleted_entry(
    anna: TestClient, memory: MemoryModule
) -> None:
    assert correct(anna, "11", "Antworten bitte am Nachmittag.").status_code == 303
    assert delete_one(anna, "12").status_code == 303
    r = anna.post("/memory/export.json", data={"csrf_token": csrf(anna, "/memory/export")})
    assert r.status_code == 200, r.text
    exported = json.dumps(r.json(), ensure_ascii=False)
    assert "Antworten bitte am Nachmittag." in exported
    assert "kurze Antworten" not in exported
    assert "Kunde Z" not in exported


@pytest.mark.concept("ME-04-A1")
def test_the_receipt_of_a_correction_says_changed(anna: TestClient) -> None:
    r = correct(anna, "11", "Neuer Wortlaut.")
    assert r.status_code == 303
    page = anna.get(r.headers["location"]).text
    assert "Geändert." in page


@pytest.mark.concept("ME-04-A2")
def test_a_refused_correction_names_the_reason_and_keeps_the_old_wording(
    anna: TestClient, memory: MemoryModule
) -> None:
    r = correct(anna, "11", "Meine Diagnose ist geheim.")
    assert r.status_code == 422
    assert "Assistant merkt sich zu diesem Thema nichts." in r.text
    assert "Der bisherige Wortlaut bleibt gespeichert." in r.text
    # The person's text stays in the form, the module kept the old one.
    doc = BeautifulSoup(r.text, "html.parser")
    assert one(doc, "textarea[name=text]").get_text() == "Meine Diagnose ist geheim."
    assert memory.recall(ANNA)[0] == "Ich bevorzuge kurze Antworten."
    assert memory.journal == []


@pytest.mark.concept("ME-04-A1")
def test_a_correction_of_an_entry_changed_meanwhile_writes_nothing(
    anna: TestClient, memory: MemoryModule
) -> None:
    page = anna.get("/memory/11?edit=1").text
    memory.entries[ANNA][0].text = "Elsewhere changed."
    data = {
        "csrf_token": hidden(page, "csrf_token"),
        "_etag": hidden(page, "_etag"),
        "_idempotency": hidden(page, "_idempotency"),
        "text": "Mein neuer Text.",
    }
    r = anna.post("/memory/11", data=data)
    assert r.status_code == 409
    assert "inzwischen" in r.text.lower()
    assert memory.recall(ANNA)[0] == "Elsewhere changed."


@pytest.mark.concept("ME-04-A1")
@pytest.mark.parametrize(
    ("text", "extra", "status"),
    [
        ("", {}, 422),
        ("   ", {}, 422),
        ("x" * 2001, {}, 422),
        ("Steuer\x07zeichen", {}, 422),
        ("Gut.", {"label": "oeffentlich"}, 400),
        ("Gut.", {"sub": BEN}, 400),
    ],
)
def test_a_correction_is_checked_before_it_reaches_the_module(
    anna: TestClient, memory: MemoryModule, text: str, extra: dict[str, str], status: int
) -> None:
    r = correct(anna, "11", text, **extra)
    assert r.status_code == status
    assert memory.writes() == []


@pytest.mark.concept("ME-04-A1")
def test_a_locked_entry_is_only_deleted(anna: TestClient, memory: MemoryModule) -> None:
    memory.entries[ANNA][1].locked = True
    shown = cards(anna.get("/memory").text)
    assert "Wird nicht mehr verwendet" in text_of(shown["12"])
    assert shown["12"].select_one('a[href="/memory/12?edit=1"]') is None
    assert anna.get("/memory/12?edit=1").status_code == 404
    assert correct_raw(anna, "12", "Neu.").status_code == 404
    assert memory.writes() == []
    assert shown["12"].select_one('a[href="/memory/12/delete"]') is not None
    assert delete_one(anna, "12").status_code == 303
    assert [e.id for e in memory.entries[ANNA]] == ["11", "13"]


def correct_raw(client: TestClient, entry_id: str, text: str) -> Any:
    data = {"csrf_token": csrf(client, "/memory"), "text": text, "_etag": '"x"'}
    return client.post(f"/memory/{entry_id}", data=data)


# -- ME-05: delete -----------------------------------------------------------------------


@pytest.mark.concept("ME-05-A1")
def test_deleting_one_entry_asks_first_and_names_it(anna: TestClient, memory: MemoryModule) -> None:
    long = "Sehr langer Eintrag " + "x" * 200
    memory.entries[ANNA][0].text = long
    r = anna.get("/memory/11/delete")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    assert heading(r.text) == "Eintrag löschen?"
    sentence = one(doc, "#confirm-text").get_text(strip=True)
    assert (
        sentence
        == f"„{long[:120]}“ wird endgültig gelöscht. Assistant verwendet ihn danach nicht mehr."
    )
    cancel = one(doc, "button[autofocus]")
    form = cancel.find_parent("form")
    assert cancel.get_text(strip=True) == "Abbrechen"
    assert form is not None and form["method"] == "get"
    assert one(doc, "button[data-pk-variant=danger]").get_text(strip=True) == "Endgültig löschen"
    # Without the confirmation nothing reaches the module.
    path = "/memory/11/delete"
    r = anna.post(path, data={"csrf_token": csrf(anna, path)})
    assert (r.status_code, r.headers["location"]) == (303, path)
    assert memory.writes() == []


@pytest.mark.concept("ME-05-A1")
def test_a_confirmed_deletion_is_gone_from_list_and_assistant(
    anna: TestClient, memory: MemoryModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    # No fresh sign-in for one entry (MF-14, ME-33).
    age(anna, 3600)
    r = delete_one(anna, "12")
    assert (r.status_code, r.headers["location"]) == (303, "/memory")
    page = anna.get("/memory").text
    assert "12" not in cards(page)
    assert "Kunde Z" not in page
    assert "Kunde Z möchte vormittags angerufen werden." not in memory.recall(ANNA)
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "me.delete"]
    assert len(rows) == 1 and rows[0]["effect"] == "delete"
    cid = rows[0]["correlation_id"]
    assert f"Gelöscht. Kennung: {cid}" in " ".join(
        BeautifulSoup(page, "html.parser").get_text().split()
    )
    assert memory.journal[-1]["correlation_id"] == cid


@pytest.mark.concept("ME-05", "MF-14")
def test_an_entry_changed_after_its_dialog_was_shown_is_not_deleted(
    anna: TestClient, memory: MemoryModule
) -> None:
    dialog = anna.get("/memory/12/delete").text
    form = {name: hidden(dialog, name) for name in ("csrf_token", "_etag")}
    (entry,) = [e for e in memory.entries[ANNA] if e.id == "12"]
    entry.text = "Kunde Z möchte nachmittags angerufen werden."
    r = anna.post("/memory/12/delete", data={**form, "_confirmed": "yes"})
    assert r.status_code == 409  # noqa: PLR2004
    assert "inzwischen" in r.text and "Nichts wurde gelöscht." in r.text
    assert entry in memory.entries[ANNA]
    # A form without the version is refused before the module is asked.
    del form["_etag"]
    assert anna.post("/memory/12/delete", data={**form, "_confirmed": "yes"}).status_code == 400  # noqa: PLR2004


def test_an_entry_whose_version_is_none_is_deleted_without_one(
    anna: TestClient, memory: MemoryModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(MemoryModule, "_tag", lambda *_: "ohne Anführung é")
    dialog = anna.get("/memory/12/delete").text
    assert 'name="_etag"' not in dialog
    form = {"csrf_token": hidden(dialog, "csrf_token"), "_confirmed": "yes"}
    for version in ({}, {"_etag": '"from-the-form"'}, {"_etag": "é"}):
        r = anna.post("/memory/12/delete", data={**form, **version})
        assert r.status_code not in (303, 500)
        assert "if-match" not in memory.writes()[-1][3]
    assert "12" in [e.id for e in memory.entries[ANNA]]


# -- ME-05-A2, A3: delete everything -------------------------------------------------------


@pytest.mark.concept("ME-05-A2")
def test_deleting_everything_needs_a_fresh_sign_in_first(
    anna: TestClient, world: World, memory: MemoryModule
) -> None:
    age(anna, 3600)
    r = anna.get("/memory/delete-all")
    assert r.status_code == 200
    assert 'href="/auth/step-up?' in r.text
    # The posted form is refused just as well; nothing reaches the module.
    r = anna.post(
        "/memory/delete-all",
        data={
            "csrf_token": csrf(anna, "/memory"),
            "_confirmed": "yes",
            "count": "3",
            "confirm_count": "3",
            "_etag": memory.collection_etag(ANNA),
        },
    )
    assert r.status_code == 200 and 'href="/auth/step-up?' in r.text
    assert memory.writes() == []
    assert len(memory.entries[ANNA]) == 3  # noqa: PLR2004


@pytest.mark.concept("ME-05-A2")
def test_after_a_fresh_sign_in_everything_is_deleted_with_a_receipt(
    anna: TestClient, world: World, memory: MemoryModule
) -> None:
    age(anna, 3600)
    link = step_up_link(anna.get("/memory/delete-all").text)
    back = fresh_sign_in(anna, world, link)
    assert back.status_code == 302
    r = anna.get(back.headers["location"])
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    assert heading(r.text) == "Alle 3 Einträge löschen?"
    assert "Geben Sie zur Bestätigung die Zahl 3 ein." in r.text
    assert one(doc, "button[autofocus]").get_text(strip=True) == "Abbrechen"
    form = {
        "csrf_token": hidden(r.text, "csrf_token"),
        "_confirmed": "yes",
        "count": hidden(r.text, "count"),
        "_etag": hidden(r.text, "_etag"),
        "_idempotency": hidden(r.text, "_idempotency"),
    }
    # The wrong number deletes nothing.
    wrong = anna.post("/memory/delete-all", data={**form, "confirm_count": "2"})
    assert wrong.status_code == 422
    assert memory.writes() == []
    done = anna.post("/memory/delete-all", data={**form, "confirm_count": "3"})
    assert (done.status_code, done.headers["location"]) == (303, "/memory")
    assert memory.entries[ANNA] == [] and memory.recall(ANNA) == []
    page = anna.get("/memory")
    shown = " ".join(BeautifulSoup(page.text, "html.parser").get_text().split())
    assert cards(page.text) == {}
    receipt = memory.journal[-1]["receipt"]
    assert "3 Einträge gelöscht." in shown
    assert re.search(r"Ausgeführt am \d\d\.\d\d\.\d{4}, \d\d:\d\d\. Kennung: " + receipt, shown)
    # Ben's memory is untouched.
    assert len(memory.entries[BEN]) == 1


@pytest.mark.concept("ME-05-A3")
def test_cancelling_deletes_nothing(anna: TestClient, memory: MemoryModule) -> None:
    r = anna.get("/memory/delete-all")
    doc = BeautifulSoup(r.text, "html.parser")
    cancel = one(doc, "button[autofocus]").find_parent("form")
    assert cancel is not None
    assert (cancel["method"], cancel["action"]) == ("get", "/memory")
    # A post without the confirmation is no deletion either.
    r = anna.post(
        "/memory/delete-all",
        data={
            "csrf_token": hidden(r.text, "csrf_token"),
            "count": "3",
            "confirm_count": "3",
            "_etag": hidden(r.text, "_etag"),
        },
    )
    assert (r.status_code, r.headers["location"]) == (303, "/memory/delete-all")
    assert memory.writes() == []
    assert len(memory.entries[ANNA]) == 3  # noqa: PLR2004


@pytest.mark.concept("ME-05-A2")
def test_a_new_entry_in_between_asks_again_with_the_new_number(
    anna: TestClient, memory: MemoryModule
) -> None:
    r = anna.get("/memory/delete-all")
    form = {
        "csrf_token": hidden(r.text, "csrf_token"),
        "_confirmed": "yes",
        "count": "3",
        "confirm_count": "3",
        "_etag": hidden(r.text, "_etag"),
        "_idempotency": hidden(r.text, "_idempotency"),
    }
    memory.entries[ANNA].append(Entry("14", "Neu dazugekommen."))
    again = anna.post("/memory/delete-all", data=form)
    assert again.status_code == 409
    assert "Alle 4 Einträge löschen?" in again.text
    assert len(memory.entries[ANNA]) == 4  # noqa: PLR2004


@pytest.mark.concept("ME-05-A2")
def test_the_modules_own_check_of_the_sign_in_is_the_control(
    anna: TestClient, memory: MemoryModule
) -> None:
    memory.step_up_window = -1
    r = anna.get("/memory/delete-all")
    form = {
        "csrf_token": hidden(r.text, "csrf_token"),
        "_confirmed": "yes",
        "count": "3",
        "confirm_count": "3",
        "_etag": hidden(r.text, "_etag"),
        "_idempotency": hidden(r.text, "_idempotency"),
    }
    refused = anna.post("/memory/delete-all", data=form)
    assert refused.status_code == 200
    assert 'href="/auth/step-up?' in refused.text
    assert len(memory.entries[ANNA]) == 3  # noqa: PLR2004


@pytest.mark.concept("MF-10")
def test_memory_writes_need_the_form_token(anna: TestClient, memory: MemoryModule) -> None:
    for path, data in (
        ("/memory/11", {"text": "Neu.", "_etag": '"x"'}),
        ("/memory/11/delete", {"_confirmed": "yes"}),
        ("/memory/delete-all", {"_confirmed": "yes", "count": "3", "confirm_count": "3"}),
    ):
        r = anna.post(path, data={**data, "csrf_token": "wrong"})
        assert r.status_code == 403, path
    assert memory.writes() == []


@pytest.mark.concept("MF-14")
def test_without_a_memory_module_the_page_says_so(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/memory")
    assert r.status_code == 200
    assert "Kein angebundenes Modul führt ein Gedächtnis für Sie." in r.text
