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

from app.core.registry import (
    MAX_OPTIONS,
    OPTION_TYPES,
    OPTION_VALUE,
    Field,
    Group,
    Option,
)
from app.core.text import TITLE_MAX, TextError, localized

_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class RuntimeWidening(ValueError):  # noqa: N818 - names what the module did, not a failure of ours
    """The module's answer goes beyond its declaration."""


# -- narrowing ---------------------------------------------------------------------


def _runtime_options(raw: object, f: Field) -> tuple[Option, ...]:
    if not isinstance(raw, list) or len(raw) > MAX_OPTIONS:
        raise RuntimeWidening(f"{f.key}: options must be a list of at most {MAX_OPTIONS}")
    declared = {o.value: o for o in f.options or ()}
    out: list[Option] = []
    for item in raw:
        value: object
        title_raw: object
        if isinstance(item, str):
            value, title_raw = item, None
        elif isinstance(item, Mapping):
            value, title_raw = item.get("value"), item.get("title")
        else:
            raise RuntimeWidening(f"{f.key}: option must be a value or a mapping")
        if not isinstance(value, str) or not OPTION_VALUE.match(value):
            raise RuntimeWidening(f"{f.key}: option value is not plain")
        if f.runtime_options:
            try:
                title = (
                    localized(title_raw, TITLE_MAX)
                    if title_raw is not None
                    else {"de": value, "en": value}
                )
            except TextError as exc:
                raise RuntimeWidening(f"{f.key}: option title: {exc}") from exc
            out.append(Option(value, title))
        else:
            if value not in declared:
                raise RuntimeWidening(f"{f.key}: option {value!r} was not declared")
            # Declared titles stay; the module cannot change the text at runtime.
            out.append(declared[value])
    if len({o.value for o in out}) != len(out):
        raise RuntimeWidening(f"{f.key}: duplicate option values")
    if f.options is not None:
        # Keep the declared order.
        order = {o.value: i for i, o in enumerate(f.options)}
        out.sort(key=lambda o: order[o.value])
    return tuple(out)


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
    if f.type == "text":
        length = _bound(raw.get("max_length"), f.key)
        if length is not None:
            if length < 1 or (f.max_length is not None and length > f.max_length):
                raise RuntimeWidening(f"{f.key}: max_length above the declaration")
            f = replace(f, max_length=length)
        return f
    if f.type == "date":
        days = _bound(raw.get("max_days"), f.key)
        if days is not None:
            if days < 0 or (f.max_days is not None and days > f.max_days):
                raise RuntimeWidening(f"{f.key}: max_days above the declaration")
            f = replace(f, max_days=days)
        return f
    raise RuntimeWidening(f"{f.key}: bounds for a {f.type} field")


def narrow_group(group: Group, runtime: object) -> tuple[Field, ...]:
    """The fields of `group` as the module's runtime answer narrows them."""
    if runtime is None:
        runtime = {}
    if not isinstance(runtime, Mapping):
        raise RuntimeWidening("runtime must be a mapping")
    options = runtime.get("options") or {}
    bounds = runtime.get("bounds") or {}
    if not isinstance(options, Mapping) or not isinstance(bounds, Mapping):
        raise RuntimeWidening("runtime options and bounds must be mappings")
    by_key = {f.key: f for f in group.fields}
    for key in [*options, *bounds]:
        if key not in by_key:
            raise RuntimeWidening(f"{key}: not a declared field")
    out: list[Field] = []
    for declared in group.fields:
        f = declared
        if f.key in options:
            if f.type not in OPTION_TYPES or not f.supported:
                raise RuntimeWidening(f"{f.key}: options for a {f.type} field")
            f = replace(f, options=_runtime_options(options[f.key], f))
        if f.key in bounds:
            f = _narrow_bounds(f, bounds[f.key])
        out.append(f)
    return tuple(out)


def editable(f: Field) -> bool:
    """A field the form can offer: supported and, for choices, with options."""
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
        return None if isinstance(value, bool) else "invalid"
    if t in ("choice", "person"):
        return None if isinstance(value, str) and value in _values(f) else "invalid_choice"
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
        if f.max_length is not None and len(value) > f.max_length:
            return "too_long"
        if f.pattern is not None and value and not re.fullmatch(f.pattern, value):
            return "pattern_mismatch"
        return None
    if t == "time_range":
        if not isinstance(value, Mapping) or set(value) != {"from", "to"}:
            return "invalid"
        start, end = value["from"], value["to"]
        if not all(isinstance(v, str) and _TIME.match(v) for v in (start, end)):
            return "invalid_time"
        return None if start < end else "invalid_range"
    if t == "date":
        return _check_date(f, value, today)
    return "unsupported"


def from_module(f: Field, value: Any, today: dt.date) -> Any:
    """A value from the module, or None when it does not fit the declaration.

    Dates are checked without the window: an entry made last week may lie
    outside the window of today and is still the module's current value.
    """
    probe = replace(f, max_days=None) if f.type == "date" else f
    return value if validate(probe, value, today) is None else None


# -- forms -------------------------------------------------------------------------


def form_name(group: str, key: str) -> str:
    return f"{group}.{key}"


def _one(form: Mapping[str, Sequence[str]], name: str) -> str:
    values = form.get(name) or []
    return values[-1].strip() if values else ""


def parse_field_input(  # noqa: PLR0911
    group: str, f: Field, form: Mapping[str, Sequence[str]], today: dt.date
) -> tuple[Any, str | None]:
    name = form_name(group, f.key)
    t = f.type
    if t == "boolean":
        return bool(form.get(name)), None
    if t in ("choice", "person"):
        raw = _one(form, name)
        value: Any = raw or None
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
    elif t == "time_range":
        start, end = _one(form, name + ".from"), _one(form, name + ".to")
        if not start and not end:
            return None, None
        value = {"from": start, "to": end}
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
            out[f.key] = {"from": _one(form, name + ".from"), "to": _one(form, name + ".to")}
        elif f.type in ("multi_choice", "ordered_multi_choice"):
            out[f.key] = list(form.get(name) or [])
        elif f.type == "boolean":
            out[f.key] = bool(form.get(name))
        else:
            out[f.key] = (form.get(name) or [""])[-1]
    return out
