"""The reminders pages: list, change, cancel and create reminders (MF-15; ME-06, ME-48, ASS-47).

The reminders come from the collection with role `reminders` of the
assistant's declaration (contract version 2). The area shows them in the three
groups of the display table of states (d&a 2.7), each time with its weekday in
the reminder's own time zone (pattern 9, Ä-31), changes and cancels them with
the version the page was built from, and creates one without any language model
from a plain form. The module checks every call itself. Checked against a
stand-in of the module, not a live system.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Iterator
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.ui.formats import format_moment
from test_contract_v2 import catalog_doc, declaration, me_entry
from value_checks import assert_values_absent, assert_values_absent_in_text

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, hidden, sign_in
from standins.idp import PEOPLE
from standins.reminders import BASE, GROUP, Reminder, RemindersModule

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
MODULE = "papaia-assist"
AUDIENCE = "papaia-assist"
TZ = "Europe/Berlin"
ZONE = ZoneInfo(TZ)


def _choice(key: str, title: str, options: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "key": key,
        "type": "choice",
        "editable": False,
        "options": [{"value": v, "title": {"de": t, "en": t}} for v, t in options],
        "title": {"de": title, "en": title},
    }


REMINDERS_GROUP: dict[str, Any] = {
    "id": GROUP,
    "kind": "collection",
    "role": "reminders",
    "title": {"de": "Erinnerungen", "en": "Reminders"},
    "description": {
        "de": "Woran Ihr Assistant Sie erinnert.",
        "en": "What your assistant reminds you of.",
    },
    "data_class": "personal",
    "item": {
        "fields": [
            {
                "key": "text",
                "type": "text",
                "max_length": 500,
                "content": True,
                "title": {"de": "Woran soll ich Sie erinnern?", "en": "What?"},
            },
            {"key": "due", "type": "datetime", "max_days": 366, "title": {"de": "Wann?"}},
            {
                "key": "repeat",
                "type": "recurrence",
                "default": {"form": "none"},
                "title": {"de": "Wiederholen", "en": "Repeat"},
            },
            _choice(
                "status",
                "Zustand",
                [
                    ("geplant", "Geplant"),
                    ("verschoben", "Verschoben"),
                    ("angehalten", "Angehalten"),
                    ("faellig", "Fällig"),
                    ("zugestellt", "Zugestellt"),
                    ("bestaetigt", "Erledigt"),
                    ("abgesagt", "Abgesagt"),
                    ("verfallen", "Nicht eingetreten"),
                ],
            ),
            _choice(
                "trigger",
                "Art",
                [("zeit", "Zu einem Zeitpunkt"), ("anlass", "Bei Eingang im Archiv")],
            ),
            {
                "key": "delivered_at",
                "type": "datetime",
                "max_days": 3660,
                "editable": False,
                "title": {"de": "Zugestellt am"},
            },
            _choice("channel", "Kanal", [("chat", "Chat"), ("mail", "Mail")]),
            {"key": "late", "type": "boolean", "editable": False, "title": {"de": "Verspätet"}},
        ]
    },
    "operations": ["create", "update", "delete", "end", "renew"],
    "empty_hint": {
        "de": "Sie haben keine Erinnerungen geplant. Legen Sie hier eine an.",
        "en": "You have no reminders planned. Create one here.",
    },
}


def local(days: int, hour: int, minute: int = 0) -> dt.datetime:
    """A wall-clock time `days` from today in Berlin."""
    today = dt.datetime.now(ZONE).date() + dt.timedelta(days=days)
    return dt.datetime(today.year, today.month, today.day, hour, minute, tzinfo=ZONE)


def next_monday() -> dt.datetime:
    today = dt.datetime.now(ZONE).date()
    return local(7 - today.weekday(), 9)


def at(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M")


def shown(moment: dt.datetime, kind: str = "reminder") -> str:
    """The moment as the kit writes it for a German reader (pattern 9)."""
    m = format_moment(moment, kind=kind, lang="de", time_zone=TZ)
    head = f"{m.weekday}{m.weekday_separator}" if m.weekday else ""
    return f"{head}{m.date}{m.date_time_separator}{m.time}"


TOMORROW_9 = local(1, 9)
MONDAY_9 = next_monday()


def annas() -> list[Reminder]:
    return [
        Reminder("r1", "An die Rechnung denken", at(TOMORROW_9)),
        Reminder(
            "r2",
            "Wochenbericht schreiben",
            at(MONDAY_9),
            repeat={"form": "weekly", "weekdays": ["mo"]},
        ),
        Reminder(
            "r3",
            "Vertrag prüfen",
            at(local(-1, 8)),
            status="zugestellt",
            delivered_at=at(local(-1, 8, 4)),
            channel="mail",
            late=True,
        ),
        Reminder("r4", "Blumen gießen", at(local(-2, 18)), status="abgesagt"),
        Reminder("r5", "Rechnung von Y prüfen", at(local(5, 9)), trigger="anlass"),
    ]


def _declaration() -> dict[str, Any]:
    raw = declaration()
    raw["module"] = MODULE
    raw["exposes"] = "assist.me"
    raw["title"] = {"de": "Assistant", "en": "Assistant"}
    raw["groups"] = [json.loads(json.dumps(REMINDERS_GROUP))]
    raw["data"] = {
        "summary": f"{BASE}/data/summary",
        "export": f"{BASE}/data/export",
        "erasure": "none",
    }
    return raw


def connect(world: World) -> RemindersModule:
    """The assistant's reminders as the only module of the area."""
    module = RemindersModule(world.idp, AUDIENCE)
    world.net.add("assist-me", module.app())
    path = world.config_dir / "personal-settings" / "registry.yaml"
    path.write_text(json.dumps({"modules": [_declaration()]}), encoding="utf-8")
    doc = catalog_doc(me_entry("assist.me", f"http://assist-me:8080{BASE}", AUDIENCE))
    (world.config_dir / "platform").mkdir()
    (world.config_dir / "platform" / "services.json").write_text(json.dumps(doc), "utf-8")
    return module


