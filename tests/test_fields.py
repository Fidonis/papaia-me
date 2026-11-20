"""Field types: narrowing at runtime, rejection of widening, checks of values.

Concept 3.1 ("Laufzeit darf nur einengen") and 3.4 (values are checked before
sending; the module checks bindingly afterwards).
"""

from __future__ import annotations

import datetime as dt
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.core.fields import (
    RuntimeWidening,
    editable,
    from_module,
    narrow,
    narrow_group,
    parse_form,
    to_module,
    validate,
)
from app.core.registry import Field, Group, Option, load_registry

FIXTURE = Path(__file__).parent / "fixtures" / "registry.yaml"
TODAY = dt.date(2026, 11, 20)


def group(module: str, gid: str) -> Group:
    reg = load_registry(FIXTURE)
    mod = next(m for m in reg.modules if m.module == module)
    return next(g for g in mod.groups if g.id == gid)


def field(module: str, gid: str, key: str) -> Field:
    return next(f for f in group(module, gid).fields if f.key == key)


CHANNELS = [
    {"value": "mail", "title": {"de": "E-Mail"}},
    {"value": "chat", "title": {"de": "Chat"}},
]

# -- narrowing ------------------------------------------------------------------


@pytest.mark.concept("3.1")
def test_runtime_options_fill_a_runtime_field() -> None:
    fields = narrow_group(group("flow", "notifications"), {"options": {"channels": CHANNELS}})
    channels = fields[0]
    assert channels.options is not None
    assert [o.value for o in channels.options] == ["mail", "chat"]


@pytest.mark.concept("3.1")
def test_runtime_may_offer_a_subset_of_declared_options() -> None:
    fields = narrow_group(
        group("flow", "notifications"), {"options": {"digest": [{"value": "off"}]}}
    )
    digest = fields[2]
    assert digest.options is not None
    assert [o.value for o in digest.options] == ["off"]
    # The declared titles stay; the module cannot change them at runtime.
    assert digest.options[0].title["de"] == "Einzeln"


@pytest.mark.concept("3.1")
def test_runtime_may_not_add_a_declared_option() -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(
            group("flow", "notifications"),
            {"options": {"digest": [{"value": "off"}, {"value": "hourly"}]}},
        )


@pytest.mark.concept("3.1")
def test_runtime_options_are_objects_never_bare_values() -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(group("flow", "notifications"), {"options": {"digest": ["off"]}})


@pytest.mark.concept("3.1")
def test_options_the_module_names_need_a_title() -> None:
    g = group("flow", "notifications")
    fields, dropped = narrow(g, {"options": {"channels": [{"value": "mail"}]}})
    assert dropped == ("channels",)
    fields, dropped = narrow(
        g, {"options": {"channels": [{"value": "mail", "title": {"de": "E-Mail"}}]}}
    )
    assert dropped == ()
    assert [o.value for o in fields[0].options or ()] == ["mail"]


@pytest.mark.concept("3.1")
def test_runtime_may_narrow_integer_bounds() -> None:
    fields = narrow_group(
        group("assist", "assistant"), {"bounds": {"proactivity": {"min": 1, "max": 3}}}
    )
    proactivity = fields[1]
    assert (proactivity.min, proactivity.max) == (1, 3)


@pytest.mark.concept("3.1")
@pytest.mark.parametrize("bounds", [{"min": -1}, {"max": 6}, {"min": 0, "max": 9}])
def test_runtime_may_not_widen_integer_bounds(bounds: dict[str, int]) -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(group("assist", "assistant"), {"bounds": {"proactivity": bounds}})


@pytest.mark.concept("3.1")
def test_runtime_bounds_must_stay_ordered() -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(
            group("assist", "assistant"), {"bounds": {"proactivity": {"min": 4, "max": 2}}}
        )


@pytest.mark.concept("3.1")
def test_runtime_may_shorten_but_not_lengthen_text() -> None:
    fields = narrow_group(group("assist", "assistant"), {"bounds": {"name": {"max_length": 10}}})
    assert fields[0].max_length == 10
    with pytest.raises(RuntimeWidening):
        narrow_group(group("assist", "assistant"), {"bounds": {"name": {"max_length": 25}}})


@pytest.mark.concept("3.1")
def test_runtime_may_not_lengthen_a_date_window() -> None:
    deputies = group("flow", "deputies")
    fields = narrow_group(deputies, {"bounds": {"until": {"max_days": 30}}})
    assert fields[2].max_days == 30
    with pytest.raises(RuntimeWidening):
        narrow_group(deputies, {"bounds": {"until": {"max_days": 91}}})


@pytest.mark.concept("3.1")
@pytest.mark.parametrize(
    "option",
    [
        {"value": "mail", "title": {"de": "<script>x</script>" + "x" * 80}},
        {"value": "ma il", "title": {"de": "Mail"}},
        {"value": "", "title": {"de": "Mail"}},
        {"value": "mail", "title": "Mail"},
        3.5,
        ["mail"],
    ],
)
def test_runtime_options_must_be_plain_and_bounded(option: Any) -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(group("flow", "notifications"), {"options": {"channels": [option]}})


