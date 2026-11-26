"""The field-wise value checks of tests/value_checks.py (PLT-84-A1, run 45659994380).

Negative cases: a guarded value in `detail`, in an unknown extra field, in a
nested list, as a dict key or inside a timestamp field fails and the message
names the field path, never the value. Positive cases: a row whose timestamp
equals the guarded time and whose other fields hold field names only passes.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from value_checks import (
    assert_values_absent,
    assert_values_absent_in_text,
    audit_time_fields,
    is_timestamp,
    value_hits,
)

SENTINELS = ("Pacific/Chatham", "21:47", "05:13", "chat_window", "sa")


def row(**extra: Any) -> dict[str, Any]:
    """A `papaia.audit/1` write row as prefs writes it, at the sentinel time."""
    base: dict[str, Any] = {
        "format": "papaia.audit/1",
        "time": "2026-11-25T21:47:00.000Z",
        "writer": "papaia-me/prefs",
        "result": "allowed",
        "event": "operation",
        "sub": "0f1e2d3c-0000-4000-8000-00000000000a",
        "identity_kind": "person",
        "azp": "papaia-me",
        "aud": "papaia-prefs",
        "catalog_id": "prefs",
        "operation": "write_own",
        "effect": "write",
        "error_code": None,
        "correlation_id": "c-anna-1",
        "detail": {"objects": ["preferences.quiet_hours", "preferences.time_zone"], "count": 2},
        "source_seq": 21,
    }
    base.update(extra)
    return base


def failure(data: Any, values: tuple[Any, ...] = SENTINELS, **kw: Any) -> str:
    with pytest.raises(AssertionError) as caught:
        assert_values_absent(data, values, **kw)
    message = str(caught.value)
    for value in values:
        assert str(value) not in message
    return message


def test_the_time_fields_come_from_the_audit_schema() -> None:
    assert audit_time_fields() == frozenset({"time"})


def test_a_row_at_the_sentinel_time_with_field_names_only_passes() -> None:
    assert_values_absent(row(), SENTINELS)
    assert_values_absent(row(time="2026-11-25T20:00:00.000Z"), ("20:00", "07:00"))
    # The substring check this replaces fails on the same row.
    assert "21:47" in json.dumps(row())


@pytest.mark.parametrize(
    ("data", "path"),
    [
        (
            row(detail={"objects": ["preferences.time_zone"], "value": "Pacific/Chatham"}),
            "$.detail.value",
        ),
        (
            row(detail={"objects": ["preferences.quiet_hours"], "count": 1, "start": "21:47"}),
            "$.detail.start",
        ),
        (row(extra_field="from 21:47 to 05:13"), "$.extra_field"),
        (row(detail={"objects": [["mo", ["sa"]]]}), "$.detail.objects[0][1][0]"),
        (row(detail={"chat_window": 1}), "$.detail{key 0} (a key)"),
        (row(time="2026-11-25T21:47:00Z Pacific/Chatham"), "$.time (not a strict timestamp)"),
        (row(time="21:47"), "$.time (not a strict timestamp)"),
        (row(time="2026-02-30T21:47:00.000Z"), "$.time (not a strict timestamp)"),
        (row(correlation_id='{"time_zone": "Pacific/Chatham"}'), "$.correlation_id"),
    ],
    ids=[
        "detail",
        "detail-time",
        "extra-field",
        "nested-list",
        "key",
        "in-time",
        "time-alone",
        "no-such-day",
        "json-quoted",
    ],
)
def test_a_value_anywhere_in_the_row_fails_and_names_the_path(data: Any, path: str) -> None:
    assert path in failure(data)


def test_a_value_equal_to_a_whole_timestamp_field_fails() -> None:
    assert "$.time" in failure(row(), ("2026-11-25T21:47:00.000Z",))


def test_fragments_of_words_and_ids_are_no_hit() -> None:
    assert_values_absent(row(operation="sample", writer="papaia-me/prefs"), ("sa", "mail"))
    assert_values_absent({"id": "a1b2-21:470"}, ("21:47",))
    assert value_hits({"id": "x-21:47-y"}, ("21:47",)) == ["$.id"]


def test_a_longer_value_fails_inside_a_word_too() -> None:
    assert value_hits({"line": "GET /search?q=CemYilmaz"}, ("Yilmaz",)) == ["$.line"]
    assert value_hits({"line": "GET /search?q=Cem%20Yilmaz"}, ("Yilmaz",)) == ["$.line"]
    assert value_hits({"id": "x2026-10-01y"}, ("2026-10-01",)) == []


def test_numbers_are_compared_as_numbers() -> None:
    assert value_hits(row(), (21,)) == ["$.source_seq"]
    assert value_hits({"n": 10}, ("10",)) == ["$.n"]
    assert value_hits({"flag": True}, (1,)) == []


def test_allowed_paths_are_skipped() -> None:
    data = {"sub": "anna", "detail": {"of": "anna"}}
    assert value_hits(data, ("anna",), allow={"$.sub"}) == ["$.detail.of"]


def test_a_json_quoted_value_stands_for_the_exact_string() -> None:
    assert value_hits({"writer": "x"}, ('"writer"',)) == ["${key 0} (a key)"]
    assert value_hits({"note": "the writer said"}, ('"writer"',)) == []


def test_bad_guarded_values_are_refused() -> None:
    with pytest.raises(ValueError, match="no guarded value"):
        assert_values_absent(row(), ())
    with pytest.raises(ValueError, match="empty"):
        assert_values_absent(row(), (" ",))
    with pytest.raises(TypeError):
        assert_values_absent(row(), (True,))


def test_timestamps_are_parsed_strictly() -> None:
    assert is_timestamp("2026-11-25T20:00:00.000Z")
    assert is_timestamp("2026-11-25T20:00:00+00:00")
    assert not is_timestamp("2026-11-25 20:00:00Z")
    assert not is_timestamp("2026-11-25T20:00:00.000Z\n")
    assert not is_timestamp("2026-13-01T20:00:00Z")


# -- dates and instants: a guarded date or instant fails in every timestamp form -------

# test_activity.py guards the period of a read row, test_prefs.py the welcome_seen time.
PERIOD = ("2026-10-01T00:00:00Z", "2026-10-31T00:00:00Z", "2026-10-01", "2026-10-31")
WELCOME = ('"en"', '"dark"', "2026-11-21T09:30:00Z", "2026-11-21")


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("op=me_reads from=2026-10-01T00:00:00+00:00", PERIOD),
        ("op=me_reads from=2026-10-01T00:00:00.000Z", PERIOD),
        ("op=me_reads start 2026-10-01T00:00", PERIOD),
        ("op=me_reads x 2026-10-31T00:00:00+00:00", PERIOD),
        ("op=me_reads until 2026-10-31", PERIOD),
        ("op=me_reads from=2026-09-30T20:00:00-04:00", PERIOD),
        ('{"seen": "2026-11-21T09:30:00.000Z"}', WELCOME),
        ('{"seen": "2026-11-21T09:30:00+00:00"}', WELCOME),
        ('{"seen": "2026-11-21T09:30"}', WELCOME),
        ("welcome seen 2026-11-21T08:00:00Z", WELCOME),
    ],
    ids=[
        "period-offset",
        "period-fraction",
        "period-minutes",
        "period-end-offset",
        "period-end-date",
        "period-other-zone",
        "welcome-fraction",
        "welcome-offset",
        "welcome-minutes",
        "welcome-other-time",
    ],
)
def test_a_guarded_date_or_instant_fails_in_any_timestamp_form(
    text: str, values: tuple[str, ...]
) -> None:
    with pytest.raises(AssertionError) as caught:
        assert_values_absent_in_text(text, values)
    for value in values:
        assert value not in str(caught.value)


def test_a_guarded_date_fails_inside_a_timestamp_field_other_than_a_time_field() -> None:
    assert value_hits({"d": "2026-11-21T08:00:00Z"}, ("2026-11-21",)) == ["$.d"]
    assert value_hits({"d": "2026-11-21 08:00"}, ("2026-11-21",)) == ["$.d"]


def test_a_guarded_instant_is_compared_as_an_instant() -> None:
    assert value_hits({"at": "2026-09-30T20:00:00-04:00"}, ("2026-10-01T00:00:00Z",)) == ["$.at"]
    assert value_hits({"at": "2026-10-01T00:00:01Z"}, ("2026-10-01T00:00:00Z",)) == []
    stored = "2026-11-25T21:47:00.000Z"
    assert "$.time" in failure(row(time="2026-11-25T21:47:00+00:00"), (stored,))


def test_the_row_time_is_no_hit_for_a_guarded_date_or_time() -> None:
    # The row's own clock may write the guarded date or time; only an equal instant fails there.
    assert_values_absent(row(), ("2026-11-25", "21:47", "2026-11-25T21:47:01Z"))


def test_nested_time_fields_are_named_by_path() -> None:
    nested = {"meta": {"at": "2026-11-25T20:07:00.000Z"}}
    # A nested timestamp is a plain string unless the caller names its path.
    assert value_hits(nested, ("07:00",), time_fields=()) == ["$.meta.at"]
    assert value_hits(nested, ("07:00",), time_fields={"$.meta.at"}) == []
    assert value_hits({"meta": {"at": "07:00"}}, ("07:00",), time_fields={"$.meta.at"}) == [
        "$.meta.at (not a strict timestamp)"
    ]


# -- text: logs, pages, messages ------------------------------------------------------


def test_a_log_with_an_audit_row_at_the_value_time_passes() -> None:
    line = "INFO papaia.audit " + json.dumps(row())
    assert_values_absent_in_text(line + "\nop=me_reads result=ok", SENTINELS)


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("INFO prefs saved quiet hours 21:47-05:13", "line 1"),
        (
            "ok\nWARNING audit row kept in the log: " + json.dumps(row(start="21:47")),
            "line 2 $.start",
        ),
        ("x " + json.dumps(row(time="2026-11-25T21:47:00Z Pacific/Chatham")), "line 1 $.time"),
        ('zone="Pacific/Chatham"', "line 1"),
    ],
    ids=["plain", "row-field", "row-time", "quoted"],
)
def test_a_value_in_a_log_fails_and_names_the_line(text: str, where: str) -> None:
    with pytest.raises(AssertionError) as caught:
        assert_values_absent_in_text(text, SENTINELS, what="log")
    message = str(caught.value)
    assert where in message
    for value in SENTINELS:
        assert value not in message


# -- every rewritten check of the suite still fails on its guarded value ----------------

ANNA = "0f1e2d3c-0000-4000-8000-00000000000a"
WEB_ROW = row(writer="papaia-me/me-web", role="caller", catalog_id="prefs", operation="me.write")


@pytest.mark.parametrize(
    ("data", "values"),
    [
        # test_prefs: refused write for another person; A3 (c) refusal; reader refusal.
        (row(sub="ben", object_ref={"type": "person", "id": ANNA}), (ANNA,)),
        ({"class": "forbidden_or_not_found", "detail": {"locale": "en"}}, ('"en"',)),
        (
            {"class": "forbidden_or_not_found", "seen": "2026-11-21T09:30:00Z"},
            ("2026-11-21T09:30:00Z",),
        ),
        ({"class": "forbidden_or_not_found", "fields": ["quiet_hours"]}, ("quiet_hours",)),
        # test_notifications: me-web's prefs write row.
        ({**WEB_ROW, "detail": {"time_zone": "Europe/Berlin"}}, ("Europe/Berlin", "20:00")),
        ({**WEB_ROW, "detail": {"start": "20:00"}}, ("Europe/Berlin", "20:00")),
        # test_data_erase, test_connection_registry, test_delegations, test_purpose_retention.
        (row(operation="me.erase", detail={"count": 4, "category": "Notizen"}), ("Notizen",)),
        (
            row(object_ref={"type": "mandate", "id": "a-1", "name": "Postfach Vertrieb"}),
            ("Postfach",),
        ),
        (row(object_ref={"type": "delegation", "id": "flow-7"}), ("flow-7",)),
        (row(detail={"ids": ["dl-41"]}), ("dl-41",)),
        # test_reminders: the reminder text in a row.
        (row(operation="me.update", detail={"text": "An die Rechnung denken"}), ("Rechnung",)),
        (row(operation="me.create", detail={"text": "Müll rausbringen"}), ("Müll",)),
        # test_platform_settings: refused and accepted settings rows.
        (row(operation="platform_settings", detail={"locale": "fr"}), ("fr",)),
        (row(operation="platform_settings", detail={"time_zone": "Asia/Tokyo"}), ("Asia/Tokyo",)),
        # test_kit_pages: the detail of the welcome row; test_contract_v2: v2 write row.
        ({"objects": ["preferences.welcome_seen"]}, ("welcome_seen",)),
        (row(detail={"digest": "off"}), ("digest", "mute")),
        (row(detail={"mute": True}), ("digest", "mute")),
        # test_prefs_channels: the refused channel.
        (row(result="denied", detail={"channel": "mail"}), ("mail",)),
    ],
)
def test_each_rewritten_row_check_fails_on_its_value(data: Any, values: tuple[str, ...]) -> None:
    failure(data, values)


@pytest.mark.parametrize(
    ("text", "values"),
    [
        # test_prefs: A3 (c) and reader refusals read as response text.
        ('{"class": "forbidden_or_not_found", "locale": "en"}', ('"en"',)),
        ('{"class": "forbidden_or_not_found", "x": "seen 2026-11-21"}', ("2026-11-21",)),
        ('{"detail": "quiet_hours is not yours"}', ("quiet_hours",)),
        # test_activity: period or operation id in a log line.
        ("op=me_reads period=2026-10-01T00:00:00Z/2026-10-31T00:00:00Z", ("2026-10-01T00:00:00Z",)),
        ("op=activity from 2026-10-01", ("2026-10-01",)),
        ("op=activity id=op-77", ("op-77",)),
        # test_reminders: text in the log or in an audit row in the log.
        ('INFO app reminder "An die Rechnung denken"', ("Rechnung",)),
        ('INFO papaia.audit {"detail": {"text": "Müll rausbringen"}}', ("Müll",)),
        # test_prefs_migrations: a person in the error message.
        (f"migration 4 'broken step' failed for {ANNA}", (ANNA,)),
        # test_audit_delivery: a handed-over row or its correlation id in the log.
        ('relay refused {"writer": "papaia-me/me-web"}', ('"writer"',)),
        ("relay refused operation logout", ("logout",)),
        ("-----BEGIN PRIVATE KEY-----", ("BEGIN",)),
        ("relay refused c-unsigned", ("c-unsigned",)),
        (f"relay refused for {ANNA}", (ANNA,)),
        # test_platform_settings: the refused value in the error summary.
        ("Sprache: fr ist keine angebotene Sprache.", ("fr",)),
        # test_persons: the query of an access log line.
        ('10.0.0.1:5000 - "GET /search?q=Cem+Yilmaz HTTP/1.1" 200', ("Yilmaz",)),
    ],
)
def test_each_rewritten_text_check_fails_on_its_value(text: str, values: tuple[str, ...]) -> None:
    with pytest.raises(AssertionError) as caught:
        assert_values_absent_in_text(text, values)
    for value in values:
        assert value not in str(caught.value)
