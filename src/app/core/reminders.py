"""The reminders of the person as the page 'Erinnerungen' shows them (MF-15; ME-06, ME-48).

The reminders come from the collection with role `reminders` of a module of
contract version 2 (the assistant). Each item is read into a fixed shape: the
text as plain text, the due time as a wall-clock time in the reminder's own
zone, the repetition, the detailed state, the kind, and the delivery. Anything
outside the contract leaves the reminder out; nothing a module sends is ever
marked safe, the templates escape every value.

Every time is written with the kit's formats (pattern 9, Ä-31): a time a
reminder comes carries its weekday, in the zone of the reminder. A new or
changed time is read from a plain form without any language model (ASS-47):
a date and a time, or one of three quick choices.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from papaia_kit.ui.formats import FormatError, Moment, format_moment

from app.core import reminder_states
from app.core.memory import check_text, plain_text
from app.core.modules import ITEM_ID
from app.core.registry import Group, Module, Registry

ROLE = "reminders"
# The assistant keeps at most 200 open reminders and the ended ones for 30 days;
# the page reads them all in pages of 100.
PAGE_SIZE = 100
MAX_PAGES = 10
TEXT_MAX = 500
MAX_DAYS = 366
ZONE_MAX = 64
ETAG = re.compile(r'^(?:W/)?"[!#-~]{1,250}"$')
AT = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME = re.compile(r"^\d{2}:\d{2}$")
DAYS = ("mo", "tu", "we", "th", "fr", "sa", "su")
FORMS = ("none", "daily", "weekdays", "weekly", "monthly")
QUICK = ("custom", "in_1h", "tomorrow_9", "next_monday_9")
TRIGGERS = ("zeit", "anlass")
CHANNELS = ("chat", "mail")
# Marks where the time stands in a translated sentence; never part of a text.
_SLOT = "\x00"


@dataclass(frozen=True)
class Reminder:
    id: str
    text: str
    due: dt.datetime | None
    tz: str
    repeat: Mapping[str, Any]
    status: str
    trigger: str
    delivered_at: dt.datetime | None
    channel: str | None
    late: bool
    etag: str | None
    operations: frozenset[str]

    @property
    def row(self) -> reminder_states.Row:
        return reminder_states.row(self.status)

    @property
    def known(self) -> bool:
        return self.status in reminder_states.TABLE

    @property
    def lines(self) -> list[str]:
        return self.text.split("\n")

    @property
    def name(self) -> str:
        """The reminder in one line, cut to the first 120 characters (dialog)."""
        return " ".join(self.text.split())[:120]

    def offers(self, action: str) -> bool:
        if action == "change" and self.trigger != "zeit":
            # A reminder on arrival has no time to change; it is only cancelled.
            return False
        return reminder_states.allowed(self.status, action, self.operations)

    @property
    def repeats(self) -> bool:
        return bool(self.repeat.get("form", "none") != "none")


@dataclass(frozen=True)
class Line:
    """One sentence of a card; `moment` stands between `before` and `after`."""

    before: str
    moment: Moment | None = None
    after: str = ""
    with_time: bool = True
    warning: bool = False


def source(registry: Registry, hidden: set[str]) -> tuple[Module, Group] | None:
    """The module and collection that hold the person's reminders, if any."""
    for module in registry.modules:
        if module.api < 2 or module.module in hidden:  # noqa: PLR2004 - contract generation
            continue
        for group in module.groups:
            if is_reminders(group):
                return module, group
    return None


def is_reminders(group: Group) -> bool:
    return group.role == ROLE and group.collection


def text_max(group: Group) -> int:
    f = next((f for f in group.fields if f.key == "text"), None)
    if f is None or f.max_length is None:
        return TEXT_MAX
    return min(f.max_length, TEXT_MAX)


def max_days(group: Group) -> int:
    f = next((f for f in group.fields if f.key == "due"), None)
    if f is None or f.max_days is None:
        return MAX_DAYS
    return min(f.max_days, MAX_DAYS)