@pytest.mark.concept("3.1")
def test_runtime_options_for_unknown_keys_or_non_option_fields_are_widening() -> None:
    with pytest.raises(RuntimeWidening):
        narrow_group(group("flow", "notifications"), {"options": {"quiet_hours": ["x"]}})
    with pytest.raises(RuntimeWidening):
        narrow_group(group("flow", "notifications"), {"options": {"secret": ["x"]}})


@pytest.mark.concept("3.1")
def test_too_many_runtime_options_are_rejected() -> None:
    many = [{"value": f"o{i}", "title": {"de": f"O {i}"}} for i in range(65)]
    with pytest.raises(RuntimeWidening):
        narrow_group(group("flow", "notifications"), {"options": {"channels": many}})


@pytest.mark.concept("3.1")
def test_runtime_control_characters_in_titles_are_removed() -> None:
    fields = narrow_group(
        group("flow", "notifications"),
        {"options": {"channels": [{"value": "mail", "title": {"de": "E-\x1bMail"}}]}},
    )
    assert fields[0].options is not None
    assert fields[0].options[0].title["de"] == "E-Mail"


# -- values ---------------------------------------------------------------------


@pytest.mark.concept("3.4")
@pytest.mark.parametrize(
    ("key", "value", "code"),
    [
        ("name", "Fido", None),
        ("name", "x" * 25, "too_long"),
        ("name", "R2D2", "pattern_mismatch"),
        ("proactivity", 3, None),
        ("proactivity", 6, "out_of_range"),
        ("proactivity", True, "invalid"),
        ("topics", ["mail", "tasks"], None),
        ("topics", ["mail", "mail"], "invalid_choice"),
        ("topics", ["radio"], "invalid_choice"),
        ("focus_time", {"start": "09:00", "end": "11:30"}, None),
        ("focus_time", {"start": "25:00", "end": "11:30"}, "invalid_time"),
        # An end before the start crosses midnight (contract 1.1).
        ("focus_time", {"start": "22:00", "end": "06:00"}, None),
        ("focus_time", {"from": "09:00", "to": "11:30"}, "invalid"),
        ("holiday", "2026-12-24", None),
        ("holiday", "24.12.2026", "invalid_date"),
    ],
)
def test_values_are_checked_against_the_declaration(key: str, value: Any, code: str) -> None:
    assert validate(field("assist", "assistant", key), value, TODAY) == code


@pytest.mark.concept("3.4")
def test_choice_must_be_one_of_the_effective_options() -> None:
    fields = narrow_group(
        group("flow", "notifications"), {"options": {"digest": [{"value": "off"}]}}
    )
    assert validate(fields[2], "off", TODAY) is None
    assert validate(fields[2], "daily", TODAY) == "invalid_choice"


@pytest.mark.concept("3.4")
def test_date_with_a_window_must_lie_inside_it() -> None:
    until = field("flow", "deputies", "until")
    assert validate(until, "2026-12-01", TODAY) is None
    assert validate(until, "2027-03-01", TODAY) == "too_far"
    assert validate(until, "2026-11-19", TODAY) == "in_past"


@pytest.mark.concept("3.4")
def test_a_person_is_written_as_its_id_and_read_from_id_and_display() -> None:
    deputies = group("flow", "deputies")
    delegate = deputies.fields[0]
    assert validate(delegate, "p-ben", TODAY) is None
    assert validate(delegate, "someone typed this", TODAY) == "unknown_person"
    assert validate(delegate, 42, TODAY) == "unknown_person"
    assert from_module(delegate, {"id": "p-ben", "display": "Ben Muster"}, TODAY) == "p-ben"
    # Contract 1.1: read as {id, display}; a bare id is not that shape.
    assert from_module(delegate, "p-ben", TODAY) is None
    # A person is never offered from runtime options: such an entry is dropped.
    _, dropped = narrow(deputies, {"options": {"delegate": [{"value": "p-ben"}]}})
    assert dropped == ("delegate",)


@pytest.mark.concept("3.4")
def test_values_from_the_module_outside_the_declaration_are_not_shown() -> None:
    proactivity = field("assist", "assistant", "proactivity")
    assert from_module(proactivity, 3, TODAY) == 3
    assert from_module(proactivity, 99, TODAY) is None
    assert from_module(proactivity, "<b>3</b>", TODAY) is None


# -- forms ----------------------------------------------------------------------


@pytest.mark.concept("3.4")
def test_form_of_every_field_type_is_parsed() -> None:
    fields = narrow_group(group("assist", "assistant"), {})
    form = {
        "assistant.name": ["Fiona"],
        "assistant.proactivity": ["4"],
        "assistant.topics": ["calendar", "mail"],
        "assistant.focus_time.start": ["08:00"],
        "assistant.focus_time.end": ["10:00"],
        "assistant.holiday": ["2026-12-27"],
    }
    values, errors = parse_form("assistant", fields, form, TODAY)
    assert errors == {}
    assert values == {
        "name": "Fiona",
        "proactivity": 4,
        "topics": ["mail", "calendar"],  # declaration order, not form order
        "focus_time": {"start": "08:00", "end": "10:00"},
        "holiday": "2026-12-27",
    }


