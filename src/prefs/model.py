"""Fields of a preference record and their rules (architecture D-02, modul-me MF-12).

Every value is checked here before it is stored: closed sets for channels,
language and appearance, the allowed waiting times, quiet hours with days and
times, IANA time zone names and one welcome key per surface. Unknown fields
are refused. Errors name nothing of the submitted values.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import cache
from importlib import resources
from typing import Any

CHANNELS = ("chat_window", "mail")
DEFAULT_CHANNELS = CHANNELS
FALLBACK_NONE = "none"
FALLBACK_AFTER = (2, 5, 10, 30, 60)
DAYS = ("mo", "di", "mi", "do", "fr", "sa", "so")
LOCALES = ("de", "en", "browser")
APPEARANCES = ("light", "dark", "system")

# Order of the fields in every answer.
FIELDS = (
    "preferred_channel",
    "fallback_channel",
    "fallback_after",
    "quiet_hours",
    "time_zone",
    "locale",
    "appearance",
    "welcome_seen",
)
# What a service account with `prefs-read` may read (D-02, RE-09, change Ä-13):
# the notification fields and the time zone, never locale, appearance or welcome_seen.
NOTIFICATION_FIELDS = (
    "preferred_channel",
    "fallback_channel",
    "fallback_after",
    "quiet_hours",
    "time_zone",
)
MAX_SELECTION_LENGTH = 256
QUIET_HOURS_KEYS = frozenset({"enabled", "start", "end", "days"})
MAX_TIME_ZONE_LENGTH = 64
MAX_WELCOME_KEYS = 32

_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_SURFACE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SEEN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# The clients of the surfaces are named papaia-<surface> (naming register).
_SURFACE_CLIENT = re.compile(r"papaia-([a-z][a-z0-9-]{0,31})")

Preferences = dict[str, Any]


class InvalidPreferencesError(ValueError):
    """The submitted change breaks a rule; `fields` names the fields, never the values."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__("invalid preference fields: " + ", ".join(sorted(fields)))
        self.fields = sorted(fields)


class ForeignWelcomeKeyError(PermissionError):
    """A surface tried to set the welcome hint of another surface (RE-44)."""


class FieldNotReadableError(PermissionError):
    """A reader asked for a field outside the notification fields (PLT-84-A3 (b), (c))."""


@cache
def _time_zones() -> frozenset[str]:
    # The IANA names of the pinned tzdata package, not the files of the host:
    # a host's zoneinfo folder may hold entries such as `localtime` (Debian).
    names = resources.files("tzdata").joinpath("zones").read_text(encoding="utf-8")
    return frozenset(names.split())


def valid_time_zone(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= MAX_TIME_ZONE_LENGTH and value in _time_zones()
    )


def valid_time(value: object) -> bool:
    """A wall-clock time `HH:MM` of quiet hours."""
    return isinstance(value, str) and _TIME.fullmatch(value) is not None


def defaults(*, channel: str, time_zone: str) -> Preferences:
    """Values of a person who never saved anything (modul-me MF-12 table)."""
    other = next(c for c in CHANNELS if c != channel)
    return {
        "preferred_channel": channel,
        "fallback_channel": other,
        "fallback_after": 10,
        "quiet_hours": {"enabled": False, "start": "20:00", "end": "07:00", "days": list(DAYS)},
        "time_zone": time_zone,
        "locale": "browser",
        "appearance": "system",
        "welcome_seen": {},
    }


def parse_disabled_channels(raw: str) -> frozenset[str]:
    """The channels the operator switched off: a comma list of channel names (ME-07-A7).

    Empty means none. An unknown, repeated or empty name is refused, so a typo
    stops the start instead of leaving a channel on.
    """
    if not raw.strip():
        return frozenset()
    names = [name.strip() for name in raw.split(",")]
    if any(name not in CHANNELS for name in names) or len(set(names)) != len(names):
        raise ValueError("PREFS_DISABLED_CHANNELS names a channel more than once or not at all")
    return frozenset(names)


def channel_states(
    disabled: frozenset[str], no_address: frozenset[str] = frozenset()
) -> list[dict[str, str]]:
    """Every channel with its state, in the order of CHANNELS (`GET /api/v1/channels`).

    The reason is `operator` for a channel the operator switched off and `no_address`
    for mail while Mein Bereich has no https address for the link a mail carries.
    """
    states: list[dict[str, str]] = []
    for c in CHANNELS:
        if c in disabled:
            states.append({"channel": c, "state": "disabled", "reason": "operator"})
        elif c in no_address:
            states.append({"channel": c, "state": "disabled", "reason": "no_address"})
        else:
            states.append({"channel": c, "state": "enabled"})
    return states


