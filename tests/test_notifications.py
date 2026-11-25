"""The page "Benachrichtigungen" (`/notifications`, MF-12, ME-07, PLT-84 in the wording of Ä-13).

Preferred channel, fallback channel, fallback delay, quiet hours and time zone
are one setting of the core service `prefs`; the area reads and writes them
with the person's token of the audience `papaia-prefs`, checks the form first
and leaves one `papaia.audit/1` row per write. Runs against the stand-in of
`prefs` (tests/standins/prefs.py), which applies the store's own rules.
"""

from __future__ import annotations

import datetime as dt
import html
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from value_checks import assert_values_absent

from app.core import notifications, states
from conftest import FrozenClock, World, audit_rows, csrf, hidden, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
PAGE = "/notifications"

# PLT-84-A1 in the wording of change Ä-13.
ANNA_NOTIFICATIONS: dict[str, Any] = {
    "preferred_channel": "mail",
    "fallback_channel": "chat_window",
    "fallback_after": 10,
    "quiet_hours": {
        "enabled": True,
        "start": "20:00",
        "end": "07:00",
        "days": ["mo", "di", "mi", "do", "fr"],
    },
    "time_zone": "Europe/Berlin",
}


def form(client: TestClient, **change: Any) -> dict[str, Any]:
    """The form as a browser sends it for Anna's values of PLT-84-A1, with `change`."""
    page = client.get(PAGE).text
    data: dict[str, Any] = {
        "csrf_token": hidden(page, "csrf_token"),
        "_etag": hidden(page, "_etag"),
        "_action": "save",
        "preferred_channel": "mail",
        "fallback_channel": "chat_window",
        "fallback_after": "10",
        "quiet_hours.enabled": "on",
        "quiet_hours.start": "20:00",
        "quiet_hours.end": "07:00",
        "quiet_hours.days": ["mo", "di", "mi", "do", "fr"],
        "time_zone": "Europe/Berlin",
    }
    for key, value in change.items():
        name = key.replace("__", ".")
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    return data


def puts(world: World) -> int:
    return len(world.prefs.writes)


# -- page and defaults (ME-07-A1) -----------------------------------------------------


