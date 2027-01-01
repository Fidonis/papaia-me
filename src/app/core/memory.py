"""The memory of the person as the page 'Gedächtnis' shows it (MF-14; ME-03, ME-04, ME-05).

The entries come from the collection with role `memory` of a module of contract
version 2 (the assistant). Each entry is read from the module's item into a
fixed shape: the text as plain text, the label, the origin and the expiry.
Anything outside the contract leaves the entry out; nothing a module sends is
ever marked safe, the templates escape every value.

The label is shown as a sentence, never as its value (d&a 2.3, RE-68). The area
knows the entries only for the request: nothing here is kept or logged.
"""

from __future__ import annotations

import datetime as dt
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from papaia_kit.ui.formats import FormatError, format_moment

from app.core import memory_place
from app.core.modules import ETAG, ITEM_ID
from app.core.registry import Group, Module, Registry

ROLE = "memory"
# Entries per page of the list (MF-14); the contract allows 1 to 100.
PAGE_SIZE = 50
# Pages the area reads at most to find one entry by its address.
LOOKUP_PAGES = 40
LOOKUP_SIZE = 100
QUERY_MIN, QUERY_MAX = 2, 64
# An entity tag in quotes, as the modules send it; nothing else goes into If-Match.
TEXT_MAX = 4000
# The first characters of an entry that name it in the deletion dialog (MF-14).
NAME_MAX = 120
LABELS = ("persoenlich", "quelle", "raum", "oeffentlich")
ORIGIN_KINDS = ("conversation", "me", "module")
ORIGIN_BY = ("person", "assistant", "module")
TITLE_MAX = 200
_CONTROL = {"Cc", "Cf", "Co", "Cs", "Cn"}


@dataclass(frozen=True)
class Origin:
    kind: str
    by: str
    at: dt.datetime | None
    title: str


@dataclass(frozen=True)
class MemoryEntry:
    id: str
    text: str
    label: str | None
    origin: Origin | None
    expires: dt.date | None
    etag: str | None
    can_update: bool
    can_delete: bool

    @property
    def locked(self) -> bool:
        """The module no longer lets the entry be changed: it is not used any more
        because the person may no longer see its source (d&a 2.4)."""
        return not self.can_update and self.can_delete

    @property
    def lines(self) -> list[str]:
        return self.text.split("\n")

    @property
    def name(self) -> str:
        """The entry in one line, cut to the first 120 characters (MF-14 dialog)."""
        return " ".join(self.text.split())[:NAME_MAX]


def source(registry: Registry, hidden: set[str]) -> tuple[Module, Group] | None:
    """The module and collection of an add-on that hold the person's memory, if any.

    Only a collection with role `memory` of a module of version 2 counts; one add-on
    keeps such a memory (the assistant). The memory of the platform has pages of its
    own and is not one of them."""
    for module in registry.modules:
        if module.api < 2 or module.module in hidden:  # noqa: PLR2004 - contract generation
            continue
        if module.module == memory_place.MODULE:
            continue
        for group in module.groups:
            if group.role == ROLE and group.collection:
                return module, group
    return None


def is_memory(group: Group) -> bool:
    return group.role == ROLE and group.collection


def text_max(group: Group) -> int:
    field = next((f for f in group.fields if f.key == "text"), None)
    if field is None or field.max_length is None:
        return TEXT_MAX
    return min(field.max_length, TEXT_MAX)


def plain_text(raw: str) -> str:
    """Line breaks kept, every other control or format character removed."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in _CONTROL
    ).strip()


def check_text(raw: str, limit: int) -> tuple[str, str | None]:
    """The text a person typed and the error code, or None when it fits."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return text, "required"
    if len(text) > limit:
        return text, "too_long"
    if any(ch not in "\n\t" and unicodedata.category(ch) in _CONTROL for ch in text):
        return text, "control"
    return text, None


