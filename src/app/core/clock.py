"""The wall-clock times of the module contract: `{"at": "YYYY-MM-DDTHH:MM[:SS]", "tz": zone}`,
and what stands beside a time in the hour that occurs twice."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from papaia_kit.ui.formats import FormatError, format_moment

ZONE_MAX = 64
AT = re.compile(r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$")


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


def offset_note(moment: dt.datetime, time_zone: str) -> str:
    """` (UTC+02:00)` where the clock of `time_zone` shows this time twice, because it goes back;
    else nothing."""
    try:
        local = moment.astimezone(ZoneInfo(time_zone))
    except OverflowError:
        return ""
    if local.replace(fold=0).utcoffset() == local.replace(fold=1).utcoffset():
        return ""
    return f" ({local:UTC%:z})"


@dataclass(frozen=True)
class Told:
    """A moment as a person reads it in her time zone."""

    iso: str
    day: str
    # With the offset where her clock shows this time twice.
    time: str
    stamp: str


def told(moment: dt.datetime, *, lang: str, time_zone: str) -> Told | None:
    """A time another service named, in the person's `time_zone`. None where the calendar ends
    before it gets there: `0001-01-01` often stands for "no date", `9999-12-31` for "no end"."""
    try:
        m = format_moment(moment, kind="log", lang=lang, time_zone=time_zone)
    except (OverflowError, FormatError):
        return None
    note = offset_note(moment, time_zone)
    return Told(m.iso, m.date, m.time + note, m.stamp + note)


def plain_day(day: dt.date, lang: str) -> str:
    """A date without a time. It is the same day in every time zone."""
    noon = dt.datetime(day.year, day.month, day.day, 12, tzinfo=dt.UTC)
    return format_moment(noon, kind="log", lang=lang, time_zone="UTC").date


def day_told(moment: dt.datetime, *, lang: str, time_zone: str) -> str:
    """The day of a moment for the person; the day as it was written where `told` has none."""
    known = told(moment, lang=lang, time_zone=time_zone)
    return known.day if known is not None else plain_day(moment.date(), lang)
