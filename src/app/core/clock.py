"""The wall-clock times of the module contract: `{"at": "YYYY-MM-DDTHH:MM[:SS]", "tz": zone}`,
and what stands beside a time in the hour that occurs twice."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
    local = moment.astimezone(ZoneInfo(time_zone))
    if local.replace(fold=0).utcoffset() == local.replace(fold=1).utcoffset():
        return ""
    return f" ({local:UTC%:z})"