@pytest.fixture
def reminders(world: World) -> RemindersModule:
    module = connect(world)
    module.reminders[ANNA] = annas()
    module.reminders[BEN] = [Reminder("b1", "Ben ruft die Werkstatt an", at(TOMORROW_9))]
    return module


def _client(world: World, username: str) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, username)
        yield c


@pytest.fixture
def anna(world: World, reminders: RemindersModule) -> Iterator[TestClient]:
    yield from _client(world, "anna")


@pytest.fixture
def ben(world: World, reminders: RemindersModule) -> Iterator[TestClient]:
    yield from _client(world, "ben")


def one(doc: Tag, selector: str) -> Tag:
    found = doc.select_one(selector)
    assert found is not None, selector
    return found


def flat(node: Tag) -> str:
    return " ".join(node.get_text().split())


def groups(page: str) -> dict[str, list[str]]:
    """The reminders of each group of the page, in order."""
    doc = BeautifulSoup(page, "html.parser")
    return {
        str(s["data-group"]): [str(li["data-reminder"]) for li in s.select("[data-reminder]")]
        for s in doc.select("main [data-group]")
    }


def card(page: str, rid: str) -> Tag:
    return one(BeautifulSoup(page, "html.parser"), f'main [data-reminder="{rid}"]')


def lines(page: str, rid: str) -> list[str]:
    return [flat(li) for li in card(page, rid).select("[data-line]")]


def change(client: TestClient, rid: str, **data: str) -> Any:
    page = client.get(f"/reminders/{rid}?edit=1")
    assert page.status_code == 200, page.text
    form = {
        "csrf_token": hidden(page.text, "csrf_token"),
        "_etag": hidden(page.text, "_etag"),
        "_idempotency": hidden(page.text, "_idempotency"),
        "text": hidden_text(page.text),
        "when": "custom",
        "date": "",
        "time": "",
        "repeat": "none",
        **data,
    }
    return client.post(f"/reminders/{rid}", data=form)


def hidden_text(page: str) -> str:
    return one(BeautifulSoup(page, "html.parser"), "textarea[name=text]").get_text()


