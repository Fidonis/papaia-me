"""Checks that no guarded value stands in an audit row, a response or a log.

A guarded value (a stored preference, a note text, an id) is searched field by
field in the parsed data instead of as a substring of serialized text: a row's
own timestamp, a random id or a default may hold the same characters by chance
(`20:00` in `2026-11-25T20:00:01.000Z`, run 45659994380).

A string leaf or a dict key holds a guarded value when it equals it, holds it
JSON-quoted or holds it as a whole word: not preceded or followed by a letter,
digit or underscore where the value itself starts or ends with one. Only short
values and values a clock can write (digits and `:-.+/TZ`, such as `20:00` or a
date) need the whole word; any other value fails anywhere in a string, as part
of a longer word too (`CemYilmaz`). A guarded value written in JSON quotes
(`'"writer"'`) stands for that exact string.
A guarded date (`2026-10-01`) fails inside a timestamp too
(`2026-10-01T05:00:00+00:00`), and a guarded instant (`2026-10-01T00:00:00Z`)
fails in every spelling of the same instant (fraction, offset, minutes only,
another zone), anywhere outside a time field.
Timestamp fields (the `date-time` fields of `papaia.audit/1`, or the fields a
caller names, as top-level names or as paths such as `$.meta.at`) must be
strict timestamps; a value then holds only the clock's digits and separators,
so only a guarded instant equal to the field's instant fails there.
Limit: any other timestamp (a nested one the caller does not name, a time in
plain log text such as `2026-11-25 20:07:01`) is an ordinary string, so a short
clock-like guarded value (`07:00`) can match inside it; callers that guard such
a value freeze the clock (the `frozen_clock` and `frozen_audit_time` fixtures).
Failure messages name the field path, never the value.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Iterator
from datetime import UTC, datetime
from functools import cache
from typing import Any

from papaia_kit.audit import audit_schema

Guarded = str | int | float

# The strict form of a `papaia.audit/1` time and the RFC 3339 forms other
# records use: UTC, optional fraction, nothing before or after.
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|\+00:00)"
)
_WORD = re.compile(r"\w")
# Values a clock or a random id may write by chance: compared as whole words.
_CLOCK_LIKE = re.compile(r"[0-9:.+/ TZ-]+")
_SHORT = 4
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Any spelling of an instant: date, `T` or a space, minutes, optional seconds,
# fraction and zone (none means UTC).
_INSTANT = re.compile(
    r"(?<![0-9])([0-9]{4}-[0-9]{2}-[0-9]{2})[T ]([0-9]{2}:[0-9]{2})"
    r"(:[0-9]{2}(?:[.,][0-9]{1,9})?)?(Z|[+-][0-9]{2}:?[0-9]{2})?(?![0-9])"
)


@cache
def _audit_time_fields() -> frozenset[str]:
    body = audit_schema()["$defs"]["body"]["properties"]
    return frozenset(
        name
        for name, spec in body.items()
        if isinstance(spec, dict) and spec.get("format") == "date-time"
    )


def audit_time_fields() -> frozenset[str]:
    """The top-level fields of a `papaia.audit/1` row that hold a timestamp."""
    return _audit_time_fields()


def is_timestamp(text: str) -> bool:
    """True when `text` is one strict UTC timestamp that exists in the calendar."""
    if _TIMESTAMP.fullmatch(text) is None:
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return False
    return True


def _instant(match: re.Match[str]) -> datetime | None:
    date, minutes, seconds, zone = match.groups()
    seconds = (seconds or ":00").replace(",", ".")
    if "." in seconds:
        whole, fraction = seconds.split(".")
        seconds = f"{whole}.{fraction[:6]:0<6}"
    zone = "+00:00" if zone in (None, "Z") else zone
    if ":" not in zone:
        zone = f"{zone[:3]}:{zone[3:]}"
    try:
        return datetime.fromisoformat(f"{date}T{minutes}{seconds}{zone}").astimezone(UTC)
    except ValueError:
        return None


def _instants(text: str) -> Iterator[datetime]:
    for match in _INSTANT.finditer(text):
        instant = _instant(match)
        if instant is not None:
            yield instant


def _pattern(value: str) -> re.Pattern[str]:
    before = r"(?<!\w)" if _WORD.match(value[0]) else ""
    after = r"(?!\w)" if _WORD.match(value[-1]) else ""
    if _DATE.fullmatch(value):
        # A date also stands as the date part of a timestamp (`2026-10-01T05:00`).
        after = r"(?=T[0-9]|(?!\w))"
    return re.compile(before + re.escape(value) + after)


class _Value:
    """One guarded value and the ways it may stand in a string."""

    def __init__(self, index: int, value: Guarded) -> None:
        if isinstance(value, bool) or not isinstance(value, str | int | float):
            raise TypeError(f"guarded value no. {index} is not a string or a number")
        if isinstance(value, str) and not value.strip():
            raise ValueError(f"guarded value no. {index} is empty")
        self.index = index
        self.number = None if isinstance(value, str) else value
        text = value if isinstance(value, str) else json.dumps(value)
        exact = len(text) >= 2 and text[0] == text[-1] == '"'  # noqa: PLR2004
        self.text = json.loads(text) if exact else text
        quoted = {json.dumps(self.text), json.dumps(self.text, ensure_ascii=False)}
        self._patterns = [re.compile(re.escape(q)) for q in quoted]
        if not exact:
            word = len(self.text) <= _SHORT or _CLOCK_LIKE.fullmatch(self.text) is not None
            self._patterns.append(_pattern(self.text) if word else re.compile(re.escape(self.text)))
        whole = _INSTANT.fullmatch(self.text)
        self.instant = None if whole is None else _instant(whole)

    def in_string(self, text: str) -> bool:
        if text == self.text:
            return True
        if any(p.search(text) for p in self._patterns):
            return True
        return self.instant is not None and any(i == self.instant for i in _instants(text))

    def in_timestamp(self, text: str) -> bool:
        """True when a strict timestamp field equals this value or its instant."""
        return text == self.text or (
            self.instant is not None and any(i == self.instant for i in _instants(text))
        )

    def is_number(self, leaf: int | float) -> bool:
        return self.number is not None and leaf == self.number or json.dumps(leaf) == self.text


def _time_paths(time_fields: Collection[str]) -> frozenset[str]:
    return frozenset(name if name.startswith("$") else f"$.{name}" for name in time_fields)


def _key_path(path: str, key: str, n: int, guarded: bool) -> str:
    if guarded:
        return f"{path}{{key {n}}}"
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        return f"{path}.{key}"
    return f"{path}{{key {n}}}"


def _hits(
    node: Any,
    path: str,
    values: list[_Value],
    allow: Collection[str],
    time_fields: Collection[str],
) -> Iterator[str]:
    if path in allow:
        return
    if isinstance(node, dict):
        for n, (key, child) in enumerate(node.items()):
            key_text = str(key)
            guarded = any(v.in_string(key_text) for v in values)
            child_path = _key_path(path, key_text, n, guarded)
            if guarded:
                yield f"{child_path} (a key)"
            yield from _hits(child, child_path, values, allow, time_fields)
    elif isinstance(node, list | tuple):
        for i, child in enumerate(node):
            yield from _hits(child, f"{path}[{i}]", values, allow, time_fields)
    elif isinstance(node, str):
        if path in _time_paths(time_fields):
            if not is_timestamp(node):
                yield f"{path} (not a strict timestamp)"
            elif any(v.in_timestamp(node) for v in values):
                yield path
        elif any(v.in_string(node) for v in values):
            yield path
    elif (
        isinstance(node, int | float)
        and not isinstance(node, bool)
        and any(v.is_number(node) for v in values)
    ):
        yield path


def value_hits(
    data: Any,
    values: Iterable[Guarded],
    *,
    allow: Collection[str] = (),
    time_fields: Collection[str] | None = None,
) -> list[str]:
    """The field paths of `data` that hold one of `values` (see the module docstring)."""
    guarded = [_Value(n, v) for n, v in enumerate(values)]
    if not guarded:
        raise ValueError("no guarded value given")
    fields = audit_time_fields() if time_fields is None else time_fields
    return list(_hits(data, "$", guarded, allow, fields))


def assert_values_absent(
    row: Any,
    values: Iterable[Guarded],
    *,
    allow: Collection[str] = (),
    time_fields: Collection[str] | None = None,
    what: str = "row",
) -> None:
    """Fail if a parsed `row` holds one of `values` in a field, a nested item or a key.

    `allow` names field paths (`$.sub`) where a guarded value may stand;
    `time_fields` the timestamp fields, as top-level names or as paths
    (default: the top-level ones of `papaia.audit/1`). The message names the paths, never the value.
    """
    hits = value_hits(row, values, allow=allow, time_fields=time_fields)
    if hits:
        raise AssertionError(f"a guarded value in the {what} at {', '.join(hits)}")


def _segments(line: str) -> Iterator[tuple[str, Any]]:
    """Plain text and embedded JSON objects or arrays of one log line, in order."""
    decoder = json.JSONDecoder()
    position, start = 0, 0
    while position < len(line):
        if line[position] in "{[":
            try:
                parsed, end = decoder.raw_decode(line, position)
            except ValueError:
                position += 1
                continue
            if isinstance(parsed, dict | list):
                yield "text", line[start:position]
                yield "json", parsed
                position = start = end
                continue
        position += 1
    yield "text", line[start:]


def assert_values_absent_in_text(
    text: str,
    values: Iterable[Guarded],
    *,
    time_fields: Collection[str] | None = None,
    what: str = "text",
) -> None:
    """Fail if a log, a page or a message holds one of `values` as a whole word.

    JSON objects inside a line (an audit row in the log) are checked field by
    field; the rest of the line word by word. The message names the line and
    the field path, never the value.
    """
    guarded = [_Value(n, v) for n, v in enumerate(values)]
    if not guarded:
        raise ValueError("no guarded value given")
    fields = audit_time_fields() if time_fields is None else time_fields
    hits: list[str] = []
    for number, line in enumerate(text.splitlines() or [text], start=1):
        for kind, part in _segments(line):
            if kind == "json":
                hits += [f"line {number} {p}" for p in _hits(part, "$", guarded, (), fields)]
            elif any(v.in_string(part) for v in guarded):
                hits.append(f"line {number}")
    if hits:
        raise AssertionError(f"a guarded value in the {what} at {', '.join(hits)}")
