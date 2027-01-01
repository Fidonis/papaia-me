"""Closed field types: runtime narrowing, value checks and form parsing.

The module's answer may narrow what the declaration allows (a subset of the
options, tighter bounds), never widen it (concept 3.1). A widening answer is
refused as a whole: the group is then shown read-only, so a compromised
module stays limited to what was visible at installation.

Values are checked here before they are sent; the module checks them again
and its answer is binding (concept 3.4). Error results are codes that the
templates translate from the area's own catalogue.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.core.clock import wall_clock
from app.core.pattern import safe
from app.core.registry import (
    MAX_OPTIONS,
    MULTILINE_LENGTH_MAX,
    OPTION_TYPES,
    TEXT_LENGTH_MAX,
    Field,
    Group,
    Option,
    option_token,
)
from app.core.text import TITLE_MAX, TextError, localized

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A person's id as the module names it (contract 1.1: the `sub` of the person).
_PERSON_ID = re.compile(r"^[!-~]{1,255}$")


class RuntimeWidening(ValueError):  # noqa: N818 - names what the module did, not a failure of ours
    """The module's answer goes beyond its declaration."""


# -- narrowing ---------------------------------------------------------------------


def token(value: object) -> str | None:
    """The form's string for an option value of the module (str, int or bool)."""
    found = option_token(value)
    return found[0] if found is not None else None


def _runtime_options(raw: object, f: Field) -> tuple[tuple[Option, ...], str]:
    if not isinstance(raw, list) or len(raw) > MAX_OPTIONS:
        raise RuntimeWidening(f"{f.key}: options must be a list of at most {MAX_OPTIONS}")
    declared = {o.value: o for o in f.options or ()}
    out: list[Option] = []
    wires: set[str] = set()
    for item in raw:
        # Contract 3.1: every entry is an object {value, title?}, never a bare value.
        if not isinstance(item, Mapping):
            raise RuntimeWidening(f"{f.key}: option is not an object")
        found = option_token(item.get("value"))
        if found is None:
            raise RuntimeWidening(f"{f.key}: option value is not plain")
        text, wire = found
        wires.add(wire)
        if f.runtime_options:
            # The module is the only source of these options: a title is required.
            try:
                title = localized(item.get("title"), TITLE_MAX)
            except TextError as exc:
                raise RuntimeWidening(f"{f.key}: option title: {exc}") from exc
            out.append(Option(text, title))
        else:
            if text not in declared or wire != f.wire:
                raise RuntimeWidening(f"{f.key}: option {text!r} was not declared")
            # Declared titles stay; the module cannot change the text at runtime.
            out.append(declared[text])
    if len({o.value for o in out}) != len(out):
        raise RuntimeWidening(f"{f.key}: duplicate option values")
    if len(wires) > 1:
        raise RuntimeWidening(f"{f.key}: option values of mixed types")
    if f.options is not None:
        # Keep the declared order.
        order = {o.value: i for i, o in enumerate(f.options)}
        out.sort(key=lambda o: order[o.value])
    return tuple(out), (wires.pop() if wires else f.wire)


def _narrow_bools(raw: object, f: Field) -> tuple[bool, ...]:
    values = (
        [v.get("value") if isinstance(v, Mapping) else None for v in raw]
        if isinstance(raw, list)
        else []
    )
    if not values or not all(isinstance(v, bool) for v in values):
        raise RuntimeWidening(f"{f.key}: options of a boolean must be true and/or false")
    return tuple(dict.fromkeys(bool(v) for v in values))