def create(client: TestClient, **data: Any) -> Any:
    page = client.get("/reminders/new")
    assert page.status_code == 200, page.text
    form = {
        "csrf_token": hidden(page.text, "csrf_token"),
        "_idempotency": hidden(page.text, "_idempotency"),
        "when": "custom",
        "repeat": "none",
        "_step": "save",
        **data,
    }
    return client.post("/reminders/new", data=form)


def act(client: TestClient, rid: str, action: str) -> Any:
    page = client.get(f"/reminders/{rid}")
    form = card(page.text, rid).select_one(f'form[action="/reminders/{rid}/{action}"]')
    assert form is not None, action
    data = {str(i["name"]): str(i.get("value", "")) for i in form.select("input[name]")}
    return client.post(f"/reminders/{rid}/{action}", data=data)


# -- ME-06: the list -------------------------------------------------------------------


@pytest.mark.concept("ME-06-A1", "MF-15", "Ä-31")
def test_the_list_shows_text_next_time_with_weekday_repetition_and_state(
    anna: TestClient,
) -> None:
    r = anna.get("/reminders")
    assert r.status_code == 200
    # Content of the person: never cached (contract `content: true`).
    assert r.headers["cache-control"] == "no-store"
    assert groups(r.text) == {"planned": ["r1", "r2", "r5"], "waiting": ["r3"], "closed": ["r4"]}
    doc = BeautifulSoup(r.text, "html.parser")
    assert flat(one(doc, "h1")) == "Erinnerungen"
    titles = [flat(h) for h in doc.select("main [data-group] h2, main [data-group] summary")]
    assert titles == ["Geplant", "Wartet auf Ihre Bestätigung", "Erledigt oder abgesagt"]
    assert "An die Rechnung denken" in flat(card(r.text, "r1"))
    assert f"Kommt am {shown(TOMORROW_9)}" in lines(r.text, "r1")
    assert lines(r.text, "r2")[:2] == [f"Kommt am {shown(MONDAY_9)}", "Jeden Montag"]
    # Pattern 9: the weekday is its own element before the time element.
    when = card(r.text, "r2").select_one("[data-pk-weekday] + time")
    assert when is not None and when["datetime"] == MONDAY_9.isoformat()
    # Each planned card offers change and cancel, nothing else.
    actions = [flat(a) for a in card(r.text, "r1").select(".pk-actions a, .pk-actions button")]
    assert [a.split(":")[0] for a in actions] == ["Ändern", "Absagen"]
    assert one(doc, 'a[href="/reminders/new"]')


@pytest.mark.concept("ME-06-A5", "MF-15", "UXA-P12")
def test_a_delivered_reminder_waits_with_time_channel_and_late_sentence(anna: TestClient) -> None:
    page = anna.get("/reminders").text
    shown_lines = lines(page, "r3")
    assert f"Zugestellt am {shown(local(-1, 8, 4))} über Mail" in shown_lines
    assert f"Verspätet zugestellt; fällig war {shown(local(-1, 8), 'log')}." in shown_lines
    actions = [flat(b) for b in card(page, "r3").select(".pk-actions button")]
    assert [a.split(":")[0] for a in actions] == ["Erledigt", "In einer Stunde erneut"]
    # Done or cancelled is folded away; a cancelled one can be restored.
    closed = one(BeautifulSoup(page, "html.parser"), 'main details[data-group="closed"]')
    assert not closed.has_attr("open")
    assert "Abgesagt." in lines(page, "r4")
    assert [flat(b).split(":")[0] for b in card(page, "r4").select(".pk-actions button")] == [
        "Wiederherstellen"
    ]


@pytest.mark.concept("ME-06-A4")
def test_a_reminder_on_arrival_shows_its_occasion_instead_of_a_time(anna: TestClient) -> None:
    page = anna.get("/reminders").text
    shown_lines = lines(page, "r5")
    assert "Bei Eingang im Archiv" in shown_lines
    assert "Geprüft wird etwa alle 5 Minuten." in shown_lines
    assert not any(line.startswith("Kommt am") for line in shown_lines)
    actions = [flat(a).split(":")[0] for a in card(page, "r5").select(".pk-actions a")]
    assert actions == ["Absagen"]


