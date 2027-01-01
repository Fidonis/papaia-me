"""Every time of the area is told in the time zone the person stored.

The zone comes from the record of `prefs`, else from the installation. In the hour that occurs
twice the offset stands with the time. All checks run against stand-ins.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import cast

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_activity import (
    Activity,
    ago,
    area,
    audit,
    entry,
    flow_activity,
    settings,
    stamp,
    table_rows,
)
from test_delegations import FLOW_ID, clock, held, rows
from test_documents import server
from test_fresh_login import sessions
from test_reminders import anna as reminding
from test_reminders import create, local, reminders
from test_shell_pages import TASKS, anna_roles, platform, task_calls

from app.core import linked_accounts, memory, states
from app.core.clock import day_told, offset_note, told
from app.core.connection_registry import Account, Mandate, Overview, Use
from app.core.documents import Document
from app.routers.data import _today
from app.routers.documents import _row
from conftest import World, sign_in
from standins.documents import StandInDocuments
from standins.idp import PEOPLE

__all__ = [
    "anna_roles",
    "area",
    "audit",
    "clock",
    "flow_activity",
    "held",
    "platform",
    "reminders",
    "reminding",
    "server",
    "settings",
    "task_calls",
]

ANNA = PEOPLE["anna"].sub
NEW_YORK, BERLIN = "America/New_York", "Europe/Berlin"
# 02:30 in Berlin on the day the clocks go back: the first time and the second.
FIRST = dt.datetime(2027, 10, 31, 0, 30, tzinfo=dt.UTC)
SECOND = FIRST + dt.timedelta(hours=1)


def chosen(world: World, client: TestClient, zone: str) -> None:
    """Anna stored this zone elsewhere; the next page reads the record again."""
    world.prefs.change_elsewhere(ANNA, {"time_zone": zone})
    for s in sessions(client):
        s.prefs_etag = None


def test_no_place_has_a_time_zone_of_its_own() -> None:
    source = Path(states.__file__).resolve().parents[1]
    found = [
        p.relative_to(source).as_posix()
        for p in source.rglob("*.py")
        if BERLIN in p.read_text(encoding="utf-8")
    ]
    # The default of the installation's setting is the only one.
    assert found == ["config.py"]


def test_the_offset_stands_only_with_a_time_the_clock_shows_twice() -> None:
    assert offset_note(FIRST, BERLIN) == " (UTC+02:00)"
    assert offset_note(SECOND, BERLIN) == " (UTC+01:00)"
    assert offset_note(FIRST, NEW_YORK) == offset_note(FIRST, "UTC") == ""
    hour = dt.timedelta(hours=1)
    assert offset_note(FIRST - hour, BERLIN) == offset_note(SECOND + hour, BERLIN) == ""


@pytest.mark.concept("MF-12")
def test_the_overview_shows_when_a_task_is_due(
    client: TestClient, world: World, platform: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    chosen(world, client, NEW_YORK)
    assert "03:00" in client.get("/").text  # 09:00 in Berlin
    task = cast("dict[str, object]", TASKS[0])
    monkeypatch.setitem(task, "due_at", SECOND.isoformat())
    chosen(world, client, BERLIN)
    text = " ".join(BeautifulSoup(client.get("/").text, "html.parser").get_text().split())
    assert "02:30 (UTC+01:00)" in text


@pytest.mark.concept("MF-12", "MF-17")
def test_the_delegations_of_flow_name_the_days_of_the_person(
    client: TestClient, world: World, held: World
) -> None:
    assert held.flow.held is not None
    grant = held.flow.held[ANNA][0]
    grant |= {"granted_at": "2026-11-01T02:00:00+00:00"}
    grant |= {"last_redeemed_at": "2026-11-20T02:30:00+00:00"}
    chosen(world, client, NEW_YORK)
    page = BeautifulSoup(client.get("/delegations").text, "html.parser")
    (row,) = [r for r in rows(page) if "19.11.2026" in r]
    assert "31.10.2026" in row and "19.11.2026, 21:30" in row
    assert FLOW_ID in str(page)


@pytest.mark.concept("MF-12", "MF-18")
def test_the_activity_is_told_in_the_time_of_the_person(
    area: TestClient, world: World, flow_activity: Activity
) -> None:
    at = ago(minutes=5)
    flow_activity.entries[ANNA] = [entry(at, "replace", "op-1", group="notifications")]
    sign_in(area, world.idp, "anna")
    chosen(world, area, "Asia/Kolkata")
    (row,) = table_rows(BeautifulSoup(area.get("/activity").text, "html.parser"))
    there = dt.datetime.fromisoformat(stamp(at)).astimezone(dt.timezone(dt.timedelta(hours=5.5)))
    assert row[0].startswith(f"{there:%d.%m.%Y} {there:%H:%M}")


@pytest.mark.concept("MF-12", "ME-48-A1")
def test_a_new_reminder_is_meant_in_the_time_zone_of_the_person(
    reminding: TestClient, world: World, reminders: object
) -> None:
    chosen(world, reminding, NEW_YORK)
    day = local(3, 7, 45).date().isoformat()
    r = create(reminding, text="Müll rausbringen", date=day, time="07:45")
    assert r.status_code == 303, r.text
    (write,) = reminders.writes()  # type: ignore[attr-defined]
    due = json.loads(write[4])["due"]
    assert due["tz"] == NEW_YORK and due["at"].startswith(f"{day}T07:45")


@pytest.mark.concept("MF-12", "ME-13")
def test_linked_accounts_name_days_and_times_of_the_person() -> None:
    at = dt.datetime(2026, 11, 20, 2, 30, tzinfo=dt.UTC)
    overview = Overview(
        (Account("a", "Postfach", None, ()),),
        (Mandate("a", "flow", at, FIRST, at),),
        (Use("flow", "a", SECOND),),
    )
    (account,), (use,) = linked_accounts.views(
        overview, None, "de", lambda t: t, time_zone=NEW_YORK
    )
    (row,) = account.rows
    assert (row.granted, row.valid_until) == ("19.11.2026", "19.11.2026")
    assert (row.used, use.at) == ("30.10.2027, 20:30", "30.10.2027, 21:30")
    _, (use,) = linked_accounts.views(overview, None, "de", lambda t: t, time_zone=BERLIN)
    assert use.at == "31.10.2027, 02:30 (UTC+01:00)"


@pytest.mark.concept("MF-12", "MF-14")
def test_the_memory_moves_a_moment_and_never_a_date() -> None:
    at = dt.datetime(2026, 11, 20, 2, 30, tzinfo=dt.UTC)
    assert "19.11.2026" in memory.weekday_date(at, "de", NEW_YORK)
    assert "20.11.2026" in memory.weekday_date(at, "de", "Pacific/Auckland")
    assert memory.day(dt.date(2026, 11, 20), "de") == "20.11.2026"


@pytest.mark.concept("MF-12")
def test_a_receipt_a_document_and_a_request_follow_the_person() -> None:
    done = states.receipt("de", "c-1", FIRST.timestamp(), time_zone=NEW_YORK)
    assert done.stamp == "30.10.2027, 20:30"
    done = states.receipt("de", "c-1", FIRST.timestamp(), time_zone=BERLIN)
    assert done.stamp == "31.10.2027, 02:30 (UTC+02:00)"
    document = Document("d", "Plan", "", None, FIRST, None)
    assert _row(document, "de", NEW_YORK)["added"] == "30.10.2027"
    # These two are never on the same day.
    assert _today("de", "Pacific/Kiritimati") != _today("de", "Etc/GMT+12")


# Often "no date" and "no end"; the clock of a person further west or east does not get there.
NO_DATE = ("0001-01-01T00:00:00+00:00", NEW_YORK)
NO_END = ("9999-12-31T23:59:59+00:00", "Asia/Tokyo")
ENDS = pytest.mark.parametrize(("at", "zone"), [NO_DATE, NO_END], ids=["no date", "no end"])


@ENDS
def test_where_the_calendar_ends_there_is_a_plain_day_or_nothing(at: str, zone: str) -> None:
    moment = dt.datetime.fromisoformat(at)
    assert told(moment, lang="de", time_zone=zone) is None
    assert offset_note(moment, zone) == ""
    day = f"{at[8:10]}.{at[5:7]}.{at[:4]}"
    assert day_told(moment, lang="de", time_zone=zone) == day
    assert memory.weekday_date(moment, "de", zone) == at[:10]
    overview = Overview(
        (Account("a", "Postfach", None, ()),),
        (Mandate("a", "flow", moment, moment, moment),),
        (Use("flow", "a", moment),),
    )
    (account,), (use,) = linked_accounts.views(overview, None, "de", lambda t: t, time_zone=zone)
    (row,) = account.rows
    assert {row.granted, row.used, row.valid_until, use.at} == {day}


@pytest.mark.concept("MF-12")
@ENDS
def test_the_overview_stands_with_a_due_time_beyond_the_calendar(
    client: TestClient,
    world: World,
    platform: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    at: str,
    zone: str,
) -> None:
    task = cast("dict[str, object]", TASKS[0])
    monkeypatch.setitem(task, "due_at", at)
    sign_in(client, world.idp, "anna")
    chosen(world, client, zone)
    r = client.get("/")
    assert r.status_code == 200
    assert "Urlaubsantrag Cem freigeben" in r.text and at[:4] not in r.text.split("<main")[1]


@pytest.mark.concept("MF-12")
@ENDS
def test_the_documents_stand_with_a_day_beyond_the_calendar(
    client: TestClient, world: World, server: StandInDocuments, at: str, zone: str
) -> None:
    server.collections[ANNA] = {
        "d": {"title": "Plan", "metadata": {}, "text": "Text", "added_at": at}
    }
    sign_in(client, world.idp, "anna")
    chosen(world, client, zone)
    r = client.get("/documents")
    assert r.status_code == 200
    assert "Plan" in r.text and "Hinzugefügt am" not in r.text


@pytest.mark.concept("MF-12", "MF-18")
@ENDS
def test_the_activity_stands_with_a_time_beyond_the_calendar(
    area: TestClient, world: World, flow_activity: Activity, at: str, zone: str
) -> None:
    flow_activity.entries[ANNA] = [
        entry(ago(minutes=5), "replace", "op-1", group="notifications"),
        entry(dt.datetime.fromisoformat(at), "replace", "op-2", group="notifications"),
    ]
    sign_in(area, world.idp, "anna")
    chosen(world, area, zone)
    r = area.get("/activity")
    assert r.status_code == 200
    listed = table_rows(BeautifulSoup(r.text, "html.parser"))
    # Long before the period, or on top with the day alone.
    assert [row[4] for row in listed][-1] == "op-1"
    assert at == NO_DATE[0] or listed[0][0] == "31.12.9999"


@pytest.mark.concept("MF-12", "MF-17")
@ENDS
def test_the_delegations_stand_with_a_time_beyond_the_calendar(
    client: TestClient, world: World, held: World, at: str, zone: str
) -> None:
    assert held.flow.held is not None
    held.flow.held[ANNA][0] |= {"granted_at": at, "last_redeemed_at": None}
    chosen(world, client, zone)
    page = client.get("/delegations")
    assert page.status_code == 200
    # It is never left out: the person sees it and can end it.
    found = BeautifulSoup(page.text, "html.parser").select("li[data-me-delegation]")
    end = f"/delegations/flow/{FLOW_ID}/flow.run/revoke"
    (row,) = [li for li in found if li.select_one(f'a[href="{end}"]')]
    assert at != NO_END[0] or "Gilt bis 31.12.9999" in row.get_text(" ", strip=True)
    assert client.get(end).status_code == 200