@pytest.mark.concept("MF-12", "ME-07-A1")
def test_the_page_shows_one_group_with_the_five_fields(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get(PAGE)
    assert r.status_code == 200
    page = html.unescape(r.text)
    assert "<h1>Benachrichtigungen</h1>" in page
    assert (
        "Wie und wann Erinnerungen und Hinweise aller Module Sie erreichen. Aufforderungen zum "
        "Handeln in Flow erscheinen zusätzlich immer unter ‚Meine Aufgaben‘."
    ) in page
    for name in (
        "preferred_channel",
        "fallback_channel",
        "fallback_after",
        "quiet_hours.enabled",
        "quiet_hours.start",
        "quiet_hours.end",
        "quiet_hours.days",
        "time_zone",
    ):
        assert f'name="{name}"' in page, name
    assert (
        page.count("<form")
        - page.count('action="/_kit/')
        - page.count('action="/auth/')
        - page.count('action="/language"')
        == 1
    ), "one group, one save"
    # The stored defaults: preferred mail, fallback the other channel, 10 minutes,
    # quiet hours off from 20:00 to 07:00 on all days, the installation's zone.
    assert 'id="preferred_channel-mail" name="preferred_channel" value="mail" checked' in page
    assert 'value="chat_window" checked' in page
    assert '<option value="10" selected>' in page
    assert 'value="20:00"' in page and 'value="07:00"' in page
    assert '<option value="Europe/Berlin" selected>Berlin (Mitteleuropäische Zeit)</option>' in page
    assert "Gespräch mit Assistant" in page and "Kein Ausweichkanal" in page
    assert "Gilt für alle Zeiten in allen Modulen." in page
    assert hidden(r.text, "_etag") == '"e-0"'


def test_the_page_needs_a_session(client: TestClient) -> None:
    r = client.get(PAGE)
    assert r.status_code == 303
    assert r.headers["location"] == "/auth/login?next=/notifications"


def test_the_navigation_lists_the_page_under_settings(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/").text
    assert '<a href="/notifications"' in page


def test_the_page_reads_in_english(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/_kit/language", data={"pk_csrf": csrf(client), "language": "en"})
    assert r.status_code == 303
    page = html.unescape(client.get(PAGE).text)
    assert "<h1>Notifications</h1>" in page
    assert "Conversation with Assistant" in page
    assert '<option value="Europe/Berlin" selected>Berlin (Central European Time)</option>' in page


# -- PLT-84-A1: values stored exactly ---------------------------------------------------


@pytest.mark.concept("PLT-84-A1", "ME-07-A1", "MF-12")
def test_values_are_stored_exactly(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post(PAGE, data=form(client))
    assert r.status_code == 303, r.text
    assert r.headers["location"] == PAGE
    stored = world.prefs.records[ANNA]
    assert {name: stored[name] for name in ANNA_NOTIFICATIONS} == ANNA_NOTIFICATIONS
    # Nothing beyond the five fields was sent; language and appearance stay untouched.
    sub, if_match, body, _cid = world.prefs.writes[-1]
    assert sub == ANNA and if_match == '"e-0"'
    assert body == ANNA_NOTIFICATIONS
    assert stored["locale"] == "browser" and stored["appearance"] == "system"
    page = html.unescape(client.get(PAGE).text)
    assert "Gespeichert. Gilt in allen Modulen spätestens in 5 Minuten." in page
    assert states.pattern("de", "undo") in page
    assert '<option value="10" selected>' in page
    assert 'name="quiet_hours.days" value="sa"' in page
    assert 'name="quiet_hours.days" value="sa" checked' not in page


@pytest.mark.concept("PLT-84-A1", "MF-43")
def test_a_write_leaves_one_audit_row_without_values(
    client: TestClient,
    world: World,
    caplog: pytest.LogCaptureFixture,
    frozen_audit_time: FrozenClock,
) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client)
    caplog.clear()
    with caplog.at_level("INFO", logger="papaia.audit"):
        client.post(PAGE, data=data)
    rows = [r for r in audit_rows(caplog) if r.get("catalog_id") == "prefs"]
    assert len(rows) == 1
    row = rows[0]
    assert (row["operation"], row["effect"], row["result"]) == ("me.write", "write", "allowed")
    assert row["sub"] == ANNA and row["role"] == "caller"
    assert row["correlation_id"] == world.prefs.writes[-1][3]
    assert row["time"].startswith(
        dt.datetime.fromtimestamp(frozen_audit_time(), dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.")
    )
    assert_values_absent(row, ("Europe/Berlin", "chat_window", "20:00", "07:00"))


def test_quiet_hours_off_keep_their_times_and_days(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post(
        PAGE,
        data=form(client, quiet_hours__enabled=None, quiet_hours__days=[], fallback_channel="none"),
    )
    assert r.status_code == 303, r.text
    stored = world.prefs.records[ANNA]
    assert stored["quiet_hours"] == {"enabled": False, "start": "20:00", "end": "07:00", "days": []}
    assert stored["fallback_channel"] == "none"


# -- checks before the write (MF-12 "Prüfungen") ---------------------------------------


@pytest.mark.concept("MF-12")
@pytest.mark.parametrize(
    ("change", "text"),
    [
        (
            {"fallback_channel": "mail"},
            "Wählen Sie einen anderen Kanal als den Vorzugskanal oder ‚Kein Ausweichkanal‘.",
        ),
        ({"quiet_hours__days": []}, "Wählen Sie mindestens einen Tag."),
        ({"quiet_hours__end": "20:00"}, "Beginn und Ende dürfen nicht gleich sein."),
    ],
)
def test_the_form_is_checked_before_anything_is_sent(
    client: TestClient, world: World, change: dict[str, Any], text: str
) -> None:
    sign_in(client, world.idp, "anna")
    before = puts(world)
    r = client.post(PAGE, data=form(client, **change))
    assert r.status_code == 422
    assert text in html.unescape(r.text)
    assert 'aria-invalid="true"' in r.text
    assert 'role="alert"' in r.text
    assert puts(world) == before


@pytest.mark.parametrize(
    "change",
    [
        {"preferred_channel": "webhook"},
        {"fallback_after": "7"},
        {"fallback_after": "ten"},
        {"quiet_hours__start": "25:00"},
        {"quiet_hours__days": ["mo", "xx"]},
        {"quiet_hours__days": ["mo", "mo"]},
        {"time_zone": "Mars/Olympus"},
        {"time_zone": "x" * 200},
        {"preferred_channel": None},
    ],
)
def test_invalid_values_are_refused_per_field(
    client: TestClient, world: World, change: dict[str, Any]
) -> None:
    sign_in(client, world.idp, "anna")
    before = puts(world)
    r = client.post(PAGE, data=form(client, **change))
    assert r.status_code == 422
    assert 'aria-invalid="true"' in r.text
    assert puts(world) == before


@pytest.mark.parametrize(
    "change",
    [{"locale": "en"}, {"sub": "0f1e2d3c-0000-4000-8000-00000000000b"}, {"time_zone": ["a", "b"]}],
)
def test_unknown_or_repeated_fields_are_refused(
    client: TestClient, world: World, change: dict[str, Any]
) -> None:
    sign_in(client, world.idp, "anna")
    before = puts(world)
    r = client.post(PAGE, data=form(client, **change))
    assert r.status_code == 400
    assert puts(world) == before


def test_a_foreign_etag_is_not_sent_on(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post(PAGE, data=form(client, _etag='"ä"'))
    assert r.status_code == 303, r.text
    assert world.prefs.writes[-1][1] == '"e-0"'


def test_saving_needs_the_form_token(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client)
    data["csrf_token"] = "forged"
    r = client.post(PAGE, data=data)
    assert r.status_code == 403
    assert world.prefs.writes == []


def test_parse_reads_exactly_the_five_fields() -> None:
    values, errors = notifications.parse_form(
        {
            "preferred_channel": ["chat_window"],
            "fallback_channel": ["mail"],
            "fallback_after": ["2"],
            "quiet_hours.start": ["22:30"],
            "quiet_hours.end": ["06:00"],
            "quiet_hours.days": ["sa", "so"],
            "time_zone": ["America/New_York"],
        }
    )
    assert errors == {}
    assert values == {
        "preferred_channel": "chat_window",
        "fallback_channel": "mail",
        "fallback_after": 2,
        "quiet_hours": {"enabled": False, "start": "22:30", "end": "06:00", "days": ["sa", "so"]},
        "time_zone": "America/New_York",
    }


# -- order of the channels (ME-42-A5) -------------------------------------------------


def test_moving_a_channel_up_swaps_the_order_without_saving(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    before = puts(world)
    r = client.post(PAGE, data=form(client, _action="move:chat_window:up"))
    assert r.status_code == 200
    page = html.unescape(r.text)
    assert (
        'id="preferred_channel-chat_window" name="preferred_channel" value="chat_window" checked'
        in page
    )
    assert 'id="fallback_channel-mail" name="fallback_channel" value="mail" checked' in page
    assert "Reihenfolge geändert, noch nicht gespeichert." in page
    assert puts(world) == before


# -- conflicts, refusals and a stopped store (MF-09) ----------------------------------


def test_a_change_elsewhere_in_between_is_a_conflict(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client)
    world.prefs.change_elsewhere(ANNA, {"fallback_after": 30})
    r = client.post(PAGE, data=data)
    assert r.status_code == 409
    page = html.unescape(r.text)
    assert "Diese Einstellungen wurden inzwischen an anderer Stelle geändert." in page
    assert '<option value="30" selected>' in page
    assert world.prefs.records[ANNA]["fallback_after"] == 30  # noqa: PLR2004


def test_a_stopped_store_shows_the_state_and_saves_nothing(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client)
    world.net.down.add("prefs")
    r = client.get(PAGE)
    assert r.status_code == 200
    assert "ist gerade nicht erreichbar" in html.unescape(r.text)
    assert "<fieldset disabled" in r.text
    r = client.post(PAGE, data=data)
    assert r.status_code == 503
    assert world.prefs.writes == []


def test_a_refused_write_names_the_correlation_id(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client)
    world.prefs.fail_next = 429
    r = client.post(PAGE, data=data)
    assert r.status_code == 429
    assert world.prefs.writes[-1][3] in r.text
    assert world.prefs.records[ANNA]["fallback_after"] == 10  # noqa: PLR2004


# -- undo (MF-21) ---------------------------------------------------------------------


@pytest.mark.concept("MF-21")
def test_undo_writes_the_previous_values_back(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    before = dict(world.prefs.records.get(ANNA) or world.prefs.record(ANNA))
    client.post(PAGE, data=form(client))
    page = client.get(PAGE).text
    r = client.post(
        PAGE,
        data={
            "csrf_token": hidden(page, "csrf_token"),
            "_etag": hidden(page, "_etag"),
            "_action": "undo",
        },
    )
    assert r.status_code == 303, r.text
    stored = world.prefs.records[ANNA]
    assert {k: stored[k] for k in ANNA_NOTIFICATIONS} == {k: before[k] for k in ANNA_NOTIFICATIONS}
    assert states.pattern("de", "undone") in html.unescape(client.get(PAGE).text)


def test_undo_after_the_window_writes_nothing(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    client.post(PAGE, data=form(client))
    page = client.get(PAGE).text
    writes = puts(world)
    later = time.time() + states.UNDO_WINDOW_MS / 1000 + 5
    monkeypatch.setattr(states, "now", lambda: later)
    r = client.post(
        PAGE,
        data={
            "csrf_token": hidden(page, "csrf_token"),
            "_etag": hidden(page, "_etag"),
            "_action": "undo",
        },
    )
    assert r.status_code == 409
    assert puts(world) == writes
    assert world.prefs.records[ANNA]["quiet_hours"]["enabled"] is True


# -- ME-07-A7: channels the operator switched off (stand-in operator setting) ----------

OFF_TEXT = "Von der Verwaltung abgeschaltet."


def _radio(page: str, name: str, value: str) -> str:
    start = page.index(f'id="{name}-{value}"')
    return page[page.rindex("<input", 0, start) : page.index(">", start)]


@pytest.mark.concept("ME-07-A7", "MF-40")
def test_a7_a_switched_off_channel_cannot_be_chosen(client: TestClient, world: World) -> None:
    world.prefs.disabled = frozenset({"chat_window"})
    sign_in(client, world.idp, "anna")
    page = html.unescape(client.get(PAGE).text)
    for name in ("preferred_channel", "fallback_channel"):
        assert " disabled" in _radio(page, name, "chat_window"), name
        assert " disabled" not in _radio(page, name, "mail"), name
    assert page.count(OFF_TEXT) == 2  # noqa: PLR2004
    # The preferred channel (mail) is on: no warning at the top.
    assert "ist abgeschaltet" not in page
    assert ("GET channels", ANNA, "papaia-me") in world.prefs.calls


@pytest.mark.concept("ME-07-A7")
def test_a7_a_chosen_channel_that_is_switched_off_shows_the_hint_and_the_effective_channel(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.post(PAGE, data=form(client)).status_code == 303
    # Anna chose mail with the fallback "Gespräch mit Assistant"; then the operator
    # switches mail off.
    world.prefs.disabled = frozenset({"mail"})
    page = html.unescape(client.get(PAGE).text)
    assert (
        "Ihr Vorzugskanal ‚E-Mail‘ ist abgeschaltet. Bis Sie einen anderen wählen, kommen "
        "Nachrichten über Gespräch mit Assistant."
    ) in page
    assert page.index("ist abgeschaltet") < page.index('action="/notifications"')
    assert " disabled" in _radio(page, "preferred_channel", "mail")
    # The stored choice is kept as it is.
    assert world.prefs.records[ANNA]["preferred_channel"] == "mail"


@pytest.mark.concept("ME-07-A7")
def test_a7_without_a_fallback_the_hint_names_my_tasks_and_reminders(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.post(PAGE, data=form(client, fallback_channel="none")).status_code == 303
    world.prefs.disabled = frozenset({"mail"})
    page = html.unescape(client.get(PAGE).text)
    assert (
        "Ihr Vorzugskanal ‚E-Mail‘ ist abgeschaltet. Bis Sie einen anderen wählen, kommen "
        "Nachrichten nur unter ‚Meine Aufgaben‘ und in der Liste ‚Erinnerungen‘."
    ) in page


@pytest.mark.concept("ME-07-A7")
def test_a7_a_form_that_chooses_a_switched_off_channel_is_refused_before_sending(
    client: TestClient, world: World
) -> None:
    world.prefs.set(ANNA, fallback_channel="none")
    world.prefs.disabled = frozenset({"chat_window"})
    sign_in(client, world.idp, "anna")
    # A crafted form: the browser does not send a disabled option.
    r = client.post(PAGE, data=form(client, fallback_channel="chat_window"))
    assert r.status_code == 422
    page = html.unescape(r.text)
    assert "Von der Verwaltung abgeschaltet. Wählen Sie einen anderen Kanal." in page
    assert puts(world) == 0


@pytest.mark.concept("ME-07-A7")
def test_a7_a_switch_between_reading_and_saving_is_refused_by_the_store(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    data = form(client, preferred_channel="chat_window", fallback_channel="mail")

    async def not_yet(_self: object, _session: object) -> frozenset[str]:
        # The area still saw every channel on when it checked the form.
        return frozenset()

    monkeypatch.setattr(notifications.PrefsClient, "disabled", not_yet)
    world.prefs.disabled = frozenset({"mail"})
    r = client.post(PAGE, data=data)
    assert r.status_code == 422
    assert "Von der Verwaltung abgeschaltet. Wählen Sie einen anderen Kanal." in html.unescape(
        r.text
    )
    assert puts(world) == 1
    assert world.prefs.records[ANNA]["fallback_channel"] == "chat_window"


@pytest.mark.concept("ME-07-A7")
def test_a7_leaving_a_switched_off_channel_saves(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    client.post(PAGE, data=form(client))
    world.prefs.disabled = frozenset({"mail"})
    data = form(client, preferred_channel="chat_window", fallback_channel="none")
    assert client.post(PAGE, data=data).status_code == 303
    assert world.prefs.records[ANNA]["preferred_channel"] == "chat_window"
    assert "ist abgeschaltet" not in html.unescape(client.get(PAGE).text)


@pytest.mark.concept("ME-07-A7")
@pytest.mark.parametrize(
    ("off", "missing"), [("mail", "preferred_channel"), ("chat_window", "fallback_channel")]
)
def test_a7_a_stored_switched_off_channel_does_not_block_other_fields(
    client: TestClient, world: World, off: str, missing: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.post(PAGE, data=form(client)).status_code == 303
    world.prefs.disabled = frozenset({off})
    page = html.unescape(client.get(PAGE).text)
    assert " checked" in _radio(page, missing, off)
    assert " disabled" in _radio(page, missing, off)
    # The browser leaves out the disabled (checked) option; only the time zone changes.
    data = form(client, time_zone="Europe/Vienna", **{missing: None})
    assert missing not in data
    r = client.post(PAGE, data=data)
    assert r.status_code == 303, html.unescape(r.text)
    record = world.prefs.records[ANNA]
    assert record["time_zone"] == "Europe/Vienna"
    assert record["preferred_channel"] == "mail"
    assert record["fallback_channel"] == "chat_window"


@pytest.mark.concept("ME-07-A7")
def test_a7_a_missing_channel_is_only_kept_when_its_stored_value_is_switched_off(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.post(PAGE, data=form(client)).status_code == 303
    world.prefs.disabled = frozenset({"chat_window"})
    # Mail is on, so a form without the preferred channel stays incomplete.
    r = client.post(PAGE, data=form(client, preferred_channel=None))
    assert r.status_code == 422
    assert "Bitte dieses Feld ausfüllen." in html.unescape(r.text)
    assert puts(world) == 1


@pytest.mark.concept("ME-07-A7")
def test_a7_a_refused_save_reads_the_channel_states_once(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.prefs.disabled = frozenset({"chat_window"})
    before = sum(1 for c in world.prefs.calls if c[0] == "GET channels")
    world.prefs.set(ANNA, fallback_channel="none")
    r = client.post(PAGE, data=form(client, fallback_channel="chat_window"))
    assert r.status_code == 422
    assert "Von der Verwaltung abgeschaltet. Wählen Sie" in html.unescape(r.text)
    after = sum(1 for c in world.prefs.calls if c[0] == "GET channels")
    assert after - before == 2  # noqa: PLR2004  one for the form page, one for the save


def test_keep_switched_off_fills_only_a_missing_field_with_a_stored_switched_off_value() -> None:
    stored = {"preferred_channel": "mail", "fallback_channel": "chat_window"}
    off = frozenset({"mail"})
    assert notifications.keep_switched_off({}, stored, off) == {"preferred_channel": ["mail"]}
    sent = {"preferred_channel": ["chat_window"]}
    assert notifications.keep_switched_off(sent, stored, off) == sent
    assert notifications.keep_switched_off({}, stored, frozenset()) == {}
    assert notifications.keep_switched_off({}, {"preferred_channel": None}, off) == {}


def test_without_channel_states_every_option_stays_open(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.prefs.disabled = frozenset({"mail"})
    world.prefs.fail_with = 503
    page = html.unescape(client.get(PAGE).text)
    assert OFF_TEXT not in page