def _stamp(raw: object) -> dt.datetime | None:
    if not isinstance(raw, str) or len(raw) > 40:  # noqa: PLR2004
        return None
    try:
        at = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def _origin(raw: object) -> Origin | None:
    if not isinstance(raw, Mapping):
        return None
    src = raw.get("source")
    kind = src.get("kind") if isinstance(src, Mapping) else None
    by = raw.get("created_by")
    if kind not in ORIGIN_KINDS or by not in ORIGIN_BY:
        return None
    title = src.get("title") if isinstance(src, Mapping) else None
    shown = " ".join(plain_text(title).split())[:TITLE_MAX] if isinstance(title, str) else ""
    return Origin(str(kind), str(by), _stamp(raw.get("created_at")), shown)


def _date(raw: object) -> dt.date | None:
    if not isinstance(raw, str) or len(raw) != 10:  # noqa: PLR2004
        return None
    try:
        return dt.date.fromisoformat(raw)
    except ValueError:
        return None


def parse_entry(raw: object, group: Group) -> MemoryEntry | None:
    """One item of the collection in the area's shape, or None when it does not fit."""
    if not isinstance(raw, Mapping):
        return None
    iid = raw.get("id")
    fields = raw.get("fields")
    if not isinstance(iid, str) or not ITEM_ID.match(iid) or iid in (".", ".."):
        return None
    # "ended": the assistant locked the entry; the person still sees and deletes it.
    if raw.get("state") not in ("active", "ended") or not isinstance(fields, Mapping):
        return None
    text = fields.get("text")
    if not isinstance(text, str) or len(text) > text_max(group):
        return None
    ops = raw.get("operations")
    allowed = set(group.operations)
    if isinstance(ops, list):
        allowed &= {o for o in ops if isinstance(o, str)}
    label = fields.get("label")
    etag = raw.get("etag")
    return MemoryEntry(
        id=iid,
        text=plain_text(text),
        label=label if label in LABELS else None,
        origin=_origin(fields.get("origin")),
        expires=_date(fields.get("expires")),
        etag=etag if isinstance(etag, str) and ETAG.fullmatch(etag) else None,
        can_update="update" in allowed,
        can_delete="delete" in allowed,
    )


def parse_entries(listed: list[Any], group: Group) -> list[MemoryEntry]:
    out = []
    for raw in listed:
        entry = parse_entry(raw, group)
        if entry is not None:
            out.append(entry)
    return out


def label_sentence(entry: MemoryEntry, _: Callable[[str], str]) -> str:
    """The label as the sentence of the display table (d&a 2.3, RE-68)."""
    if entry.locked:
        return _("No longer used, because you may no longer see the source.")
    return {
        "persoenlich": _("Only for you"),
        "quelle": _("Only as long as you may see the source"),
        "raum": _("For everyone in the room"),
        "oeffentlich": _("May be used everywhere"),
    }.get(entry.label or "", "")


def day(at: dt.date, lang: str) -> str:
    """A date as the kit writes it (pattern 9). It is the same day in every time zone."""
    moment = dt.datetime(at.year, at.month, at.day, 12, tzinfo=dt.UTC)
    try:
        return format_moment(moment, kind="log", lang=lang, time_zone="UTC").date
    except FormatError:
        return at.isoformat()


def weekday_date(at: dt.datetime, lang: str, time_zone: str) -> str:
    try:
        m = format_moment(at, kind="due", lang=lang, time_zone=time_zone)
    except FormatError:
        return at.date().isoformat()
    return f"{m.weekday}{m.weekday_separator}{m.date}" if m.weekday else m.date


def origin_sentences(
    entry: MemoryEntry, lang: str, _: Callable[[str], str], *, time_zone: str
) -> list[str]:
    """Where and when the entry was remembered, and by whom (MF-14)."""
    o = entry.origin
    if o is None:
        return []
    out = []
    when = weekday_date(o.at, lang, time_zone) if o.at is not None else ""
    if when and o.kind == "conversation" and o.title:
        out.append(
            _("Remembered on %(date)s in the conversation “%(title)s”")
            % {"date": when, "title": o.title}
        )
    elif when and o.kind == "conversation":
        out.append(_("Remembered on %(date)s in a conversation") % {"date": when})
    elif when and o.kind == "me":
        out.append(_("Remembered on %(date)s in My area") % {"date": when})
    elif when:
        out.append(_("Remembered on %(date)s") % {"date": when})
    if o.by == "assistant":
        out.append(_("Remembered by the assistant without being asked."))
    return out
