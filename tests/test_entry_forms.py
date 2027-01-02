"""The form of an entry, the one button in its place, and the page of a whole module.

What a form of an entry asks for is what the module sends with that entry. A module of its own
declares the collections here; nothing in the area knows its name or its groups.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
import yaml
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from test_a11y import check_page
from test_a11y_baseline import structure_problems
from test_contract_v2 import _probe_pages
from test_fresh_login import age, fresh_sign_in, sessions
from test_notifications import form as notifications_form

from app.core.modules import ModuleClient
from app.core.text import clean
from app.forms import moment_text
from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, hidden, query, sign_in
from standins.idp import ISSUER, PASSWORDS, PEOPLE, SSO_COOKIE
from standins.module import StandInModule

ANNA = PEOPLE["anna"].sub
MODULE = "papaia-probe"
PAGE = f"/groups/{MODULE}"


def _t(text: str) -> dict[str, str]:
    return {"de": text, "en": text}


def _f(key: str, kind: str, title: str, **more: Any) -> dict[str, Any]:
    return {"key": key, "type": kind, "title": _t(title), **more}


KEYS = {
    "id": "keys",
    "kind": "collection",
    "title": _t("Ist das Ihr Schlüssel?"),
    "data_class": "personal",
    "sensitive": True,
    "item": {
        "fields": [
            _f("source", "text", "Kam von", max_length=200, editable=False, content=True),
            _f("mine", "boolean", "Das ist meiner", hint=_t("Erst danach gilt er."), default=False),
            _f(
                "code", "text", "Zahl", max_length=6, hint=_t("Nur die Zahl, die Sie selbst lesen.")
            ),
        ]
    },
    "operations": ["update", "delete"],
}
ROOMS = {
    "id": "rooms",
    "kind": "collection",
    "title": _t("Räume"),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("name", "text", "Raum", max_length=80, editable=False),
            _f("locked", "boolean", "Gesperrt"),
        ]
    },
    "operations": ["update"],
}
NOTES = {
    "id": "notes",
    "kind": "collection",
    "title": _t("Notizen"),
    "description": _t("Was Sie sich merken."),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("text", "text", "Text", max_length=40),
            _f("until", "date", "Bis", max_days=90),
            _f(
                "tags",
                "multi_choice",
                "Art",
                options=[{"value": v, "title": _t(v.upper())} for v in ("a", "b", "c")],
            ),
            _f("who", "person", "Für"),
            _f("seen", "datetime", "Gesehen", max_days=90, editable=False),
        ]
    },
    "operations": ["create", "update", "delete", "end"],
    "empty_hint": _t("Noch nichts notiert."),
}
SETTINGS = {
    "id": "general",
    "title": _t("Allgemein"),
    "data_class": "personal",
    "settings": [
        _f("short", "boolean", "Kurz", default=False),
        _f("plan", "text", "Tarif", max_length=20, editable=False),
    ],
}


def install(world: World, *groups: dict[str, Any]) -> StandInModule:
    probe = _probe_pages(world)
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"][-1]["groups"] = list(groups)
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    probe.collections = {g["id"] for g in groups if g.get("kind") == "collection"}
    probe.groups = {
        g["id"]: {} if g["id"] in probe.collections else {"short": False} for g in groups
    }
    probe.sensitive = {g["id"] for g in groups if g.get("sensitive")}
    return probe


@pytest.fixture
def probe(world: World) -> StandInModule:
    module = install(world, KEYS, NOTES, ROOMS, SETTINGS)
    module.people = {"p-ben": "Ben Muster"}
    # `plan` is the module's own: a write never holds it, so the stand-in must not ask for it.
    module.set(ANNA, "general", {"short": False, "plan": "Gold"})
    return module


@pytest.fixture
def anna(world: World, probe: StandInModule) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        yield client


def entry(ident: str, *operations: str, state: str = "active", **fields: Any) -> dict[str, Any]:
    return {"id": ident, "state": state, "fields": fields, "operations": list(operations)}


def form_of(page: str, group: str, ident: str) -> Tag | None:
    action = f"/m/{MODULE}/{group}/items/{ident}/update"
    return BeautifulSoup(page, "html.parser").select_one(f'form[action="{action}"]')


def asked(form: Tag) -> set[str]:
    """The fields of the group a form asks for, hidden ones included."""
    names = {str(i["name"]) for i in form.select("input[name], select[name], textarea[name]")}
    return {n.split(".", 1)[1] for n in names if "." in n}


def sent(probe: StandInModule) -> list[Any]:
    return [s for s in probe.seen if s.method == "POST"]


def carried(form: Tag) -> dict[str, str]:
    return {str(i["name"]): str(i.get("value", "")) for i in form.select("input[type=hidden]")}


# -- what the form of an entry asks for ---------------------------------------------------


@pytest.mark.concept("MF-41")
def test_the_form_asks_for_what_the_module_sent_with_this_entry(
    anna: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [
        entry("a", "update", source="… 0001", mine=False),
        entry("b", "update", source="Zwei", code=""),
        entry("c", "delete", source="Drei", mine=False),
        entry("d", "update", source="Vier"),
    ]
    page = anna.get(f"/m/{MODULE}/keys").text
    forms = {i: form_of(page, "keys", i) for i in "abcd"}
    assert {i: asked(f) for i, f in forms.items() if f is not None} == {
        "a": {"mine"},
        "b": {"code"},
    }
    # A text field is asked with its hint; the sentence of the module stands at the field.
    assert forms["b"] is not None and "Nur die Zahl, die Sie selbst lesen." in forms["b"].text


@pytest.mark.concept("MF-41")
def test_only_the_changed_fields_are_sent(anna: TestClient, probe: StandInModule) -> None:
    past = (dt.date.today() - dt.timedelta(days=3)).isoformat()
    stored: dict[str, Any] = {"text": "Alt", "until": past, "tags": ["c", "a"], "who": "p-ben"}
    probe.items[(ANNA, "notes")] = [entry("n", "update", **stored)]
    form = form_of(anna.get(f"/m/{MODULE}/notes").text, "notes", "n")
    assert form is not None and asked(form) == {"text", "until", "tags"}  # a person stays
    data = {**carried(form), "notes.text": "Neu", "notes.until": past, "notes.tags": ["a", "c"]}
    # A name the form did not ask for is not read, and a date that has passed does not hold it up.
    r = anna.post(str(form["action"]), data={**data, "notes.who": "p-cem", "notes.seen": "x"})
    assert (r.status_code, r.headers["location"]) == (303, f"/m/{MODULE}/notes")
    (post,) = sent(probe)
    assert json.loads(post.body) == {"text": "Neu"}
    assert post.headers["if-match"] == carried(form)["_etag"]


@pytest.mark.concept("MF-41")
def test_a_form_nobody_changed_sends_nothing(anna: TestClient, probe: StandInModule) -> None:
    probe.items[(ANNA, "rooms")] = [entry("r", "update", name="Lager", locked=True)]
    form = form_of(anna.get(f"/m/{MODULE}/rooms").text, "rooms", "r")
    assert form is not None
    data = {**carried(form), "rooms.locked": "on"}
    r = anna.post(str(form["action"]), data=data)
    assert r.status_code == 303 and sent(probe) == []
    assert "Es wurde nichts geändert." in anna.get(r.headers["location"]).text


@pytest.mark.concept("MF-41")
def test_an_error_stands_at_the_field_of_its_entry(anna: TestClient, probe: StandInModule) -> None:
    probe.items[(ANNA, "notes")] = [
        entry("n", "update", text="Eins", tags=[]),
        entry("m", "update", text="Zwei", tags=[]),
    ]
    page = anna.get(f"/m/{MODULE}/notes").text
    form = form_of(page, "notes", "n")
    assert form is not None
    # Found by the area: nothing is sent.
    r = anna.post(str(form["action"]), data={**carried(form), "notes.text": "x" * 41})
    assert r.status_code == 422 and sent(probe) == []
    doc = BeautifulSoup(r.text, "html.parser")
    (bad,) = doc.select('[aria-invalid="true"]')
    assert (bad["id"], bad["value"]) == ("notes--n--text", "x" * 41)
    link = doc.select_one("#error-summary a")
    assert link is not None and link["href"] == "#notes--n--text"
    # Refused by the module: the same place, and what was typed is still there.
    probe.reject = {"text": "pattern_mismatch"}
    r = anna.post(str(form["action"]), data={**carried(form), "notes.text": "Neu"})
    assert r.status_code == 422
    (bad,) = BeautifulSoup(r.text, "html.parser").select('[aria-invalid="true"]')
    assert (bad["id"], bad["value"]) == ("notes--n--text", "Neu")


CODES = {
    "id": "codes",
    "kind": "collection",
    "title": _t("Zahlen"),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("code", "text", "Zahl", max_length=6),
            _f("note", "text", "Notiz", max_length=40),
            _f("left", "integer", "Versuche", min=0, max=3, editable=False),
        ]
    },
    "operations": ["update", "delete"],
}


@pytest.mark.concept("3.6", "MF-41")
def test_after_a_refused_value_the_form_stands_on_the_entry_as_it_is_now(world: World) -> None:
    """A refusal may change the entry. The next step goes out with the new version, and what
    somebody else changed meanwhile is not written back."""
    module = install(world, CODES)
    module.items[(ANNA, "codes")] = [entry("a", "update", "delete", code="", note="Alt", left=3)]
    page = f"/m/{MODULE}/codes"

    def count(item: dict[str, Any]) -> None:
        item["fields"]["left"] -= 1
        item["fields"]["note"] = "Von woanders"
        if not item["fields"]["left"]:
            del item["fields"]["code"], item["fields"]["note"]

    module.reject, module.on_reject = {"code": "pattern_mismatch"}, count
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        shown = client.get(page).text
        for left in (2, 1):
            form = form_of(shown, "codes", "a")
            assert form is not None
            note = form.select_one('input[name="codes.note"]')
            assert note is not None
            typed = {**carried(form), "codes.code": "111111", "codes.note": note["value"]}
            r = client.post(str(form["action"]), data=typed)
            # Each attempt reaches the module; none fails for an old version.
            assert r.status_code == 422 and len(sent(module)) == 3 - left
            assert json.loads(sent(module)[-1].body) == {"code": "111111"}
            shown = r.text
            doc = BeautifulSoup(shown, "html.parser")
            (bad,) = doc.select('[aria-invalid="true"]')
            assert (bad["name"], bad["value"]) == ("codes.code", "111111")
            fields = {str(i["name"]): i.get("value") for i in doc.select("main input[name]")}
            assert fields["codes.note"] == "Von woanders"
            (told,) = [d for d in doc.select("main dt") if d.get_text() == "Versuche"]
            count_now = told.find_next("dd")
            assert count_now is not None and count_now.get_text() == str(left)
        # The last one: nothing is asked for any more, and the reason is still told.
        form = form_of(shown, "codes", "a")
        assert form is not None
        r = client.post(str(form["action"]), data={**carried(form), "codes.code": "222222"})
        assert r.status_code == 422 and form_of(r.text, "codes", "a") is None
        summary = BeautifulSoup(r.text, "html.parser").select_one("#error-summary")
        assert summary is not None and "nicht erlaubt" in summary.get_text()


@pytest.mark.concept("3.6", "MF-41")
@pytest.mark.parametrize("alone", [True, False], ids=["one field", "two fields"])
def test_what_was_typed_for_another_value_does_not_go_on_with_the_new_version(
    world: World, *, alone: bool
) -> None:
    module = install(world, CODES)
    fields = {"note": "A"} if alone else {"note": "A", "code": ""}
    module.items[(ANNA, "codes")] = [entry("a", "update", "delete", **fields, left=3)]

    def elsewhere(item: dict[str, Any]) -> None:
        item["fields"]["note"] = "B"

    module.reject, module.on_reject = {"note": "pattern_mismatch"}, elsewhere
    page = f"/m/{MODULE}/codes"
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        form = form_of(client.get(page).text, "codes", "a")
        assert form is not None
        r = client.post(str(form["action"]), data={**carried(form), "codes.note": "C"})
        assert r.status_code == 409 and len(sent(module)) == 1
        doc = BeautifulSoup(r.text, "html.parser")
        assert "inzwischen an anderer Stelle geändert" in doc.get_text()
        # The value stored now is what the page shows, and nothing of what was typed.
        note = doc.select_one('main input[name="codes.note"]')
        assert note is not None and note["value"] == "B"
        assert not doc.select('main input[value="C"]')


@pytest.mark.concept("MF-41")
def test_an_entry_that_changed_meanwhile_is_not_measured_against_the_new_one(
    anna: TestClient, probe: StandInModule
) -> None:
    item = entry("a", "update", source="… 0001", mine=False)
    probe.items[(ANNA, "keys")] = [item]
    form = form_of(anna.get(f"/m/{MODULE}/keys").text, "keys", "a")
    assert form is not None
    item["fields"] = {"source": "… 9999", "mine": False}
    r = anna.post(str(form["action"]), data=carried(form))
    assert r.status_code == 409 and sent(probe) == []
    assert "… 9999" in r.text and "inzwischen" in r.text


@pytest.mark.concept("MF-41")
def test_an_entry_that_asks_for_nothing_takes_nothing(
    anna: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [
        entry("c", "delete", source="Drei", mine=False),
        entry("d", "update", source="Vier"),
    ]
    token = csrf(anna, f"/m/{MODULE}/notes")
    for ident in "cd":
        tag = probe.item_etag(next(i for i in probe.items[(ANNA, "keys")] if i["id"] == ident))
        data = {"csrf_token": token, "_etag": tag, "keys.mine": "on"}
        path = f"/m/{MODULE}/keys/items/{ident}/update"
        assert anna.post(path, data=data).status_code == 404
    assert sent(probe) == []


# -- one button in place of the form ------------------------------------------------------


@pytest.mark.concept("MF-41", "3.6")
def test_one_button_only_in_a_sensitive_group_and_only_for_a_single_no(
    anna: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [
        entry("no", "update", source="Eins", mine=False),
        entry("yes", "update", source="Zwei", mine=True),
        entry("two", "update", source="Drei", mine=False, code=""),
    ]
    probe.items[(ANNA, "rooms")] = [entry("r", "update", name="Lager", locked=False)]
    page = anna.get(f"/m/{MODULE}/keys").text
    buttons = {}
    for ident in ("no", "yes", "two"):
        form = form_of(page, "keys", ident)
        assert form is not None
        button = form.select_one("button")
        assert button is not None
        buttons[ident] = (button.get_text(strip=True), bool(form.select("input[type=checkbox]")))
    assert buttons == {
        "no": ("Das ist meiner", False),
        "yes": ("Speichern", True),
        "two": ("Speichern", True),
    }
    # The button stands below everything the entry says, with the module's hint.
    one = form_of(page, "keys", "no")
    assert one is not None and "Erst danach gilt er." in one.text
    row = one.find_parent("li")
    assert row is not None and row.text.index("Eins") < row.text.index("Das ist meiner")
    # Elsewhere a yes/no field is a tick and "Speichern", without a sign-in.
    form = form_of(anna.get(f"/m/{MODULE}/rooms").text, "rooms", "r")
    assert form is not None and form.select_one("input[type=checkbox]") is not None
    age(anna, 3600)
    r = anna.post(str(form["action"]), data={**carried(form), "rooms.locked": "on"})
    assert r.status_code == 303
    assert json.loads(sent(probe)[-1].body) == {"locked": True}


@pytest.mark.concept("3.6", "MF-20")
def test_after_the_fresh_sign_in_nothing_is_sent_by_itself(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "update", source="… 0001", mine=False)]
    form = form_of(anna.get(PAGE).text, "keys", "a")
    assert form is not None
    probe.step_up_window = 0
    age(anna, 3600)
    r = anna.post(str(form["action"]), data=carried(form))
    assert r.headers["location"] == "/auth/step-up?next=%2Fgroups%2Fpapaia-probe"
    before = len(sent(probe))
    probe.step_up_window = 300
    back = fresh_sign_in(anna, world, r.headers["location"]).headers["location"]
    page = anna.get(back).text
    assert back == PAGE and "Bitte wählen Sie den Schritt noch einmal." in page
    assert len(sent(probe)) == before
    assert probe.items[(ANNA, "keys")][0]["fields"]["mine"] is False
    form = form_of(page, "keys", "a")
    assert form is not None
    r = anna.post(str(form["action"]), data=carried(form))
    assert (r.status_code, r.headers["location"]) == (303, f"{PAGE}#part-keys")
    assert json.loads(sent(probe)[-1].body) == {"mine": True}


@pytest.mark.concept("3.6", "ME-36")
def test_what_was_typed_for_an_entry_is_not_kept_over_the_sign_in(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [entry("b", "update", source="Zwei", code="")]
    form = form_of(anna.get(PAGE).text, "keys", "b")
    assert form is not None
    probe.step_up_window = 0
    age(anna, 3600)
    r = anna.post(str(form["action"]), data={**carried(form), "keys.code": "493817"})
    store = anna.app.state.sessions  # type: ignore[attr-defined]
    assert "493817" not in repr([vars(s) for s in vars(store).get("_sessions", {}).values()])
    back = fresh_sign_in(anna, world, r.headers["location"]).headers["location"]
    assert "493817" not in anna.get(back).text


@pytest.mark.concept("3.6", "ME-36")
@pytest.mark.parametrize("place", [PAGE, f"/m/{MODULE}/keys"])
@pytest.mark.parametrize("how", ["cancelled", "went back"])
def test_without_the_sign_in_nothing_says_it_took_place(
    anna: TestClient, world: World, probe: StandInModule, place: str, how: str
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "update", source="… 0001", mine=False)]
    form = form_of(anna.get(place).text, "keys", "a")
    assert form is not None
    probe.step_up_window = 0
    age(anna, 3600)
    r = anna.post(str(form["action"]), data=carried(form))
    assert r.headers["location"].startswith("/auth/step-up")
    if how == "cancelled":
        asked = query(anna.get(r.headers["location"]).headers["location"])
        r = anna.get("/auth/callback", params={"state": asked["state"], "error": "access_denied"})
        assert r.status_code == 303
    assert "Anmeldung bestätigt" not in anna.get(place).text
    # The mark is gone with it: a sign-in later, for something else, does not bring it back.
    fresh_sign_in(anna, world, "/auth/step-up?next=%2F")
    assert "Anmeldung bestätigt" not in anna.get(place).text


@pytest.mark.concept("3.6", "ME-36")
def test_settings_typed_before_a_cancelled_sign_in_are_shown_as_not_saved(
    anna: TestClient, probe: StandInModule
) -> None:
    page = f"/m/{MODULE}/general"
    before = anna.get(page).text
    sent_along = {name: hidden(before, name) for name in ("csrf_token", "_etag")}
    probe.sensitive.add("general")  # the module asks for it, whatever it declared
    probe.step_up_window = 0
    age(anna, 3600)
    r = anna.post(page, data={**sent_along, "_action": "save", "general.short": "on"})
    assert r.headers["location"].startswith("/auth/step-up")
    shown = anna.get(page).text
    assert "Anmeldung bestätigt" not in shown and "Nichts wurde gespeichert." in shown
    box = BeautifulSoup(shown, "html.parser").select_one('input[name="general.short"]')
    assert box is not None and box.has_attr("checked")


@pytest.mark.concept("MF-11")
@pytest.mark.parametrize("version", [None, "abc", '"é"'])
def test_an_entry_without_a_version_offers_nothing(
    anna: TestClient,
    probe: StandInModule,
    monkeypatch: pytest.MonkeyPatch,
    version: str | None,
) -> None:
    """The module refuses a step without the version, so the area does not offer one."""
    probe.items[(ANNA, "keys")] = [entry("a", "update", "delete", source="… 0001", mine=False)]
    monkeypatch.setattr(StandInModule, "item_etag", lambda *_: version)
    for place in (PAGE, f"/m/{MODULE}/keys"):
        shown = anna.get(place).text
        assert "… 0001" in shown and "/items/a/" not in shown
    r = anna.post(
        f"/m/{MODULE}/keys/items/a/update", data={"csrf_token": csrf(anna), "keys.mine": "on"}
    )
    assert r.status_code == 404
    assert anna.get(f"/m/{MODULE}/keys/items/a/delete").status_code == 404
    assert sent(probe) == []


LISTS = {
    "id": "lists",
    "kind": "collection",
    "title": _t("Listen"),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("name", "text", "Name", max_length=40),
            _f("body", "multiline_text", "Inhalt", max_length=200),
            _f(
                "ways",
                "ordered_multi_choice",
                "Wege",
                options=[{"value": v, "title": _t(v.upper())} for v in ("a", "b", "c")],
            ),
        ]
    },
    "operations": ["create", "update"],
}


@pytest.fixture
def lists(world: World) -> Iterator[tuple[TestClient, StandInModule]]:
    module = install(world, LISTS)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        yield client, module


@pytest.mark.concept("MF-41")
@pytest.mark.parametrize("stored", ["Eins\nZwei", "Eins\r\nZwei", "\nEins\n\nZwei\n"])
def test_a_text_of_several_lines_nobody_touched_is_not_sent(
    lists: tuple[TestClient, StandInModule], stored: str
) -> None:
    client, module = lists
    module.items[(ANNA, "lists")] = [entry("a", "update", name="Alt", body=stored)]
    page = client.get(f"/m/{MODULE}/lists").text
    form = form_of(page, "lists", "a")
    assert form is not None
    # As a browser sends it: without the first line break after the tag, line ends as CRLF.
    raw = re.search(r'name="lists.body"[^>]*>(.*?)</textarea>', str(form), re.S)
    assert raw is not None
    body = raw[1].replace("\r\n", "\n").removeprefix("\n").replace("\n", "\r\n")
    data = {**carried(form), "lists.name": "Neu", "lists.body": body}
    assert client.post(str(form["action"]), data=data).status_code == 303
    assert json.loads(sent(module)[-1].body) == {"name": "Neu"}
    # A line more is a change, and the module gets its line ends.
    form = form_of(client.get(f"/m/{MODULE}/lists").text, "lists", "a")
    assert form is not None
    data = {**carried(form), "lists.name": "Neu", "lists.body": body + "\r\nDrei"}
    assert client.post(str(form["action"]), data=data).status_code == 303
    (changed,) = json.loads(sent(module)[-1].body).values()
    assert changed.endswith("\nDrei") and "\r" not in changed


@pytest.mark.concept("MF-41")
def test_an_order_is_shown_with_an_entry_and_not_asked_for(
    lists: tuple[TestClient, StandInModule],
) -> None:
    client, module = lists
    module.items[(ANNA, "lists")] = [entry("a", "update", name="Alt", ways=["c", "a"])]
    page = client.get(f"/m/{MODULE}/lists").text
    form = form_of(page, "lists", "a")
    assert form is not None and asked(form) == {"name"}
    assert "C, A" in BeautifulSoup(page, "html.parser").get_text()


@pytest.mark.concept("MF-41")
def test_an_arrow_in_the_form_for_a_new_entry_creates_nothing(
    lists: tuple[TestClient, StandInModule],
) -> None:
    client, module = lists
    page = f"/m/{MODULE}/lists"
    data = {
        "csrf_token": csrf(client, page),
        "_action": "move:ways:b:up",
        "lists.name": "Neu",
        "lists.ways.order": ["a", "b", "c"],
        "lists.ways": ["b"],
    }
    r = client.post(f"{page}/items", data=data)
    assert r.status_code == 200 and sent(module) == []
    doc = BeautifulSoup(r.text, "html.parser")
    assert [i["value"] for i in doc.select('input[name="lists.ways.order"]')] == ["b", "a", "c"]
    name = doc.select_one('input[name="lists.name"]')
    assert name is not None and name["value"] == "Neu"
    assert "Reihenfolge geändert, noch nicht gespeichert." in doc.get_text()


# -- the page of the whole module ---------------------------------------------------------


def full(probe: StandInModule) -> None:
    seen = {"at": "2027-01-02T09:30", "tz": "Europe/Berlin"}
    probe.items[(ANNA, "keys")] = [entry("a", "update", "delete", source="… 0001", mine=False)]
    probe.items[(ANNA, "rooms")] = [entry("r", "update", name="Lager", locked=False)]
    probe.items[(ANNA, "notes")] = [
        entry("n", "update", "delete", "end", text="Eins", until="2027-02-03", seen=seen),
        entry("o", "delete", state="ended", text="Zwei", tags=["a", "b"]),
    ]


@pytest.mark.concept("MF-11")
def test_the_module_page_shows_every_group_in_the_declared_order(
    anna: TestClient, probe: StandInModule
) -> None:
    full(probe)
    doc = BeautifulSoup(anna.get(PAGE).text, "html.parser")
    titles = [h.get_text(strip=True) for h in doc.select("main h2")]
    assert titles == ["Ist das Ihr Schlüssel?", "Notizen", "Räume", "Allgemein"]
    assert "Was Sie sich merken." in doc.text
    actions = {str(f["action"]) for f in doc.select("main form")}
    assert {
        f"/m/{MODULE}/keys/items/a/update",
        f"/m/{MODULE}/notes/items",
        f"/m/{MODULE}/notes/items/n/update",
        f"/m/{MODULE}/rooms/items/r/update",
        f"/m/{MODULE}/general",
    } <= actions
    reload = doc.find("a", string="Stand neu laden")
    assert isinstance(reload, Tag) and reload["href"] == PAGE
    # Values a person can read: a day, a moment, yes or no.
    text = " ".join(doc.text.split())
    assert "03.02.2027" in text and "02.01.2027, 09:30" in text
    assert "False" not in text and "2027-02-03" not in text.replace('value="2027-02-03"', "")
    # A settings field nobody can change is text.
    assert "Gold" in text and 'name="general.plan"' not in str(doc)


def seen_text(client: TestClient, page: str = PAGE) -> str:
    """What stands with "Gesehen" on the page."""
    doc = BeautifulSoup(client.get(page).text, "html.parser")
    (term,) = [t for t in doc.select("main dt") if t.get_text() == "Gesehen"]
    value = term.find_next("dd")
    assert value is not None
    return value.get_text(strip=True)


# The clocks of Berlin go back on 31 October 2027 at 03:00, those of New York a week later.
MOMENTS = [
    # An ordinary moment.
    ("America/New_York", "2027-01-02T09:30", "Europe/Berlin", "02.01.2027, 03:30"),
    ("Asia/Kolkata", "2027-01-02T20:00", "Europe/Berlin", "03.01.2027, 00:30"),
    ("Europe/Berlin", "2027-01-02T09:30", "Europe/Berlin", "02.01.2027, 09:30"),
    # The module's clock shows 02:30 twice; nobody can tell which one, and it matters.
    (
        "America/New_York",
        "2027-10-31T02:30",
        "Europe/Berlin",
        "31.10.2027, 02:30 (Europe/Berlin)",
    ),
    # For a person with the same clock both read the same.
    ("Europe/Berlin", "2027-10-31T02:30", "Europe/Berlin", "31.10.2027, 02:30"),
    ("Europe/Vienna", "2027-10-31T02:30", "Europe/Berlin", "31.10.2027, 02:30"),
    # The moment is certain, but the person's clock shows it twice.
    ("Europe/Berlin", "2027-10-31T00:30", "UTC", "31.10.2027, 02:30 (UTC+02:00)"),
    ("Europe/Berlin", "2027-10-31T01:30", "UTC", "31.10.2027, 02:30 (UTC+01:00)"),
    ("America/New_York", "2027-11-07T06:30", "UTC", "07.11.2027, 01:30 (UTC-05:00)"),
    # Just before and after the hour nothing is added.
    ("Europe/Berlin", "2027-10-30T23:59", "UTC", "31.10.2027, 01:59"),
    ("Europe/Berlin", "2027-10-31T02:00", "UTC", "31.10.2027, 03:00"),
]


@pytest.mark.concept("MF-11", "MF-12")
@pytest.mark.parametrize("moment", MOMENTS, ids=lambda m: " ".join(m[:3]))
def test_a_moment_is_shown_in_the_time_zone_of_the_person(
    anna: TestClient, world: World, probe: StandInModule, moment: tuple[str, str, str, str]
) -> None:
    person, at, tz, text = moment
    probe.items[(ANNA, "notes")] = [entry("n", "delete", text="Eins", seen={"at": at, "tz": tz})]
    world.prefs.change_elsewhere(ANNA, {"time_zone": person})
    sessions(anna)[0].prefs_etag = None  # the next page reads the record again
    assert seen_text(anna) == text
    assert seen_text(anna, f"/m/{MODULE}/notes") == text


def test_a_moment_at_the_end_of_the_calendar_is_no_text_and_no_error() -> None:
    for at, tz in (("9999-12-31T23:59", "America/New_York"), ("0001-01-01T00:00", "Asia/Tokyo")):
        assert moment_text({"at": at, "tz": tz}, "de", "Europe/Berlin") == ""


@pytest.mark.concept("MF-12")
def test_a_time_zone_chosen_in_the_area_holds_from_the_next_page_on(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    full(probe)
    assert seen_text(anna) == "02.01.2027, 09:30"
    page = anna.get("/groups/platform").text
    sent_along = {name: hidden(page, name) for name in ("csrf_token", "_etag")}
    chosen = {"locale": "browser", "appearance": "system", "time_zone": "America/New_York"}
    assert anna.post(
        "/groups/platform", data={**sent_along, "_action": "save", **chosen}
    ).is_redirect
    assert seen_text(anna) == "02.01.2027, 03:30"
    data = notifications_form(anna, time_zone="Asia/Kolkata")
    assert anna.post("/notifications", data=data).is_redirect
    assert seen_text(anna) == "02.01.2027, 14:00"


@pytest.mark.concept("MF-12")
def test_without_the_stored_zone_the_one_of_the_installation_holds(
    world: World, probe: StandInModule
) -> None:
    full(probe)
    world.net.down.add("prefs")
    settings = replace(world.settings, default_time_zone="Europe/Lisbon")
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as client:
        sign_in(client, world.idp, "anna")
        assert sessions(client)[0].time_zone is None
        assert seen_text(client) == "02.01.2027, 08:30"


@pytest.mark.concept("MF-11")
def test_an_empty_list_nobody_can_add_to_is_left_out(
    anna: TestClient, probe: StandInModule
) -> None:
    doc = BeautifulSoup(anna.get(PAGE).text, "html.parser")
    assert [h.get_text(strip=True) for h in doc.select("main h2")] == ["Notizen", "Allgemein"]
    assert "Noch nichts notiert." in doc.text
    assert anna.get(f"/m/{MODULE}/rooms").status_code == 200


@pytest.mark.concept("MF-11", "PLT-61-A9")
def test_the_module_page_is_accessible(anna: TestClient, probe: StandInModule) -> None:
    full(probe)
    for path in (PAGE, f"/m/{MODULE}/notes", f"/m/{MODULE}/keys"):
        page = anna.get(path).text
        assert check_page(page) == [] and structure_problems(page, "de") == [], path
        ids = re.findall(r'\sid="([^"]+)"', page)
        assert len(ids) == len(set(ids)), sorted(i for i in ids if ids.count(i) > 1)


@pytest.mark.concept("MF-11", "MF-10")
def test_every_step_leads_back_to_where_it_began(anna: TestClient, probe: StandInModule) -> None:
    full(probe)
    page = anna.get(PAGE).text
    token = csrf(anna, PAGE)
    # A new entry and a settings group.
    day = (dt.date.today() + dt.timedelta(days=9)).isoformat()
    new = {"csrf_token": token, "notes.text": "Drei", "notes.who": "p-ben", "notes.until": day}
    data = {**new, "_page": "module"}
    r = anna.post(f"/m/{MODULE}/notes/items", data=data)
    assert r.headers["location"] == f"{PAGE}#part-notes"
    assert "Eintrag" in anna.get(PAGE).text
    form = BeautifulSoup(page, "html.parser").select_one(f'form[action="/m/{MODULE}/general"]')
    assert form is not None
    r = anna.post(f"/m/{MODULE}/general", data={**carried(form), "general.short": "on"})
    assert r.headers["location"] == f"{PAGE}#part-general"
    # A final step: its dialog, "Abbrechen" and the step itself.
    r = anna.post(f"/m/{MODULE}/notes/items/n/end", data={"csrf_token": token, "_page": "module"})
    dialog = r.headers["location"]
    assert dialog == f"/m/{MODULE}/notes/items/n/end?page=module"
    shown = anna.get(dialog).text
    assert f'<form method="get" action="{PAGE}">' in shown
    data = {name: hidden(shown, name) for name in ("csrf_token", "_etag", "_page")}
    r = anna.post(f"/m/{MODULE}/notes/items/n/end", data={**data, "_confirmed": "yes"})
    assert r.headers["location"] == f"{PAGE}#part-notes"
    # Only this one word leads there; anything else is the group's own page.
    r = anna.post(f"/m/{MODULE}/notes/items", data={**new, "_page": "//evil.test"})
    assert r.headers["location"] == f"/m/{MODULE}/notes"


@pytest.mark.concept("MF-11", "ME-43")
def test_a_module_that_does_not_answer_names_its_groups_only(
    anna: TestClient, world: World
) -> None:
    world.net.down.add("probe-api")
    doc = BeautifulSoup(anna.get(PAGE).text, "html.parser")
    assert "nicht erreichbar" in doc.text and not doc.select("main form")
    links = [a["href"] for a in doc.select("main a.pk-card-link")]
    assert links == [f"/m/{MODULE}/{g}" for g in ("keys", "notes", "rooms", "general")]


# -- the reason of a module ----------------------------------------------------------------

WISHES = {
    "id": "wishes",
    "kind": "collection",
    "title": _t("Wünsche"),
    "data_class": "personal",
    "item": {"fields": [_f("text", "text", "Text", max_length=40)]},
    "operations": ["create"],
}
REASON = "Diese Räume trägt die Verwaltung ein. <b>Bitte</b> fragen Sie dort."


def shown_text(page: str) -> str:
    return BeautifulSoup(page, "html.parser").get_text()


@pytest.mark.concept("3.6", "MF-09")
@pytest.mark.parametrize(
    ("status", "body"),
    [
        (403, {"code": "forbidden"}),
        (409, {"code": "not_allowed_now"}),
        (422, {"code": "invalid", "errors": [{"pointer": "/text", "code": "not_allowed"}]}),
    ],
    ids=["forbidden", "not now", "invalid"],
)
def test_the_reason_of_a_module_stands_beside_the_form(
    world: World, status: int, body: dict[str, Any]
) -> None:
    """Contract, "Errors": `detail` is shown as text, and nothing typed is lost."""
    probe = install(world, WISHES)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        _refused_with_and_without_a_reason(client, probe, status, body)


def _refused_with_and_without_a_reason(
    anna: TestClient, probe: StandInModule, status: int, body: dict[str, Any]
) -> None:
    page = f"/m/{MODULE}/wishes"
    data = {
        "csrf_token": csrf(anna, page),
        "wishes.text": "Werkstatt",
        "_idempotency": str(uuid.uuid4()),
    }
    probe.answer_to_create = (status, {"status": status, **body, "detail": REASON})
    r = anna.post(f"{page}/items", data=data)
    assert r.status_code == status
    shown = BeautifulSoup(r.text, "html.parser")
    assert clean(REASON) in shown.get_text()
    assert "<b>" not in r.text
    typed = shown.select_one('input[name="wishes.text"]')
    assert typed is not None and typed["value"] == "Werkstatt"
    # It is asked for in the language of the page.
    assert sent(probe)[-1].headers["accept-language"] == "de"

    # Without a reason nothing changes: a 403 says no more than a page that is not there.
    probe.answer_to_create = (status, {"status": status, **body})
    r = anna.post(f"{page}/items", data=data)
    assert r.status_code == (404 if status == 403 else status) and clean(REASON) not in shown_text(
        r.text
    )


@pytest.mark.concept("3.6")
def test_only_version_2_has_the_reason_in_detail(world: World) -> None:
    client = ModuleClient(world.settings, None, None)  # type: ignore[arg-type]
    raw = json.dumps({"code": "not_allowed_now", "detail": "state=ENDED"}).encode()
    assert client._write_result(409, raw, None, 1).messages == {}  # noqa: SLF001
    assert client._write_result(409, raw, None, 2).messages == {"": "state=ENDED"}  # noqa: SLF001


# -- a step and the sign-in that comes between ----------------------------------------------


@pytest.mark.concept("MF-10")
def test_final_steps_are_buttons_and_hide_in_no_menu(
    anna: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "notes")] = [entry("n", "delete", "end", text="Eins", tags=[])]
    row = BeautifulSoup(anna.get(f"/m/{MODULE}/notes").text, "html.parser").select_one(
        ".pk-list-row"
    )
    assert row is not None and row.select("details") == []
    shown = {str(f["action"]).rsplit("/", 1)[1]: f.text.strip() for f in row.select("form")}
    assert shown == {"end": "Beenden", "delete": "Löschen"}


def _stale(probe: StandInModule, client: TestClient) -> None:
    probe.step_up_window = 0
    age(client, 3600)


@pytest.mark.concept("3.6", "MF-20", "MF-10")
def test_a_deletion_comes_back_to_its_own_dialog_and_says_that_nothing_happened(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [
        entry("a", "delete", source="… 0001"),
        entry("b", "delete", source="… 0002"),
    ]
    dialog = f"/m/{MODULE}/keys/items/b/delete"
    told = "Es wurde noch nichts ausgeführt."
    r = anna.post(dialog, data={"csrf_token": csrf(anna, f"/m/{MODULE}/keys"), "_page": "module"})
    assert r.headers["location"] == f"{dialog}?page=module"
    page = anna.get(r.headers["location"]).text
    assert "… 0002" in page and told not in page
    yes = BeautifulSoup(page, "html.parser").select_one("dialog form[method=post]")
    assert yes is not None
    # The sign-in is recent for the area and too old for the module.
    probe.step_up_window = 0
    time.sleep(1.1)
    r = anna.post(str(yes["action"]), data=carried(yes))
    assert query(r.headers["location"]) == {
        "next": f"{dialog}?page=module",
        "cancel": PAGE,
        "again": "1",
    }
    # Without the sign-in the dialog says nothing about one.
    assert told not in anna.get(dialog).text
    r = anna.post(str(yes["action"]), data=carried(yes))
    probe.step_up_window = 300
    before = len(sent(probe))
    back = fresh_sign_in(anna, world, r.headers["location"]).headers["location"]
    assert back == f"{dialog}?page=module"
    assert told not in anna.get(f"/m/{MODULE}/keys/items/a/delete").text  # another entry
    page = anna.get(back).text
    assert "… 0002" in page and told in page and check_page(page) == []
    assert told not in anna.get(back).text  # said once
    assert len(sent(probe)) == before and len(probe.items[(ANNA, "keys")]) == 2
    yes = BeautifulSoup(page, "html.parser").select_one("dialog form[method=post]")
    assert yes is not None
    r = anna.post(str(yes["action"]), data=carried(yes))
    assert r.headers["location"] == f"{PAGE}#part-keys"
    assert [i["id"] for i in probe.items[(ANNA, "keys")]] == ["a"]


@pytest.mark.concept("MF-05", "MF-10")
@pytest.mark.parametrize(
    ("step", "back", "told"),
    [
        ("items/a/delete", "items/a/delete", "Es wurde noch nichts ausgeführt."),
        ("items/a/update", "", "Bitte wählen Sie den Schritt noch einmal."),
        ("items/a/renew", "", "Bitte wählen Sie den Schritt noch einmal."),
        ("items", "", "Bitte wählen Sie den Schritt noch einmal."),
    ],
)
def test_a_step_with_a_lost_session_leads_back_after_the_sign_in(  # noqa: PLR0913, PLR0917
    anna: TestClient, world: World, probe: StandInModule, step: str, back: str, told: str
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "update", "delete", source="… 0001", mine=False)]
    group = f"/m/{MODULE}/keys"
    token = csrf(anna, group)
    for s in sessions(anna):
        anna.app.state.sessions.drop(s.id)  # type: ignore[attr-defined]
    data = {"csrf_token": token, "_confirmed": "yes", "keys.mine": "on"}
    r = anna.post(f"{group}/{step}", data=data)
    page = "/".join(filter(None, (group, back)))
    assert query(r.headers["location"]) == {"next": page, "again": "1"}
    # Her session at the provider has ended as well: it asks for the password.
    world.idp.refresh.clear()
    r = anna.get(r.headers["location"])
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = anna.get("/auth/callback", params={"code": code, "state": state})
    assert r.headers["location"] == page
    answer = anna.get(page)
    assert answer.status_code == 200 and told in answer.text and "… 0001" in answer.text
    assert told not in anna.get(page).text
    assert sent(probe) == [] and len(probe.items[(ANNA, "keys")]) == 1


@pytest.mark.concept("MF-05")
def test_an_ordinary_sign_in_says_nothing_about_a_step(anna: TestClient, world: World) -> None:
    sign_in(anna, world.idp, "anna", f"/m/{MODULE}/rooms")
    assert "Anmeldung bestätigt" not in anna.get(f"/m/{MODULE}/rooms").text


@pytest.mark.concept("MF-10")
def test_the_dialog_tells_entries_with_the_same_first_field_apart(
    anna: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [
        entry("a", "delete", source="Gleich", code="eins"),
        entry("b", "delete", source="Gleich", code="<b>"),
    ]
    page = anna.get(f"/m/{MODULE}/keys/items/b/delete").text
    dialog = BeautifulSoup(page, "html.parser").select_one("dialog")
    assert dialog is not None
    told = dialog.get_text(" ")
    assert "Gleich" in told and "<b>" in told and "eins" not in told
    assert dialog.select("b") == [] and check_page(page) == []


@pytest.mark.concept("MF-10")
def test_the_dialog_shows_in_full_what_its_title_shortens(
    anna: TestClient, probe: StandInModule
) -> None:
    same = "x" * 100
    probe.items[(ANNA, "keys")] = [
        entry("a", "delete", source=f"{same} eins"),
        entry("b", "delete", source=f"{same} zwei"),
    ]
    page = anna.get(f"/m/{MODULE}/keys/items/b/delete").text
    dialog = BeautifulSoup(page, "html.parser").select_one("dialog")
    assert dialog is not None
    title = dialog.select_one("h2")
    assert title is not None and "zwei" not in title.text
    assert [d.text for d in dialog.select("dd")] == [f"{same} zwei"]
    # However long the entry is: the question and the buttons come first.
    assert dialog.select_one(".pk-dialog-actions ~ dl#confirm-details") is not None
    assert "confirm-details" in str(dialog["aria-describedby"]).split()
    assert check_page(page) == []


def _browser(client: TestClient, world: World, url: str, *, password: bool) -> Any:
    """Follow the redirects as a browser does, to the page the person sees. `password`: whether
    she has to enter it on the way; asked for it or not otherwise, the test fails."""
    asked = False
    with TestClient(world.idp.app(), base_url="http://idp.test", follow_redirects=False) as idp:
        idp.cookies.set(SSO_COOKIE, "anna")
        for _hop in range(12):
            here = idp if url.startswith(ISSUER) else client
            r = here.get(url)
            if here is idp and r.status_code == 200:
                form = BeautifulSoup(r.text, "html.parser").select_one("form")
                assert form is not None and not asked
                asked = True
                data = {"username": "anna", "password": PASSWORDS["anna"]}
                r = idp.post(str(form["action"]), data=data)
            if r.status_code not in (302, 303):
                assert asked is password
                return r
            url = r.headers["location"]
    raise AssertionError("no end of redirects")


def _old_sign_in(client: TestClient, world: World, seconds: int) -> None:
    """The password was entered so long ago, at the provider as well."""
    age(client, seconds)
    for grant in world.idp.refresh.values():
        grant.auth_time = int(time.time()) - seconds
    for s in sessions(client):
        s.module_tokens.clear()
        client.app.state.modules.keeper.forget(s.sub)  # type: ignore[attr-defined]


NOTHING_YET = "Es wurde noch nichts ausgeführt."


@pytest.mark.concept("3.6", "MF-20", "MF-10")
@pytest.mark.parametrize("lost", [False, True])
@pytest.mark.parametrize(("seconds", "password"), [(10, False), (320, True)])
def test_a_deletion_asks_for_the_password_first_and_is_confirmed_once(  # noqa: PLR0913, PLR0917
    anna: TestClient, world: World, probe: StandInModule, lost: bool, seconds: int, password: bool
) -> None:
    """Also when the area's session was lost and the provider signs her in without asking: that
    counts for nothing and is not called a sign-in."""
    probe.items[(ANNA, "keys")] = [entry("a", "delete", source="… 1"), entry("b", "delete")]
    group = f"/m/{MODULE}/keys"
    token = csrf(anna, group)
    _old_sign_in(anna, world, seconds)
    if lost:
        for s in sessions(anna):
            anna.app.state.sessions.drop(s.id)  # type: ignore[attr-defined]
    r = anna.post(f"{group}/items/a/delete", data={"csrf_token": token})
    assert r.status_code == 303
    page = _browser(anna, world, r.headers["location"], password=password)
    assert page.status_code == 200 and (NOTHING_YET in page.text) is password
    assert ("Anmeldung bestätigt" in page.text) is password
    assert sent(probe) == []
    yes = BeautifulSoup(page.text, "html.parser").select_one("dialog form[method=post]")
    assert yes is not None
    r = anna.post(str(yes["action"]), data=carried(yes))
    assert r.headers["location"] == group
    assert [i["id"] for i in probe.items[(ANNA, "keys")]] == ["b"]


@pytest.mark.concept("3.6", "MF-05")
def test_a_step_after_a_silent_sign_in_is_not_called_confirmed(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "update", source="… 1", mine=False)]
    group = f"/m/{MODULE}/keys"
    token = csrf(anna, group)
    _old_sign_in(anna, world, 320)
    for s in sessions(anna):
        anna.app.state.sessions.drop(s.id)  # type: ignore[attr-defined]
    r = anna.post(f"{group}/items/a/update", data={"csrf_token": token, "keys.mine": "on"})
    page = _browser(anna, world, r.headers["location"], password=False)
    assert "Anmeldung bestätigt" not in page.text
    assert f"{NOTHING_YET} Bitte wählen Sie den Schritt noch einmal." in page.text
    assert sent(probe) == []


@pytest.mark.concept("3.6", "ME-33")
def test_a_sign_in_given_up_leaves_no_word_about_it_for_later(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "delete", source="… 1")]
    dialog = f"/m/{MODULE}/keys/items/a/delete"
    _old_sign_in(anna, world, 320)
    r = anna.get(dialog)
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/step-up?")
    assert query(r.headers["location"])["cancel"] == f"/m/{MODULE}/keys"
    # She signs in again on another way; nobody asked her to for this step.
    fresh_sign_in(anna, world, "/auth/step-up?next=%2F")
    page = anna.get(dialog)
    assert page.status_code == 200 and "Anmeldung bestätigt" not in page.text


@pytest.mark.concept("3.6", "MF-10")
def test_ending_an_entry_leaves_the_fresh_sign_in_to_the_module(
    anna: TestClient, world: World, probe: StandInModule
) -> None:
    probe.items[(ANNA, "keys")] = [entry("a", "delete", source="… 1")]
    _old_sign_in(anna, world, 320)
    world.flow.items[(ANNA, "deputies")] = [{**entry("i1", "end"), "fields": {}}]
    r = anna.get("/m/flow/deputies/items/i1/end")
    assert r.status_code == 200