def _bound(raw: object, key: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise RuntimeWidening(f"{key}: bound must be an integer")
    return raw


def _narrow_bounds(f: Field, raw: object) -> Field:
    if not isinstance(raw, Mapping):
        raise RuntimeWidening(f"{f.key}: bounds must be a mapping")
    if f.type == "integer":
        lo, hi = _bound(raw.get("min"), f.key), _bound(raw.get("max"), f.key)
        if lo is not None:
            if f.min is not None and lo < f.min:
                raise RuntimeWidening(f"{f.key}: min below the declaration")
            f = replace(f, min=lo)
        if hi is not None:
            if f.max is not None and hi > f.max:
                raise RuntimeWidening(f"{f.key}: max above the declaration")
            f = replace(f, max=hi)
        if f.min is not None and f.max is not None and f.min > f.max:
            raise RuntimeWidening(f"{f.key}: min above max")
        return f
    if f.type in ("text", "multiline_text"):
        length = _bound(raw.get("max_length"), f.key)
        if length is not None:
            if length < 1 or (f.max_length is not None and length > f.max_length):
                raise RuntimeWidening(f"{f.key}: max_length above the declaration")
            f = replace(f, max_length=length)
        return f
    if f.type in ("date", "datetime"):
        # Other entries (a module may also name the last day) are not bounds of
        # the contract and are not read.
        days = _bound(raw.get("max_days"), f.key)
        if days is not None:
            if days < 0 or (f.max_days is not None and days > f.max_days):
                raise RuntimeWidening(f"{f.key}: max_days above the declaration")
            f = replace(f, max_days=days)
        return f
    raise RuntimeWidening(f"{f.key}: bounds for a {f.type} field")


def _narrow_field(f: Field, options: Mapping[str, Any], bounds: Mapping[str, Any]) -> Field:
    if f.key in options:
        if not f.supported:
            raise RuntimeWidening(f"{f.key}: options for an unsupported field")
        if f.type == "boolean":
            f = replace(f, bools=_narrow_bools(options[f.key], f))
        elif f.type in OPTION_TYPES:
            narrowed, wire = _runtime_options(options[f.key], f)
            f = replace(f, options=narrowed, wire=wire)
        else:
            raise RuntimeWidening(f"{f.key}: options for a {f.type} field")
    if f.key in bounds:
        f = _narrow_bounds(f, bounds[f.key])
    return f


def narrow(group: Group, runtime: object) -> tuple[tuple[Field, ...], tuple[str, ...]]:
    """The fields of `group` as the module's runtime answer narrows them, and the
    keys whose runtime entry was dropped.

    An entry that would widen the declaration, or that cannot be read, is
    dropped and never offered (contract 3.1); the field keeps its declaration.
    For `options: runtime` that means: no options, so the field is not offered.
    """
    if runtime is None:
        runtime = {}
    if not isinstance(runtime, Mapping):
        return group.fields, ("runtime",)
    options = runtime.get("options") or {}
    bounds = runtime.get("bounds") or {}
    dropped: list[str] = []
    if not isinstance(options, Mapping):
        options, dropped = {}, ["options"]
    if not isinstance(bounds, Mapping):
        bounds, dropped = {}, [*dropped, "bounds"]
    by_key = {f.key: f for f in group.fields}
    dropped += [k for k in dict.fromkeys([*options, *bounds]) if k not in by_key]
    out: list[Field] = []
    for declared in group.fields:
        try:
            out.append(_narrow_field(declared, options, bounds))
        except RuntimeWidening:
            dropped.append(declared.key)
            out.append(declared)
    return tuple(out), tuple(dropped)


def narrow_group(group: Group, runtime: object) -> tuple[Field, ...]:
    """Like `narrow`, but refuses any answer from which something was dropped."""
    fields, dropped = narrow(group, runtime)
    if dropped:
        raise RuntimeWidening(", ".join(dropped))
    return fields


def editable(f: Field) -> bool:
    """A field the form can offer: declared editable, supported, for choices with options,
    and not a boolean the module fixed to one value."""
    if not f.editable:
        return False
    if f.type == "boolean" and f.bools is not None and len(f.bools) < 2:  # noqa: PLR2004
        return False
    return f.supported and (f.type not in OPTION_TYPES or f.options is not None)


# -- values ------------------------------------------------------------------------


def _values(f: Field) -> list[str]:
    return [o.value for o in f.options or ()]


def _check_date(f: Field, value: object, today: dt.date) -> str | None:
    if not isinstance(value, str) or not _DATE.match(value):
        return "invalid_date"
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        return "invalid_date"
    if f.max_days is not None:
        if day < today:
            return "in_past"
        if day > today + dt.timedelta(days=f.max_days):
            return "too_far"
    return None


def validate(f: Field, value: Any, today: dt.date) -> str | None:  # noqa: PLR0911
    """None when `value` fits the (narrowed) field, else an error code."""
    if not f.supported:
        return "unsupported"
    if value is None:
        return None if f.type != "boolean" else "invalid"
    t = f.type
    if t == "boolean":
        if not isinstance(value, bool):
            return "invalid"
        return None if f.bools is None or value in f.bools else "invalid_choice"
    if t == "choice":
        return None if isinstance(value, str) and value in _values(f) else "invalid_choice"
    if t == "person":
        return None if isinstance(value, str) and _PERSON_ID.match(value) else "unknown_person"
    if t in ("multi_choice", "ordered_multi_choice"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return "invalid"
        if len(set(value)) != len(value) or any(v not in _values(f) for v in value):
            return "invalid_choice"
        return None
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return "invalid"
        if (f.min is not None and value < f.min) or (f.max is not None and value > f.max):
            return "out_of_range"
        return None
    if t == "text":
        if not isinstance(value, str):
            return "invalid"
        # The length bound comes first: a pattern is only ever matched against a text
        # within the length its number of ways to match was counted for.
        length = f.max_length if f.max_length is not None else TEXT_LENGTH_MAX
        if len(value) > length:
            return "too_long"
        # A pattern outside the safe subset (a field built around the registry check)
        # is never matched; nothing fits it.
        if (
            f.pattern is not None
            and value
            and (not safe(f.pattern, length) or not re.fullmatch(f.pattern, value))
        ):
            return "pattern_mismatch"
        return None
    if t == "multiline_text":
        if not isinstance(value, str):
            return "invalid"
        length = f.max_length if f.max_length is not None else MULTILINE_LENGTH_MAX
        return "too_long" if len(value) > length else None
    if t == "time_range":
        if not isinstance(value, Mapping) or set(value) != {"start", "end"}:
            return "invalid"
        # An end before the start crosses midnight (contract 1.1).
        if not all(isinstance(value[k], str) and _TIME.match(value[k]) for k in ("start", "end")):
            return "invalid_time"
        return None
    if t == "date":
        return _check_date(f, value, today)
    return "unsupported"


def from_module(f: Field, value: Any, today: dt.date) -> Any:
    """A value from the module, or None when it does not fit the declaration.

    Dates are checked without the window: an entry made last week may lie
    outside the window of today and is still the module's current value.
    """
    if f.type == "datetime":
        # No form offers it yet; an entry shows it.
        return value if wall_clock(value) is not None else None
    probe = replace(f, max_days=None) if f.type == "date" else f
    value = _from_wire(f, value)
    return value if validate(probe, value, today) is None else None


def _from_wire(f: Field, value: Any) -> Any:
    if f.type in ("choice",) and not isinstance(value, str):
        return token(value)
    if f.type in ("multi_choice", "ordered_multi_choice") and isinstance(value, list):
        return [token(v) for v in value]
    if f.type == "person":
        # Contract 1.1: a person is read as {"id": <sub>, "display": <name>}.
        pid = value.get("id") if isinstance(value, Mapping) else None
        return pid if isinstance(pid, str) else None
    return value


def person_display(value: Any) -> str | None:
    """The name a module sends with a person ({"id", "display"}), if any."""
    if isinstance(value, Mapping):
        display = value.get("display")
        if isinstance(display, str):
            return display
    return None


def to_module(f: Field, value: Any) -> Any:
    """A checked form value in the JSON type the module uses."""
    if value is None:
        return None
    if f.type == "choice" and f.wire != "str":
        return _to_wire(f.wire, value)
    if f.type in ("multi_choice", "ordered_multi_choice") and f.wire != "str":
        return [_to_wire(f.wire, v) for v in value]
    return value


def _to_wire(wire: str, text: str) -> Any:
    if wire == "int":
        return int(text)
    if wire == "bool":
        return text == "true"
    return text


# -- forms -------------------------------------------------------------------------


def form_name(group: str, key: str) -> str:
    return f"{group}.{key}"


def _one(form: Mapping[str, Sequence[str]], name: str) -> str:
    values = form.get(name) or []
    return values[-1].strip() if values else ""


def line_ends(text: str) -> str:
    """Browsers send the line breaks of a text area as CRLF; the module gets LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse_field_input(  # noqa: PLR0911
    group: str, f: Field, form: Mapping[str, Sequence[str]], today: dt.date
) -> tuple[Any, str | None]:
    name = form_name(group, f.key)
    t = f.type
    value: Any
    if t == "boolean":
        if f.bools is not None and len(f.bools) == 1:
            # Fixed by the module; the disabled box is not sent by the browser.
            return f.bools[0], None
        checked = bool(form.get(name))
        return checked, validate(f, checked, today)
    if t in ("choice", "person"):
        raw = _one(form, name)
        value = raw or None
    elif t == "multi_choice":
        picked = set(form.get(name) or [])
        known = _values(f)
        value = [v for v in known if v in picked]
        if picked - set(known):
            return value, "invalid_choice"
    elif t == "ordered_multi_choice":
        chosen = list(dict.fromkeys(form.get(name) or []))
        order = [v for v in dict.fromkeys(form.get(name + ".order") or []) if v in chosen]
        value = order + [v for v in chosen if v not in order]
    elif t == "integer":
        raw = _one(form, name)
        if not raw:
            value = None
        else:
            try:
                value = int(raw, 10)
            except ValueError:
                return raw, "not_a_number"
    elif t == "text":
        value = (form.get(name) or [""])[-1]
    elif t == "multiline_text":
        value = line_ends((form.get(name) or [""])[-1])
    elif t == "time_range":
        start, end = _one(form, name + ".start"), _one(form, name + ".end")
        if not start and not end:
            return None, None
        value = {"start": start, "end": end}
    elif t == "date":
        value = _one(form, name) or None
    else:
        return None, "unsupported"
    return value, validate(f, value, today)


def parse_form(
    group: str, fields: Sequence[Field], form: Mapping[str, Sequence[str]], today: dt.date
) -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for f in fields:
        value, error = parse_field_input(group, f, form, today)
        values[f.key] = value
        if error:
            errors[f.key] = error
    return values, errors


def raw_input(
    group: str, fields: Sequence[Field], form: Mapping[str, Sequence[str]]
) -> dict[str, Any]:
    """What the person typed, to show it again next to an error."""
    out: dict[str, Any] = {}
    for f in fields:
        name = form_name(group, f.key)
        if f.type == "time_range":
            out[f.key] = {"start": _one(form, name + ".start"), "end": _one(form, name + ".end")}
        elif f.type in ("multi_choice", "ordered_multi_choice"):
            out[f.key] = list(form.get(name) or [])
        elif f.type == "boolean":
            out[f.key] = bool(form.get(name))
        else:
            out[f.key] = (form.get(name) or [""])[-1]
    return out
