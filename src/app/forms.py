"""From declaration and values to what one field template needs, and back.

A field's state is always held in the form's own shape (strings, lists, a
from/to pair), whether it comes from the module or from what the person just
typed, so a form shown again after an error keeps the input exactly.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Any
from zoneinfo import ZoneInfo

from papaia_kit.ui.formats import format_moment

from app.core.clock import wall_clock
from app.core.fields import editable, form_name, line_ends
from app.core.modules import Person
from app.core.registry import Field, Option
from app.core.text import pick


@dataclass
class PersonChoice:
    """The search of one person field: what was asked and what the module named."""

    query: str = ""
    # "" (not searched) | ok | too_short | rate_limited | unreachable | forbidden | refused
    status: str = ""
    persons: list[Person] = dc_field(default_factory=list)


@dataclass(frozen=True)
class Link:
    """An address of the module itself, shown as a button with the name of its field."""

    title: str
    href: str
    new_tab: bool


@dataclass
class FieldState:
    field: Field
    group: str
    id: str
    name: str
    title: str
    hint: str
    default_text: str
    value: Any
    disabled: bool
    error: str | None = None
    error_text: str = ""
    # Must be given before the form is sent (named "(required)", aria-required; PLT-61-A9).
    required: bool = False
    options: list[Option] = dc_field(default_factory=list)
    # Person fields: the search and the sentence that reports its result.
    search: PersonChoice | None = None
    search_text: str = ""
    # The module's value as text, for a field that is not editable.
    text: str = ""
    # That text is an address of the module itself (app.core.own_surface).
    link: Link | None = None

    @property
    def anchor(self) -> str:
        """The element an error link jumps to."""
        t = self.field.type
        if t == "time_range":
            return f"{self.id}-start"
        if t == "person":
            return f"{self.id}-q"
        if t in ("multi_choice", "ordered_multi_choice") or (t == "choice" and self.radios):
            first = self.rows[0][0].value if self.rows else ""
            return f"{self.id}-{first}" if first else self.id
        return self.id

    @property
    def radios(self) -> bool:
        # Radios for a short list known at installation; a list the module names
        # at runtime may be long, so it is a select.
        return (
            self.field.type == "choice"
            and not self.field.runtime_options
            and len(self.options) <= 6  # noqa: PLR2004
        )

    @property
    def rows(self) -> list[tuple[Option, bool]]:
        """Options with their checked state, in the order to show them."""
        t = self.field.type
        if t == "ordered_multi_choice":
            by_value = {o.value: o for o in self.options}
            order = [v for v in self.value.get("order", []) if v in by_value]
            order += [o.value for o in self.options if o.value not in order]
            checked = set(self.value.get("checked", []))
            return [(by_value[v], v in checked) for v in order]
        if t == "multi_choice":
            chosen = set(self.value or [])
            return [(o, o.value in chosen) for o in self.options]
        return [(o, o.value == self.value) for o in self.options]

    @property
    def describedby(self) -> str:
        ids = []
        if self.field.type == "date" and self.field.max_days is not None:
            ids.append(f"{self.id}-limit")
        if self.hint or self.default_text:
            ids.append(f"{self.id}-hint")
        if self.error:
            ids.append(f"{self.id}-error")
        if self.search_text:
            ids.append(f"{self.id}-found")
        return " ".join(ids)


def typed_to_form(f: Field, value: Any) -> Any:  # noqa: PLR0911
    t = f.type
    if t == "boolean":
        return bool(value)
    if t == "ordered_multi_choice":
        chosen = list(value) if isinstance(value, list) else []
        rest = [o.value for o in f.options or () if o.value not in chosen]
        return {"order": chosen + rest, "checked": chosen}
    if t == "multi_choice":
        return list(value) if isinstance(value, list) else []
    if t == "time_range":
        if isinstance(value, Mapping):
            return {"start": str(value.get("start", "")), "end": str(value.get("end", ""))}
        return {"start": "", "end": ""}
    if value is None:
        return ""
    return str(value)


def _day(value: str, lang: str) -> str:
    try:
        moment = dt.datetime.combine(dt.date.fromisoformat(value), dt.time(12), dt.UTC)
    except ValueError:
        return value
    return format_moment(moment, kind="log", lang=lang, time_zone="UTC").date


def moment_text(value: object, lang: str, time_zone: str) -> str:
    """A wall-clock time of the module as the person reads it in her `time_zone`.

    An hour that occurs twice, when the clocks go back, is never passed off as certain. If the
    module's clock showed it, the contract has no word for which of the two is meant: where that
    makes a difference for the person, she sees the module's time with its zone. If her own clock
    shows it twice, the offset stands with it. What no calendar holds in both zones is no text."""
    found = wall_clock(value)
    try:
        return "" if found is None else _moment_text(*found, lang, time_zone)
    except OverflowError:
        return ""


def _moment_text(moment: dt.datetime, zone_name: str, lang: str, time_zone: str) -> str:

    def stamp(at: dt.datetime, zone: str) -> str:
        return format_moment(at, kind="log", lang=lang, time_zone=zone).stamp

    shown = stamp(moment, time_zone)
    if moment.utcoffset() != moment.replace(fold=1).utcoffset():
        if shown == stamp(moment.replace(fold=1), time_zone):
            return shown
        return f"{stamp(moment, zone_name)} ({zone_name})"
    local = moment.astimezone(ZoneInfo(time_zone))
    if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
        return f"{shown} ({local:UTC%:z})"
    return shown


def value_text(f: Field, value: Any, lang: str, _: Callable[[str], str], *, time_zone: str) -> str:
    """A value of the module as text, for entries and for fields nobody can change here."""
    if f.type == "boolean":
        return _("Yes") if value else _("No")
    if f.type == "date":
        return _day(str(value), lang)
    if f.type == "datetime":
        return moment_text(value, lang, time_zone)
    if f.options:
        titles: dict[str, str] = {o.value: pick(o.title, lang) for o in f.options}
        if isinstance(value, list):
            return ", ".join(titles.get(str(x), str(x)) for x in value)
        return titles.get(str(value), str(value))
    if isinstance(value, Mapping):
        return f"{value.get('start', '')}–{value.get('end', '')}"
    return str(value)


def submitted(group: str, f: Field, form: Mapping[str, Sequence[str]]) -> Any:
    name = form_name(group, f.key)
    t = f.type
    if t == "boolean":
        return bool(form.get(name))
    if t == "ordered_multi_choice":
        return {
            "order": list(form.get(name + ".order") or []),
            "checked": list(form.get(name) or []),
        }
    if t == "multi_choice":
        return list(form.get(name) or [])
    if t == "time_range":
        return {
            "start": (form.get(name + ".start") or [""])[-1],
            "end": (form.get(name + ".end") or [""])[-1],
        }
    text = (form.get(name) or [""])[-1]
    return line_ends(text) if t == "multiline_text" else text


def move(state: Any, value: str, direction: str) -> Any:
    """Move one option of an ordered choice up or down (no script needed)."""
    order = list(state.get("order", []))
    if value not in order:
        return state
    i = order.index(value)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(order):
        order[i], order[j] = order[j], order[i]
    return {**state, "order": order}


def default_text(f: Field, lang: str, _: Callable[[str], str]) -> str:
    if not f.has_default or f.default is None:
        return ""
    d = f.default
    titles = {o.value: pick(o.title, lang) for o in f.options or ()}
    if f.type == "boolean":
        shown = _("on") if d else _("off")
    elif f.type == "choice":
        shown = titles.get(d, str(d))
    elif f.type in ("multi_choice", "ordered_multi_choice"):
        shown = ", ".join(titles.get(v, str(v)) for v in d) or _("none")
    elif f.type == "time_range":
        shown = f"{d.get('start', '')}–{d.get('end', '')}"
    else:
        shown = str(d)
    return _("Default: %(value)s") % {"value": shown}


def error_text(
    code: str, f: Field | None, _: Callable[[str], str], message: str | None = None
) -> str:
    """The area's own text for an error code. A module's `message` is added as
    plain text when the area does not know the code (contract 3.4)."""
    messages = {
        "required": _("Please fill in this field."),
        "duplicate": _("Each option may be chosen only once."),
        "unknown_person": _("This person is not known."),
        "choose_person": _("Please search for a person and choose one."),
        "query_too_short": _("Please enter at least 2 characters."),
        "invalid": _("This value is not valid."),
        "too_long": _("This text is too long."),
        "pattern_mismatch": _("This text contains characters that are not allowed here."),
        "out_of_range": _("This number is outside the allowed range."),
        "not_a_number": _("Please enter a whole number."),
        "invalid_choice": _("Please choose one of the offered options."),
        "invalid_date": _("Please enter a date."),
        "in_past": _("The date must not lie in the past."),
        "too_far": _("The date lies too far ahead."),
        "invalid_time": _("Please enter both times as hours and minutes."),
        "unsupported": _("This setting can only be changed in the module."),
    }
    if code in messages:
        return messages[code]
    # A code the area does not know: shown with its code; the module's message,
    # if any, only as text.
    text = _("The module rejected the value (code: %(code)s).") % {"code": code}
    return f"{text} {message}" if message else text


def search_text(choice: PersonChoice, _: Callable[[str], str]) -> str:
    """The sentence a screen reader hears after a search (role=status)."""
    if choice.status == "ok":
        n = len(choice.persons)
        if n == 0:
            return _("No person found.")
        if n == 1:
            return _("1 person found.")
        return _("%(n)d persons found.") % {"n": n}
    return {
        "too_short": _("Please enter at least 2 characters."),
        "rate_limited": _("Too many searches. Please wait a moment and try again."),
        "unreachable": _("The module did not answer. Please try again later."),
        "forbidden": _("The module offers no persons to choose from here."),
        "refused": _("The module offers no persons to choose from here."),
    }.get(choice.status, "")


def field_states(
    group: str,
    fields: Sequence[Field],
    values: Mapping[str, Any] | None,
    lang: str,
    _: Callable[[str], str],
    *,
    writable: bool,
    time_zone: str,
    errors: Mapping[str, str] | None = None,
    messages: Mapping[str, str] | None = None,
    id_prefix: str = "",
    from_form: bool = False,
    searches: Mapping[str, PersonChoice] | None = None,
    required: Collection[str] = (),
) -> list[FieldState]:
    errors = errors or {}
    messages = messages or {}
    searches = searches or {}
    out: list[FieldState] = []
    for f in fields:
        raw = (values or {}).get(f.key)
        base = f"{group}--{id_prefix}{f.key}"
        if from_form:
            value = (values or {}).get(f.key, typed_to_form(f, None))
        else:
            value = typed_to_form(f, (values or {}).get(f.key))
        code = errors.get(f.key)
        choice = (searches.get(f.key) or PersonChoice()) if f.type == "person" else None
        out.append(
            FieldState(
                field=f,
                group=group,
                id=base,
                name=form_name(group, f.key),
                title=pick(f.title, lang),
                hint=pick(f.hint, lang),
                default_text=default_text(f, lang, _),
                value=value,
                disabled=not (writable and editable(f)),
                error=code,
                error_text=error_text(code, f, _, messages.get(f.key)) if code else "",
                required=f.key in required,
                text="" if raw is None else value_text(f, raw, lang, _, time_zone=time_zone),
                options=list(f.options or ()),
                search=choice,
                search_text=search_text(choice, _) if choice is not None else "",
            )
        )
    return out