@pytest.mark.concept("ME-06-A7", "MF-15")
def test_a_held_reminder_warns_and_leads_to_the_authorisations(
    anna: TestClient, reminders: RemindersModule
) -> None:
    reminders.reminders[ANNA][4].status = "angehalten"
    page = anna.get("/reminders").text
    held = card(page, "r5")
    assert "Angehalten, weil die Vollmacht fehlt." in lines(page, "r5")
    assert held.select_one('[data-pk-tone="warning"]') is not None
    links = [(flat(a).split(":")[0], a["href"]) for a in held.select(".pk-actions a")]
    assert links == [("Vollmacht erneuern", "/delegations"), ("Absagen", "/reminders/r5/cancel")]


@pytest.mark.concept("MF-15")
def test_an_unknown_state_is_planned_with_a_hint_and_logged(
    anna: TestClient, reminders: RemindersModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    reminders.reminders[ANNA][0].status = "neu_erfunden"
    page = anna.get("/reminders").text
    assert "r1" in groups(page)["planned"]
    assert "Zustand unbekannt. Öffnen Sie die Erinnerung in Assistant." in lines(page, "r1")
    assert not card(page, "r1").select(".pk-actions a, .pk-actions button")
    assert any("me.unknown_state" in r.getMessage() for r in caplog.records)
    assert_values_absent_in_text(caplog.text, ("Rechnung",), what="log")


@pytest.mark.concept("MF-15", "UXA-S08")
def test_no_reminders_shows_the_modules_hint_and_the_way_to_create_one(
    anna: TestClient, reminders: RemindersModule
) -> None:
    reminders.reminders[ANNA] = []
    r = anna.get("/reminders")
    assert r.status_code == 200
    assert "Sie haben keine Erinnerungen geplant. Legen Sie hier eine an." in r.text
    assert 'href="/reminders/new"' in r.text


@pytest.mark.concept("MF-15", "UXA-S07")
def test_the_address_of_a_reminder_puts_it_first_with_the_focus(anna: TestClient) -> None:
    r = anna.get("/reminders/r4")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    focused = one(doc, 'main [data-reminder="r4"]')
    assert focused["tabindex"] == "-1" and focused.has_attr("autofocus")
    # Its group is unfolded.
    assert one(doc, 'main details[data-group="closed"]').has_attr("open")


@pytest.mark.concept("ME-32", "MF-15")
def test_a_foreign_or_deleted_reminder_answers_alike(
    ben: TestClient, reminders: RemindersModule
) -> None:
    foreign, unknown = ben.get("/reminders/r1"), ben.get("/reminders/r999")
    assert foreign.status_code == unknown.status_code == 404
    for r in (foreign, unknown):
        assert "Diese Erinnerung gibt es nicht mehr." in r.text
        assert 'href="/reminders"' in r.text
        assert "Rechnung" not in r.text
    for path in ("/reminders/r1?edit=1", "/reminders/r1/cancel", "/reminders/x..y"):
        assert ben.get(path).status_code == 404, path
    token = csrf(ben, "/reminders")
    cancel = {"csrf_token": token, "_confirmed": "yes"}
    assert ben.post("/reminders/r1/cancel", data=cancel).status_code == 404  # noqa: PLR2004
    for action in ("done", "snooze", "restore"):
        data = {"csrf_token": token, "_etag": '"x"'}
        assert ben.post(f"/reminders/r1/{action}", data=data).status_code == 404  # noqa: PLR2004
    assert reminders.writes() == []
    assert {s[2] for s in reminders.seen} == {BEN}


@pytest.mark.concept("MF-15")
def test_navigation_leads_to_the_reminders_page(anna: TestClient) -> None:
    assert 'href="/reminders"' in anna.get("/").text
    # The generic page of the group leads to the reminders page: there is one list only.
    r = anna.get(f"/m/{MODULE}/{GROUP}")
    assert (r.status_code, r.headers["location"]) == (303, "/reminders")
    for path in (f"/m/{MODULE}/{GROUP}/items", f"/m/{MODULE}/{GROUP}/items/r1/end"):
        assert anna.post(path, data={"csrf_token": csrf(anna, "/reminders")}).status_code == 404


@pytest.mark.concept("MF-15")
def test_an_unreachable_module_is_named_and_nothing_is_shown(
    world: World, anna: TestClient
) -> None:
    world.net.down.add("assist-me")
    r = anna.get("/reminders")
    assert r.status_code == 503  # noqa: PLR2004
    assert 'role="alert"' in r.text or "data-pk-tone" in r.text
    assert groups(r.text) == {}


def test_without_a_reminders_module_the_page_says_so(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/reminders")
    assert r.status_code == 200
    assert "Kein angebundenes Modul führt Erinnerungen für Sie." in r.text
    assert client.get("/reminders/new").status_code == 404


# -- ME-06-A2: change ------------------------------------------------------------------


@pytest.mark.concept("ME-06-A2", "MF-21")
def test_a_new_time_is_what_the_assistant_delivers(
    anna: TestClient, reminders: RemindersModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    later = local(3, 14, 30)
    r = change(anna, "r1", date=later.date().isoformat(), time="14:30")
    assert (r.status_code, r.headers["location"]) == (303, "/reminders/r1")
    # The assistant's due service now holds the new time only (ASS-18-A2).
    assert ("An die Rechnung denken", at(later)) in reminders.upcoming(ANNA)
    assert ("An die Rechnung denken", at(TOMORROW_9)) not in reminders.upcoming(ANNA)
    page = anna.get("/reminders/r1").text
    assert f"Geändert. Sie kommt jetzt am {shown(later)}." in " ".join(page.split()) or (
        f"Geändert. Sie kommt jetzt am {shown(later)}." in flat(BeautifulSoup(page, "html.parser"))
    )
    assert f"Kommt am {shown(later)}" in lines(page, "r1")
    # The write carried the page's version, one key and the reminder's zone.
    (write,) = reminders.writes()
    method, path, sub, headers, body = write
    assert (method, path, sub) == ("POST", f"{BASE}/{GROUP}/items/r1/update", ANNA)
    assert json.loads(body) == {
        "text": "An die Rechnung denken",
        "due": {"at": at(later), "tz": TZ},
        "repeat": {"form": "none"},
    }
    assert headers["if-match"] and headers["idempotency-key"]
    (logged,) = reminders.journal
    assert logged["action"] == "reminder.changed"
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "me.update"]
    assert len(rows) == 1 and rows[0]["result"] == "allowed"
    assert rows[0]["correlation_id"] == logged["correlation_id"]
    assert_values_absent_in_text(caplog.text, ("Rechnung",), what="log")
    for row in audit_rows(caplog):
        assert_values_absent(row, ("Rechnung",))


@pytest.mark.concept("ME-06-A2")
def test_the_edit_form_holds_the_current_values(anna: TestClient) -> None:
    doc = BeautifulSoup(anna.get("/reminders/r2?edit=1").text, "html.parser")
    assert one(doc, "textarea[name=text]").get_text() == "Wochenbericht schreiben"
    assert one(doc, "input[name=date]")["value"] == MONDAY_9.date().isoformat()
    assert one(doc, "input[name=time]")["value"] == "09:00"
    assert one(doc, "input[name=repeat][value=weekly]").has_attr("checked")
    assert one(doc, "input[name=weekdays][value=mo]").has_attr("checked")
    # Only what the module allows: a delivered or an arrival reminder is not changed here.
    assert anna.get("/reminders/r3?edit=1").status_code == 404
    assert anna.get("/reminders/r5?edit=1").status_code == 404


@pytest.mark.concept("ME-06-A2")
def test_a_time_in_the_past_is_refused_before_the_module(
    anna: TestClient, reminders: RemindersModule
) -> None:
    r = change(anna, "r1", date=local(-1, 9).date().isoformat(), time="09:00")
    assert r.status_code == 422  # noqa: PLR2004
    assert "Bitte wählen Sie einen Zeitpunkt in der Zukunft." in r.text
    assert reminders.writes() == []


@pytest.mark.concept("ME-06-A2")
def test_a_change_of_a_reminder_changed_meanwhile_writes_nothing(
    anna: TestClient, reminders: RemindersModule
) -> None:
    page = anna.get("/reminders/r1?edit=1").text
    reminders.reminders[ANNA][0].version += 1
    form = {
        "csrf_token": hidden(page, "csrf_token"),
        "_etag": hidden(page, "_etag"),
        "_idempotency": hidden(page, "_idempotency"),
        "text": "Neu",
        "when": "tomorrow_9",
        "repeat": "none",
    }
    r = anna.post("/reminders/r1", data=form)
    assert r.status_code == 409  # noqa: PLR2004
    assert "inzwischen an anderer Stelle geändert" in r.text
    assert reminders.reminders[ANNA][0].text == "An die Rechnung denken"


@pytest.mark.concept("ME-06-A3", "MF-10")
def test_a_reminder_changed_after_its_dialog_was_shown_is_not_cancelled(
    anna: TestClient, reminders: RemindersModule
) -> None:
    dialog = anna.get("/reminders/r2/cancel").text
    form = {name: hidden(dialog, name) for name in ("csrf_token", "_etag")}
    (r2,) = [r for r in reminders.reminders[ANNA] if r.id == "r2"]
    r2.text, r2.version = "Etwas ganz anderes", r2.version + 1
    r = anna.post("/reminders/r2/cancel", data={**form, "_confirmed": "yes"})
    assert r.status_code == 409  # noqa: PLR2004
    assert "inzwischen an anderer Stelle geändert" in r.text
    assert "r2" in groups(anna.get("/reminders").text)["planned"]


def test_a_reminder_whose_version_is_none_is_called_off_without_one(
    anna: TestClient, reminders: RemindersModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RemindersModule, "_tag", lambda *_: "ohne Anführung é")
    dialog = anna.get("/reminders/r2/cancel").text
    assert 'name="_etag"' not in dialog
    form = {"csrf_token": hidden(dialog, "csrf_token"), "_confirmed": "yes"}
    for version in ({}, {"_etag": '"from-the-form"'}, {"_etag": "é"}):
        r = anna.post("/reminders/r2/cancel", data={**form, **version})
        assert r.status_code not in (303, 500)
        assert "if-match" not in reminders.writes()[-1][3]


# -- ME-06-A3: cancel, restore, done, snooze -------------------------------------------


@pytest.mark.concept("ME-06-A3", "MF-10")
def test_cancelling_asks_first_and_names_every_future_date(
    anna: TestClient, reminders: RemindersModule
) -> None:
    r = anna.get("/reminders/r2/cancel")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    assert flat(one(doc, "#confirm-text")) == (
        "„Wochenbericht schreiben“ wird abgesagt. Alle künftigen Termine werden abgesagt."
    )
    assert one(doc, '[data-pk-confirm="object"]').get_text() == "Wochenbericht schreiben"
    assert one(doc, "dialog button[autofocus]").get_text().strip() == "Abbrechen"
    # Without the dialog's confirmation nothing is sent.
    token = csrf(anna, "/reminders")
    sent = anna.post("/reminders/r2/cancel", data={"csrf_token": token})
    assert (sent.status_code, sent.headers["location"]) == (303, "/reminders/r2/cancel")
    assert reminders.writes() == []


@pytest.mark.concept("ME-06-A3", "ASS-18-A3")
def test_a_cancelled_reminder_leaves_planned_and_is_not_delivered(
    anna: TestClient, reminders: RemindersModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    dialog = anna.get("/reminders/r2/cancel").text
    form = {name: hidden(dialog, name) for name in ("csrf_token", "_etag")}
    r = anna.post("/reminders/r2/cancel", data={**form, "_confirmed": "yes"})
    assert (r.status_code, r.headers["location"]) == (303, "/reminders")
    page = anna.get("/reminders").text
    assert "r2" not in groups(page)["planned"]
    assert "r2" in groups(page)["closed"]
    assert "Abgesagt." in flat(BeautifulSoup(page, "html.parser"))
    assert "Wochenbericht schreiben" not in [t for t, _ in reminders.upcoming(ANNA)]
    (write,) = reminders.writes()
    assert write[1] == f"{BASE}/{GROUP}/items/r2/end"
    assert write[4] in (b"", b"{}")
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "me.end"]
    assert len(rows) == 1 and rows[0]["result"] == "allowed"


@pytest.mark.concept("ME-06-A3")
def test_restoring_brings_a_cancelled_reminder_back_to_planned(
    anna: TestClient, reminders: RemindersModule
) -> None:
    r = act(anna, "r4", "restore")
    assert r.status_code == 303  # noqa: PLR2004
    assert "r4" in groups(anna.get("/reminders").text)["planned"]
    assert reminders.writes()[0][1] == f"{BASE}/{GROUP}/items/r4/renew"


@pytest.mark.concept("ME-06-A5", "ASS-18-A4")
def test_a_delivered_reminder_is_done_or_comes_again_in_an_hour(
    anna: TestClient, reminders: RemindersModule
) -> None:
    assert act(anna, "r3", "snooze").status_code == 303  # noqa: PLR2004
    assert reminders.reminders[ANNA][2].status == "verschoben"
    assert "r3" in groups(anna.get("/reminders").text)["planned"]
    reminders.reminders[ANNA][2].status = "zugestellt"
    assert act(anna, "r3", "done").status_code == 303  # noqa: PLR2004
    assert reminders.reminders[ANNA][2].status == "bestaetigt"
    page = anna.get("/reminders").text
    assert "r3" in groups(page)["closed"]
    assert "Erledigt." in lines(page, "r3")
    ops = [w[1].rsplit("/", 1)[1] for w in reminders.writes()]
    assert ops == ["renew", "end"]


@pytest.mark.concept("ME-06-A3")
def test_an_action_the_state_does_not_allow_is_not_sent(
    anna: TestClient, reminders: RemindersModule
) -> None:
    token = csrf(anna, "/reminders")
    page = anna.get("/reminders").text
    etag = card(page, "r3").select_one("input[name=_etag]")
    assert etag is not None
    data = {"csrf_token": token, "_etag": str(etag["value"])}
    # Planned reminders are neither done nor snoozed; a delivered one is not restored.
    for rid, action in (("r1", "done"), ("r1", "snooze"), ("r3", "restore")):
        assert anna.post(f"/reminders/{rid}/{action}", data=data).status_code == 404
    assert anna.get("/reminders/r4/cancel").status_code == 404
    assert reminders.writes() == []


# -- ME-48, ASS-47: create without the model ------------------------------------------


@pytest.mark.concept("ME-48-A1", "ASS-47-A2", "EW-02")
def test_a_reminder_is_created_without_the_model_and_kept_by_the_assistant(
    anna: TestClient, reminders: RemindersModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    when = local(2, 7, 45)
    r = create(anna, text="Müll rausbringen", date=when.date().isoformat(), time="07:45")
    assert r.status_code == 303, r.text
    rid = r.headers["location"].rsplit("/", 1)[1]
    page = anna.get(r.headers["location"]).text
    assert f"Angelegt. Sie kommt am {shown(when)}." in flat(BeautifulSoup(page, "html.parser"))
    assert rid in groups(page)["planned"]
    assert f"Kommt am {shown(when)}" in lines(page, rid)
    # The assistant delivers it like one made in the conversation.
    assert ("Müll rausbringen", at(when)) in reminders.upcoming(ANNA)
    (write,) = reminders.writes()
    method, path, sub, headers, body = write
    assert (method, path, sub) == ("POST", f"{BASE}/{GROUP}/items", ANNA)
    assert json.loads(body) == {
        "text": "Müll rausbringen",
        "due": {"at": at(when), "tz": TZ},
        "repeat": {"form": "none"},
    }
    assert headers["idempotency-key"]
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "me.create"]
    assert len(rows) == 1 and rows[0]["result"] == "allowed"
    assert_values_absent_in_text(caplog.text, ("Müll",), what="log")
    for row in audit_rows(caplog):
        assert_values_absent(row, ("Müll",))


@pytest.mark.concept("ME-48-A1", "EW-02")
def test_checking_names_the_weekday_and_writes_nothing(
    anna: TestClient, reminders: RemindersModule
) -> None:
    r = create(anna, text="Zahnarzt anrufen", when="next_monday_9", _step="check")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    assert flat(one(doc, "[data-when-sentence]")) == f"Das ist {shown(MONDAY_9)}."
    # The typed values stay in the form; nothing reached the module.
    assert one(doc, "textarea[name=text]").get_text() == "Zahnarzt anrufen"
    assert one(doc, "input[name=date]")["value"] == MONDAY_9.date().isoformat()
    assert reminders.writes() == []


@pytest.mark.concept("ME-48-A1")
def test_the_quick_choices_and_a_weekly_repetition_are_sent_as_the_contract_says(
    anna: TestClient, reminders: RemindersModule
) -> None:
    form = anna.get("/reminders/new").text
    doc = BeautifulSoup(form, "html.parser")
    quick = [str(i["value"]) for i in doc.select("input[name=when]")]
    assert quick == ["custom", "in_1h", "tomorrow_9", "next_monday_9"]
    assert create(anna, text="Team-Runde", when="tomorrow_9").status_code == 303  # noqa: PLR2004
    r = create(
        anna,
        text="Sport",
        when="next_monday_9",
        repeat="weekly",
        weekdays=["mo", "we"],
    )
    assert r.status_code == 303  # noqa: PLR2004
    bodies = [json.loads(w[4]) for w in reminders.writes()]
    assert bodies[0]["due"] == {"at": at(TOMORROW_9), "tz": TZ}
    assert bodies[1]["due"] == {"at": at(MONDAY_9), "tz": TZ}
    assert bodies[1]["repeat"] == {"form": "weekly", "weekdays": ["mo", "we"]}
    assert "Jeden Montag und Mittwoch" in flat(
        BeautifulSoup(anna.get("/reminders").text, "html.parser")
    )


@pytest.mark.concept("ME-48-A1")
@pytest.mark.parametrize(
    ("data", "message"),
    [
        (
            {"text": "", "when": "tomorrow_9"},
            "Bitte geben Sie ein, woran Assistant Sie erinnern soll.",
        ),
        ({"text": "x" * 501, "when": "tomorrow_9"}, "Höchstens 500 Zeichen."),
        ({"text": "Ok", "date": "", "time": ""}, "Bitte wählen Sie einen Zeitpunkt."),
        (
            {"text": "Ok", "date": "2020-01-01", "time": "09:00"},
            "Bitte wählen Sie einen Zeitpunkt in der Zukunft.",
        ),
        (
            {"text": "Ok", "date": "31.12.2026", "time": "9 Uhr"},
            "Bitte wählen Sie einen Zeitpunkt.",
        ),
        (
            {"text": "Ok", "when": "tomorrow_9", "repeat": "weekly"},
            "Bitte wählen Sie mindestens einen Wochentag.",
        ),
        (
            {"text": "Ok", "when": "tomorrow_9", "repeat": "monthly", "month_day": "32"},
            "Bitte wählen Sie einen Tag von 1 bis 31.",
        ),
    ],
)
def test_a_new_reminder_is_checked_before_it_reaches_the_module(
    anna: TestClient, reminders: RemindersModule, data: dict[str, str], message: str
) -> None:
    r = create(anna, **data)
    assert r.status_code == 422  # noqa: PLR2004
    assert message in flat(BeautifulSoup(r.text, "html.parser"))
    assert reminders.writes() == []


@pytest.mark.concept("ME-48-A1")
def test_unknown_or_repeated_form_fields_are_refused(
    anna: TestClient, reminders: RemindersModule
) -> None:
    assert create(anna, text="Ok", when="tomorrow_9", extra="1").status_code == 400  # noqa: PLR2004
    assert create(anna, text=["a", "b"], when="tomorrow_9").status_code == 400  # noqa: PLR2004
    assert create(anna, text="Ok", when="soon").status_code == 400  # noqa: PLR2004
    assert reminders.writes() == []


@pytest.mark.concept("MF-10")
def test_reminder_writes_need_the_form_token(anna: TestClient, reminders: RemindersModule) -> None:
    for path in (
        "/reminders/new",
        "/reminders/r1",
        "/reminders/r1/cancel",
        "/reminders/r3/done",
        "/reminders/r3/snooze",
        "/reminders/r4/restore",
    ):
        r = anna.post(path, data={"csrf_token": "wrong", "_confirmed": "yes"})
        assert r.status_code == 403, path  # noqa: PLR2004
    assert reminders.writes() == []