def option_title(group: Group, key: str, value: str, lang: str) -> str:
    f = next((f for f in group.fields if f.key == key), None)
    for o in (f.options or ()) if f else ():
        if o.value == value:
            return o.title.get(lang) or next(iter(o.title.values()), value)
    return value


def zone(raw: object) -> ZoneInfo | None:
    if not isinstance(raw, str) or not 0 < len(raw) <= ZONE_MAX or raw != raw.strip():
        return None
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def wall_clock(raw: object) -> tuple[dt.datetime, str] | None:
    """A contract `datetime` value as a moment in its zone, or None when it does not fit."""
    if not isinstance(raw, Mapping) or set(raw) != {"at", "tz"}:
        return None
    z, at = zone(raw["tz"]), raw["at"]
    match = AT.match(at) if isinstance(at, str) else None
    if z is None or match is None:
        return None
    try:
        y, mo, d, h, mi, s = (int(p or 0) for p in match.groups())
        return dt.datetime(y, mo, d, h, mi, s, tzinfo=z), str(raw["tz"])
    except ValueError:
        return None


def _repeat(raw: object) -> Mapping[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    form = raw.get("form")
    keys = set(raw)
    if form in ("none", "daily", "weekdays") and keys == {"form"}:
        return {"form": form}
    days = raw.get("weekdays")
    weekly = form == "weekly" and keys == {"form", "weekdays"} and isinstance(days, list)
    if weekly and days and all(d in DAYS for d in days) and len(set(days)) == len(days):
        return {"form": form, "weekdays": [d for d in DAYS if d in days]}
    day = raw.get("month_day")
    monthly = form == "monthly" and keys == {"form", "month_day"}
    if monthly and isinstance(day, int) and not isinstance(day, bool) and 1 <= day <= 31:  # noqa: PLR2004
        return {"form": form, "month_day": day}
    return None


def parse(raw: object, group: Group) -> Reminder | None:  # noqa: PLR0911
    """One item of the collection in the page's shape, or None when it does not fit."""
    if not isinstance(raw, Mapping):
        return None
    iid, fields = raw.get("id"), raw.get("fields")
    if not isinstance(iid, str) or not ITEM_ID.match(iid) or iid in (".", ".."):
        return None
    if raw.get("state") not in ("active", "ended", "expired") or not isinstance(fields, Mapping):
        return None
    text = fields.get("text")
    if not isinstance(text, str) or len(text) > text_max(group):
        return None
    due = wall_clock(fields.get("due"))
    repeat = _repeat(fields.get("repeat", {"form": "none"}))
    status, trigger = fields.get("status"), fields.get("trigger", "zeit")
    if due is None or repeat is None or not isinstance(status, str) or len(status) > 64:  # noqa: PLR2004
        return None
    if trigger not in TRIGGERS:
        return None
    delivered = wall_clock(fields.get("delivered_at")) if "delivered_at" in fields else None
    channel = fields.get("channel")
    ops = raw.get("operations")
    allowed = set(group.operations)
    if isinstance(ops, list):
        allowed &= {o for o in ops if isinstance(o, str)}
    etag = raw.get("etag")
    return Reminder(
        id=iid,
        text=plain_text(text),
        due=due[0],
        tz=due[1],
        repeat=repeat,
        status=status,
        trigger=str(trigger),
        delivered_at=delivered[0] if delivered else None,
        channel=channel if channel in CHANNELS else None,
        late=fields.get("late") is True,
        etag=etag if isinstance(etag, str) and ETAG.match(etag) else None,
        operations=frozenset(allowed),
    )


def parse_all(listed: list[Any], group: Group) -> list[Reminder]:
    return [r for r in (parse(raw, group) for raw in listed) if r is not None]


# -- sentences ---------------------------------------------------------------------------


def moment(at: dt.datetime, tz: str, lang: str, kind: str = "reminder") -> Moment | None:
    try:
        return format_moment(at, kind=kind, lang=lang, time_zone=tz)
    except FormatError:
        return None


def sentence_line(
    sentence: str, m: Moment | None, *, with_time: bool = True, **values: str
) -> Line:
    text = sentence % {**values, "when": _SLOT}
    before, _, after = text.partition(_SLOT)
    return Line(before, m, after, with_time)


def repeat_sentence(repeat: Mapping[str, Any], _: Callable[[str], str]) -> str:
    form = repeat.get("form")
    if form == "daily":
        return _("Every day")
    if form == "weekdays":
        return _("Every working day, Monday to Friday")
    if form == "monthly":
        return _("Every month on day %(day)s") % {"day": repeat.get("month_day")}
    if form == "weekly":
        names = {
            "mo": _("Monday"),
            "tu": _("Tuesday"),
            "we": _("Wednesday"),
            "th": _("Thursday"),
            "fr": _("Friday"),
            "sa": _("Saturday"),
            "su": _("Sunday"),
        }
        days = [names[d] for d in repeat.get("weekdays", ())]
        joined = (
            days[0]
            if len(days) == 1
            else _("%(days)s and %(last)s")
            % {
                "days": ", ".join(days[:-1]),
                "last": days[-1],
            }
        )
        return _("Every %(days)s") % {"days": joined}
    return ""


def card_lines(  # noqa: C901, PLR0912
    r: Reminder, group: Group, module_title: str, lang: str, _: Callable[[str], str]
) -> list[Line]:
    """The sentences of a card after the display table (d&a 2.7)."""
    out: list[Line] = []
    kind = r.row.sentence
    occasion = r.trigger == "anlass"
    if occasion and r.row.group == reminder_states.PLANNED:
        out.append(Line(option_title(group, "trigger", "anlass", lang)))
        out.append(Line(_("Checked about every 5 minutes.")))
    if kind == "due" and not occasion and r.due is not None:
        out.append(sentence_line(_("Comes on %(when)s"), moment(r.due, r.tz, lang)))
    elif kind == "held":
        out.append(Line(_("Held because the authorisation is missing."), warning=True))
    elif kind == "due_now":
        out.append(Line(_("Being delivered right now.")))
    elif kind == "delivered" and r.delivered_at is not None:
        channel = option_title(group, "channel", r.channel, lang) if r.channel else ""
        sentence = (
            _("Delivered on %(when)s via %(channel)s") if channel else _("Delivered on %(when)s")
        )
        out.append(sentence_line(sentence, moment(r.delivered_at, r.tz, lang), channel=channel))
    elif kind == "delivered":
        out.append(Line(_("Delivered.")))
    elif kind == "done":
        out.append(Line(_("Done.")))
    elif kind == "cancelled":
        out.append(Line(_("Cancelled.")))
    elif kind == "lapsed" and r.due is not None:
        out.append(
            sentence_line(
                _("Did not happen by %(when)s"), moment(r.due, r.tz, lang), with_time=False
            )
        )
    elif kind == "unknown":
        out.append(
            Line(_("State unknown. Open the reminder in %(module)s.") % {"module": module_title})
        )
    if r.late and r.due is not None and kind == "delivered":
        out.append(
            sentence_line(
                _("Delivered late; was due on %(when)s."), moment(r.due, r.tz, lang, "log")
            )
        )
    if r.repeats:
        out.append(Line(repeat_sentence(r.repeat, _)))
    return out


# -- the form of a new or changed reminder ---------------------------------------------


@dataclass
class Draft:
    """What the form holds: as typed, and the moment and repetition read from it."""

    text: str = ""
    when: str = "custom"
    date: str = ""
    time: str = ""
    repeat: str = "none"
    weekdays: list[str] = field(default_factory=list)
    month_day: str = ""
    at: dt.datetime | None = None
    errors: dict[str, str] = field(default_factory=dict)

    def due(self, tz: str) -> dict[str, str]:
        assert self.at is not None  # noqa: S101 - only called on a checked draft
        return {"at": self.at.strftime("%Y-%m-%dT%H:%M"), "tz": tz}

    def repetition(self) -> dict[str, Any]:
        if self.repeat == "weekly":
            return {"form": "weekly", "weekdays": [d for d in DAYS if d in self.weekdays]}
        if self.repeat == "monthly":
            return {"form": "monthly", "month_day": int(self.month_day)}
        return {"form": self.repeat}


def draft_of(r: Reminder) -> Draft:
    """The form of a stored reminder: its values in its own zone."""
    local = r.due.astimezone(ZoneInfo(r.tz)) if r.due else None
    return Draft(
        text=r.text,
        date=local.date().isoformat() if local else "",
        time=local.strftime("%H:%M") if local else "",
        repeat=str(r.repeat.get("form", "none")),
        weekdays=list(r.repeat.get("weekdays", [])),
        month_day=str(r.repeat.get("month_day", "")),
    )


def _quick(when: str, now: dt.datetime) -> dt.datetime:
    if when == "in_1h":
        later = now + dt.timedelta(hours=1)
        rounded = later.replace(second=0, microsecond=0)
        return rounded + dt.timedelta(minutes=1) if rounded < later else rounded
    days = 1 if when == "tomorrow_9" else 7 - now.weekday()
    day = now.date() + dt.timedelta(days=days)
    return dt.datetime(day.year, day.month, day.day, 9, 0, tzinfo=now.tzinfo)


def _typed_moment(date: str, time: str, z: ZoneInfo) -> dt.datetime | None:
    """A typed date and time as a real wall-clock time in `z`; None for a skipped hour."""
    if not DATE.match(date) or not TIME.match(time):
        return None
    try:
        naive = dt.datetime.fromisoformat(f"{date}T{time}")
    except ValueError:
        return None
    aware = naive.replace(tzinfo=z)
    if aware.astimezone(dt.UTC).astimezone(z).replace(tzinfo=None) != naive:
        return None
    return aware


def check(  # noqa: C901, PLR0912
    form: Mapping[str, list[str]], *, now: dt.datetime, tz: str, limit: int, days: int
) -> Draft:
    """Read the form; `errors` names each field that does not fit (nothing is sent then).

    `now` is aware; the moment is read as a wall-clock time in `tz`."""
    z = ZoneInfo(tz)
    first = {k: (v[0] if v else "") for k, v in form.items() if k != "weekdays"}
    d = Draft(
        when=first.get("when", "custom"),
        date=first.get("date", "").strip(),
        time=first.get("time", "").strip(),
        repeat=first.get("repeat", "none"),
        weekdays=list(form.get("weekdays", [])),
        month_day=first.get("month_day", "").strip(),
    )
    d.text, code = check_text(first.get("text", ""), limit)
    if code is not None:
        d.errors["text"] = code
    local_now = now.astimezone(z)
    if d.when != "custom":
        d.at = _quick(d.when, local_now)
        d.date, d.time = d.at.date().isoformat(), d.at.strftime("%H:%M")
    elif not d.date or not d.time:
        d.errors["due"] = "required"
    else:
        d.at = _typed_moment(d.date, d.time, z)
        if d.at is None:
            d.errors["due"] = "invalid"
    if d.at is not None and d.at <= local_now:
        d.errors["due"] = "past"
    elif d.at is not None and d.at > local_now + dt.timedelta(days=days):
        d.errors["due"] = "too_far"
    if d.repeat == "weekly" and not d.weekdays:
        d.errors["repeat"] = "weekdays"
    if d.repeat == "monthly" and not (
        d.month_day.isdigit() and 1 <= int(d.month_day) <= 31  # noqa: PLR2004
    ):
        d.errors["repeat"] = "month_day"
    return d