def effective_channel(values: Mapping[str, Any], disabled: frozenset[str]) -> str:
    """The channel messages take now: the preferred one, else the fallback, else none.

    The stored choice stays as the person made it; only the effect changes
    while the operator keeps a channel switched off (ME-07-A7).
    """
    for name in ("preferred_channel", "fallback_channel"):
        channel = values.get(name)
        if channel in CHANNELS and channel not in disabled:
            return str(channel)
    return FALLBACK_NONE


def newly_disabled(
    before: Mapping[str, Any], after: Mapping[str, Any], disabled: frozenset[str]
) -> list[str]:
    """Channel fields the change sets to a switched-off channel they did not hold before."""
    return [
        name
        for name in ("preferred_channel", "fallback_channel")
        if after.get(name) in disabled and after.get(name) != before.get(name)
    ]


def surface_of(azp: str) -> str | None:
    """The welcome key a client may write: `papaia-<surface>` writes `<surface>`."""
    match = _SURFACE_CLIENT.fullmatch(azp)
    return match.group(1) if match else None


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _quiet_hours(value: object) -> bool:
    if not isinstance(value, Mapping) or set(value) != QUIET_HOURS_KEYS:
        return False
    days = value["days"]
    return (
        isinstance(value["enabled"], bool)
        and all(valid_time(value[k]) for k in ("start", "end"))
        and value["start"] != value["end"]
        and isinstance(days, list)
        and all(isinstance(d, str) and d in DAYS for d in days)
        and len(set(days)) == len(days)
        and (bool(days) or not value["enabled"])
    )


def _welcome_seen(value: object) -> bool:
    if not isinstance(value, Mapping) or not 0 < len(value) <= MAX_WELCOME_KEYS:
        return False
    for key, seen in value.items():
        if not (isinstance(key, str) and _SURFACE.fullmatch(key)):
            return False
        if not (isinstance(seen, str) and _SEEN.fullmatch(seen)):
            return False
        try:
            datetime.strptime(seen, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        except ValueError:
            return False
    return True


_RULES = {
    "preferred_channel": lambda v: v in CHANNELS,
    "fallback_channel": lambda v: v in (*CHANNELS, FALLBACK_NONE),
    "fallback_after": lambda v: _is_int(v) and v in FALLBACK_AFTER,
    "quiet_hours": _quiet_hours,
    "time_zone": valid_time_zone,
    "locale": lambda v: v in LOCALES,
    "appearance": lambda v: v in APPEARANCES,
    "welcome_seen": _welcome_seen,
}


def parse_change(body: object, *, azp: str) -> Preferences:
    """Check a submitted change: a non-empty object of known, valid fields.

    `welcome_seen` may only carry the key of the writing surface (RE-44).
    """
    if not isinstance(body, Mapping) or not body:
        raise InvalidPreferencesError(["$"])
    unknown = [name for name in body if name not in _RULES]
    if unknown:
        raise InvalidPreferencesError(["$"])
    bad = [name for name, value in body.items() if not _RULES[name](value)]
    if bad:
        raise InvalidPreferencesError(bad)
    change = {name: _copy(value) for name, value in body.items()}
    if "welcome_seen" in change and set(change["welcome_seen"]) != {surface_of(azp)}:
        raise ForeignWelcomeKeyError("a surface writes only its own welcome key")
    return change


def _copy(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return list(value)
    return value


def merge(current: Preferences, change: Preferences) -> Preferences:
    """The record after the change; `welcome_seen` keeps the keys of other surfaces."""
    merged: Preferences = {name: _copy(value) for name, value in current.items()}
    for name, value in change.items():
        if name == "welcome_seen":
            merged[name] = {**merged[name], **value}
        else:
            merged[name] = value
    if merged["fallback_channel"] == merged["preferred_channel"]:
        raise InvalidPreferencesError(["fallback_channel"])
    return merged


def notification_selection(raw: str | None) -> tuple[str, ...]:
    """The fields a reader asks for with `fields=<a>,<b>`; all of them without it.

    A name outside the notification fields, known or not, is refused alike, so
    the answer never tells which other attributes exist. A repeated name or an
    over-long list is malformed input.
    """
    if raw is None:
        return NOTIFICATION_FIELDS
    if len(raw) > MAX_SELECTION_LENGTH:
        raise InvalidPreferencesError(["fields"])
    names = raw.split(",")
    if any(name not in NOTIFICATION_FIELDS for name in names):
        raise FieldNotReadableError("only notification fields and the time zone are readable")
    if len(set(names)) != len(names):
        raise InvalidPreferencesError(["fields"])
    return tuple(name for name in NOTIFICATION_FIELDS if name in names)


def changed_fields(before: Preferences, after: Preferences) -> list[str]:
    return [name for name in FIELDS if before.get(name) != after.get(name)]


def load(stored: Mapping[str, Any], fallback: Preferences) -> Preferences:
    """A stored record with the defaults for fields it does not hold yet."""
    return {name: _copy(stored[name]) if name in stored else fallback[name] for name in FIELDS}