@pytest.mark.concept("3.4")
def test_form_keeps_order_of_ordered_choice_and_unchecked_boolean_is_false() -> None:
    fields = narrow_group(group("flow", "notifications"), {"options": {"channels": CHANNELS}})
    form = {
        "notifications.channels.order": ["chat", "mail"],
        "notifications.channels": ["mail", "chat"],
        "notifications.digest": ["daily"],
    }
    values, errors = parse_form("notifications", fields, form, TODAY)
    assert errors == {}
    assert values == {"channels": ["chat", "mail"], "quiet_hours": False, "digest": "daily"}


@pytest.mark.concept("3.4")
def test_form_errors_are_codes_per_field() -> None:
    fields = narrow_group(group("assist", "assistant"), {})
    form = {
        "assistant.name": ["x" * 30],
        "assistant.proactivity": ["many"],
        "assistant.topics": ["radio"],
        "assistant.focus_time.start": ["08:00"],
        "assistant.focus_time.end": [""],
    }
    _values, errors = parse_form("assistant", fields, form, TODAY)
    assert errors == {
        "name": "too_long",
        "proactivity": "not_a_number",
        "topics": "invalid_choice",
        "focus_time": "invalid_time",
    }


@pytest.mark.concept("3.4")
def test_empty_optional_fields_are_none() -> None:
    fields = narrow_group(group("assist", "assistant"), {})
    values, errors = parse_form("assistant", fields, {"assistant.name": ["Fido"]}, TODAY)
    assert errors == {}
    assert values["holiday"] is None and values["focus_time"] is None
    assert values["proactivity"] is None and values["topics"] == []


@pytest.mark.concept("3.1")
def test_a_widening_entry_is_dropped_and_the_declaration_stays() -> None:
    g = group("flow", "notifications")
    fields, dropped = narrow(
        g, {"options": {"digest": ["off", "hourly"], "channels": CHANNELS, "secret": ["x"]}}
    )
    assert set(dropped) == {"digest", "secret"}
    by_key = {f.key: f for f in fields}
    assert [o.value for o in by_key["digest"].options or ()] == ["off", "daily"]
    assert [o.value for o in by_key["channels"].options or ()] == ["mail", "chat"]


@pytest.mark.concept("3.1")
def test_a_boolean_can_be_narrowed_to_one_value() -> None:
    g = group("flow", "notifications")
    fields, dropped = narrow(g, {"options": {"quiet_hours": [{"value": False}]}})
    assert dropped == ()
    quiet = {f.key: f for f in fields}["quiet_hours"]
    assert quiet.bools == (False,)
    assert not editable(quiet)
    assert validate(quiet, True, TODAY) == "invalid_choice"
    assert validate(quiet, False, TODAY) is None
    # The disabled box is not sent; the fixed value is taken.
    assert parse_form("notifications", [quiet], {}, TODAY)[0] == {"quiet_hours": False}
    _, dropped = narrow(g, {"options": {"quiet_hours": [{"value": "no"}]}})
    assert dropped == ("quiet_hours",)
    _, dropped = narrow(g, {"options": {"quiet_hours": [False]}})
    assert dropped == ("quiet_hours",)


@pytest.mark.concept("3.1")
def test_integer_option_values_keep_their_type_towards_the_module() -> None:
    g = group("flow", "notifications")
    levels = replace(
        g.fields[2],
        options=tuple(Option(str(i), {"de": str(i)}) for i in range(6)),
        default=None,
        has_default=False,
        wire="int",
    )
    g = replace(g, fields=(levels,))
    fields, dropped = narrow(g, {"options": {"digest": [{"value": v} for v in (0, 1, 2)]}})
    assert dropped == ()
    f = fields[0]
    assert [o.value for o in f.options or ()] == ["0", "1", "2"]
    assert from_module(f, 2, TODAY) == "2"
    assert to_module(f, "2") == 2
    assert from_module(f, 4, TODAY) is None  # outside what the module offers now


@pytest.mark.concept("3.6")
def test_a_pattern_is_matched_in_bounded_time_even_if_it_was_never_checked() -> None:
    """Defence in depth: a field built around the registry check (or a pattern
    outside the safe subset) is not matched at all; the value is refused."""
    f = Field(
        key="name",
        type="text",
        title={"en": "Name"},
        max_length=200,
        pattern="([A-Za-z]+ ?)+",
    )
    start = time.monotonic()
    assert validate(f, "a" * 25 + "!", TODAY) == "pattern_mismatch"
    assert time.monotonic() - start < 0.5  # noqa: PLR2004


@pytest.mark.concept("3.6")
def test_a_text_longer_than_its_bound_is_never_matched_against_the_pattern() -> None:
    f = Field(key="name", type="text", title={"en": "Name"}, max_length=10, pattern="a*b*")
    assert validate(f, "a" * 11, TODAY) == "too_long"
    unbounded = replace(f, max_length=None)
    assert validate(unbounded, "a" * 5000, TODAY) == "too_long"
