"""The memory of the platform (core service `papaia-memory`) as the area reads it.

The core renders the service like any other module: a declaration of contract
version 2 in the registry and a catalog entry of kind `me` that names its
address and audience. This module adds what the contract's group routes do not
cover: the preview of what a model reads, the proposals, and the entries of the
company and of teams (`/api/shared`, beside the base path of the entry).

Every answer is foreign content. It is read into the fixed shapes below, and an
answer with one row outside its shape is refused as a whole: a list that claims
to show exactly what a model knows never leaves something out without a word.
Nothing here is kept or logged; the templates escape every value.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from app.auth.session import Session
from app.core.memory import plain_text
from app.core.modules import ETAG, PAGE_TOKEN, Answer, ModuleClient, WriteResult
from app.core.registry import Module
from app.core.text import TITLE_MAX

CONTRACT = 2
# The settings group and the two lists of the person (contract version 2 routes).
LEARNING, ENTRIES, PROPOSALS = "learning", "memory", "proposals"
# What she said about the company or a team, while it waits for others to say the same.
CONTRIBUTIONS = "contributions"
GATHER = ("off", "review", "auto")
COMPANY = "company"
VIEWS = ("chat", "work")
KINDS = ("fact", "rule")
SCOPES = ("all", *VIEWS)
LEVELS = ("company", "team", "person", "module")
MODES = ("ask", "silent", "off")
CLASSES = ("internal", "public", "confidential")
TEXT_MAX = 500
PAGE_SIZE = 50
# The service keeps at most 100 entries and 50 proposals of a person.
LOOKUP_SIZE, LOOKUP_PAGES = 100, 3
# Before it stores a text the service lets a model check its topic, which takes longer
# than the two seconds of every other call. A repeat with the form's key is safe.
CHECK_SECONDS = 20.0
# The service keeps more than the area's usual bounds allow: up to 600 suggestions for one
# team, the entries of every team of a person, and a history without an end.
MAX_ROWS = 5000
MAX_BYTES = 4 * 1024 * 1024
_SHOWN_MAX = 4 * TEXT_MAX
_ID = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_SCOPE = re.compile(r"^[A-Za-z0-9-]{1,64}\Z")
_DAY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
# Marks of emoji the service takes out of a text before it compares and stores it.
_DROPPED = dict.fromkeys((0x200C, 0x200D, 0xFE0E, 0xFE0F))
_BREAKS = re.compile(r"[ \t]*[\r\n\t  \x0b\x0c\x85]+[ \t]*")

log = logging.getLogger(__name__)


class ShapeError(ValueError):
    """An answer outside its shape; names the place, never a value."""


def valid_id(raw: str) -> bool:
    """An id as the service gives them; nothing else becomes part of an address."""
    return _ID.match(raw) is not None


def valid_scope(raw: str) -> bool:
    """A team by its id, or the company."""
    return _SCOPE.match(raw) is not None


# -- shapes -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    """One line a model reads."""

    text: str
    kind: str
    level: str
    binding: bool
    team: str


@dataclass(frozen=True)
class Preview:
    entries: tuple[Line, ...]
    left_out: tuple[Line, ...]


@dataclass(frozen=True)
class Item:
    """An entry or a proposal of the person."""

    id: str
    etag: str
    text: str
    kind: str
    scope: str
    # me: typed in here; said: she asked for it in a conversation; learned: noticed.
    origin: str
    at: dt.datetime
    can_update: bool
    can_delete: bool
    # The last day of a learned entry nobody confirmed; None for one that stays.
    expires: dt.date | None = None
    # The text of the entry a proposal takes the place of.
    instead_of: str = ""
    # The text of the entry that agreeing to the proposal as it is deletes, with its history.
    removes: str = ""

    @property
    def fields(self) -> dict[str, str]:
        return {"text": self.text, "kind": self.kind, "scope": self.scope}


@dataclass(frozen=True)
class ItemPage:
    items: tuple[Item, ...]
    next: str | None


@dataclass(frozen=True)
class Learning:
    etag: str
    enabled: bool
    mode: str
    modules_off: tuple[str, ...]
    # Whether what she says about the company and her teams adds to what they know; None
    # where the service has no such switch.
    contribute: bool | None = None

    @property
    def values(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "learning": self.mode,
            "modules_off": list(self.modules_off),
            **({} if self.contribute is None else {"contribute": self.contribute}),
        }

    def on(self, view: str) -> bool:
        return self.enabled and view not in self.modules_off


@dataclass(frozen=True)
class Overview:
    learning: Learning
    count: int
    etag: str
    proposals: int


@dataclass(frozen=True)
class SharedEntry:
    id: str
    etag: str
    version: int
    text: str
    kind: str
    binding: bool
    data_class: str
    at: dt.datetime
    # Came about by itself; the day it ends unless an editor saves it.
    gathered_until: dt.date | None = None


@dataclass(frozen=True)
class Version:
    entry: SharedEntry
    withdrawn: bool
    # None for what came about by itself, and once the author's data is erased.
    author: str | None
    approved_by: str | None


@dataclass(frozen=True)
class Suggestion:
    id: str
    # member: an idea of a member; change: a change that waits for a second person;
    # gathered: what several members said, without who they were.
    source: str
    mine: bool
    text: str
    kind: str
    binding: bool
    data_class: str
    entry_id: str | None
    withdraws: bool
    at: dt.datetime
    scope: str = ""
    # The entry changed since: the change can no longer be approved.
    stale: bool = False
    # Somebody said otherwise, or an entry does.
    contested: bool = False


@dataclass(frozen=True)
class Team:
    id: str
    name: str
    path: str
    can_edit: bool = False
    entries: tuple[SharedEntry, ...] = ()

    def above(self, known: Iterable[Team]) -> str:
        """The groups above the team, so two teams of one name can be told apart; a group
        the person does not know by name is shown as its path names it."""
        names = {t.path: t.name for t in known}
        parts = self.path.strip("/").split("/")
        paths = ["/" + "/".join(parts[:i]) for i in range(1, len(parts))]
        return " › ".join(names.get(p) or p.rpartition("/")[2] for p in paths)


@dataclass(frozen=True)
class Installation:
    """What the operator switched on; None where the service does not say."""

    personal: bool | None = None
    learning: bool | None = None
    # How knowledge of the company and of teams comes about by itself.
    gather_company: str = "off"
    gather_team: str = "off"

    @property
    def gathers(self) -> bool:
        return bool(self.learning and self.personal) and (
            self.gather_company != "off" or self.gather_team != "off"
        )


@dataclass(frozen=True)
class Contribution:
    id: str
    etag: str
    text: str
    expires: dt.date


@dataclass(frozen=True)
class Mine:
    company_on: bool
    company: tuple[SharedEntry, ...]
    teams: tuple[Team, ...]
    also_editable: tuple[Team, ...]
    suggestions: tuple[Suggestion, ...]
    installation: Installation = Installation()


@dataclass(frozen=True)
class Scope:
    """One team as an editor sees it."""

    team: Team
    four_eyes: bool
    entries: tuple[SharedEntry, ...]
    suggestions: tuple[Suggestion, ...]
    characters: int
    max_entries: int
    max_characters: int


@dataclass(frozen=True)
class Read[T]:
    """What a read brought: a value, or why there is none."""

    # ok | unreachable | invalid | forbidden | missing
    status: str
    value: T | None = None


# -- reading an answer into its shape -------------------------------------------------------


def _mapping(raw: object, where: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise ShapeError(where)
    return raw


def _rows(raw: object, where: str) -> list[Any]:
    if not isinstance(raw, list) or len(raw) > MAX_ROWS:
        raise ShapeError(where)
    return raw


def _one_of(raw: object, options: tuple[str, ...], where: str) -> str:
    if not isinstance(raw, str) or raw not in options:
        raise ShapeError(where)
    return raw


def _flag(raw: object, where: str) -> bool:
    if not isinstance(raw, bool):
        raise ShapeError(where)
    return raw


def _known(raw: object, where: str) -> bool | None:
    """A switch the service may leave out: None is unknown, not off."""
    return None if raw is None else _flag(raw, where)


def _number(raw: object, where: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw < 10**9:
        raise ShapeError(where)
    return raw


def _match(raw: object, pattern: re.Pattern[str], where: str) -> str:
    if not isinstance(raw, str) or not pattern.fullmatch(raw):
        raise ShapeError(where)
    return raw


def _text(raw: object, where: str, limit: int = _SHOWN_MAX) -> str:
    if not isinstance(raw, str) or len(raw) > limit:
        raise ShapeError(where)
    return " ".join(plain_text(raw).split())


def _time(raw: object, where: str) -> dt.datetime:
    try:
        at = dt.datetime.fromisoformat(raw) if isinstance(raw, str) and len(raw) <= 40 else None  # noqa: PLR2004
    except ValueError:
        at = None
    if at is None or at.tzinfo is None:
        raise ShapeError(where)
    return at


def _day(raw: object, where: str) -> dt.date:
    if not isinstance(raw, str) or not _DAY.match(raw):
        raise ShapeError(where)
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise ShapeError(where) from exc


def _line(raw: object) -> Line:
    row = _mapping(raw, "preview line")
    team = row.get("team")
    return Line(
        text=_text(row.get("text"), "text"),
        kind=_one_of(row.get("kind"), KINDS, "kind"),
        level=_one_of(row.get("level"), LEVELS, "level"),
        binding=_flag(row.get("binding"), "binding"),
        team=_text(team, "team", TITLE_MAX * 4) if team is not None else "",
    )


def _preview(body: Mapping[str, Any]) -> Preview:
    return Preview(
        tuple(_line(r) for r in _rows(body.get("entries"), "entries")),
        tuple(_line(r) for r in _rows(body.get("left_out"), "left_out")),
    )


def _item(raw: object) -> Item:
    row = _mapping(raw, "item")
    fields = _mapping(row.get("fields"), "fields")
    origin = _mapping(fields.get("origin"), "origin")
    source = _mapping(origin.get("source"), "source")
    kind = _one_of(source.get("kind"), ("me", "conversation"), "source kind")
    by = _one_of(origin.get("created_by"), ("person", "assistant"), "created_by")
    operations = _rows(row.get("operations"), "operations")
    expires, instead_of = fields.get("expires"), fields.get("instead_of")
    removes = fields.get("removes")
    return Item(
        id=_match(row.get("id"), _ID, "id"),
        etag=_match(row.get("etag"), ETAG, "etag"),
        text=_text(fields.get("text"), "text"),
        kind=_one_of(fields.get("kind"), KINDS, "kind"),
        scope=_one_of(fields.get("scope"), SCOPES, "scope"),
        origin="me" if kind == "me" else "said" if by == "person" else "learned",
        at=_time(origin.get("created_at"), "created_at"),
        can_update="update" in operations,
        can_delete="delete" in operations,
        expires=_day(expires, "expires") if expires is not None else None,
        instead_of=_text(instead_of, "instead_of") if instead_of is not None else "",
        removes=_text(removes, "removes") if removes is not None else "",
    )


def item_of(result: WriteResult) -> Item | None:
    """The entry a write answers with, or None when it named none the area can read."""
    try:
        return _item(result.item)
    except ShapeError:
        return None


def _items(body: Mapping[str, Any]) -> ItemPage:
    token = body.get("next_page_token")
    return ItemPage(
        tuple(_item(r) for r in _rows(body.get("items"), "items")),
        _match(token, PAGE_TOKEN, "next_page_token") if token is not None else None,
    )


def _learning(raw: object) -> Learning:
    group = _mapping(raw, "learning")
    values = _mapping(group.get("values"), "values")
    off = _rows(values.get("modules_off"), "modules_off")
    return Learning(
        etag=_match(group.get("etag"), ETAG, "etag"),
        enabled=_flag(values.get("enabled"), "enabled"),
        mode=_one_of(values.get("learning"), MODES, "learning"),
        modules_off=tuple(_one_of(m, VIEWS, "modules_off") for m in off),
        contribute=_known(values.get("contribute"), "contribute"),
    )


def _contributions(body: Mapping[str, Any]) -> tuple[Contribution, ...]:
    rows = []
    for raw in _rows(body.get("items"), "items"):
        row = _mapping(raw, "item")
        fields = _mapping(row.get("fields"), "fields")
        rows.append(
            Contribution(
                id=_match(row.get("id"), _ID, "id"),
                etag=_match(row.get("etag"), ETAG, "etag"),
                text=_text(fields.get("text"), "text"),
                expires=_day(fields.get("expires"), "expires"),
            )
        )
    return tuple(rows)


def _overview(body: Mapping[str, Any]) -> Overview:
    if body.get("contract") != CONTRACT:
        raise ShapeError("contract")
    groups = _mapping(body.get("groups"), "groups")
    entries = _mapping(groups.get(ENTRIES), "memory")
    proposals = _mapping(groups.get(PROPOSALS), "proposals")
    return Overview(
        learning=_learning(groups.get(LEARNING)),
        count=_number(entries.get("count"), "count"),
        etag=_match(entries.get("etag"), ETAG, "etag"),
        proposals=_number(proposals.get("count"), "count"),
    )


def _shared(raw: object) -> SharedEntry:
    row = _mapping(raw, "entry")
    return SharedEntry(
        id=_match(row.get("id"), _ID, "id"),
        etag=_match(row.get("etag"), ETAG, "etag"),
        version=_number(row.get("version"), "version"),
        text=_text(row.get("text"), "text"),
        kind=_one_of(row.get("kind"), KINDS, "kind"),
        binding=_flag(row.get("binding"), "binding"),
        data_class=_one_of(row.get("data_class"), CLASSES, "data_class"),
        at=_time(row.get("changed_at"), "changed_at"),
        gathered_until=_day(row.get("expires"), "expires") if row.get("gathered") else None,
    )


def _entries(raw: object) -> tuple[SharedEntry, ...]:
    return tuple(_shared(r) for r in _rows(raw, "entries"))


def _suggestion(raw: object) -> Suggestion:
    # `from` is the account of another person; the page never shows it.
    row = _mapping(raw, "suggestion")
    entry, scope = row.get("entry_id"), row.get("scope")
    return Suggestion(
        id=_match(row.get("id"), _ID, "id"),
        source=_one_of(row.get("source"), ("member", "change", "gathered"), "source"),
        mine=_flag(row.get("mine"), "mine"),
        text=_text(row.get("text"), "text"),
        kind=_one_of(row.get("kind"), KINDS, "kind"),
        binding=_flag(row.get("binding"), "binding"),
        data_class=_one_of(row.get("data_class"), CLASSES, "data_class"),
        entry_id=_match(entry, _ID, "entry_id") if entry is not None else None,
        withdraws=_flag(row.get("withdraws"), "withdraws"),
        at=_time(row.get("created_at"), "created_at"),
        scope=_match(scope, _SCOPE, "scope") if scope is not None else "",
        stale=bool(_known(row.get("stale"), "stale")),
        contested=bool(_known(row.get("contested"), "contested")),
    )


def _suggestions(raw: object) -> tuple[Suggestion, ...]:
    return tuple(_suggestion(r) for r in _rows(raw, "suggestions"))


def _team(raw: object) -> Team:
    row = _mapping(raw, "team")
    return Team(
        id=_match(row.get("id"), _SCOPE, "id"),
        name=_text(row.get("name"), "name", TITLE_MAX * 4) or "–",
        path=_text(row.get("path"), "path", 1000),
        can_edit=_flag(row.get("can_edit", False), "can_edit"),
        entries=_entries(row.get("entries", [])),
    )


def _mine(body: Mapping[str, Any]) -> Mine:
    company = _mapping(body.get("company"), "company")
    installed = _mapping(body.get("installation", {}), "installation")
    gather = _mapping(installed.get("gather", {}), "gather")
    return Mine(
        company_on=_flag(company.get("on"), "on"),
        company=_entries(company.get("entries")),
        teams=tuple(_team(r) for r in _rows(body.get("teams"), "teams")),
        also_editable=tuple(_team(r) for r in _rows(body.get("also_editable"), "also_editable")),
        suggestions=_suggestions(body.get("suggestions")),
        installation=Installation(
            personal=_known(installed.get("personal"), "personal"),
            learning=_known(installed.get("learning"), "learning"),
            gather_company=_one_of(gather.get("company", "off"), GATHER, "gather"),
            gather_team=_one_of(gather.get("team", "off"), GATHER, "gather"),
        ),
    )


def _scope(body: Mapping[str, Any], team: Team) -> Scope:
    limits = _mapping(body.get("limits"), "limits")
    return Scope(
        team=team,
        four_eyes=_flag(body.get("four_eyes"), "four_eyes"),
        entries=_entries(body.get("entries")),
        suggestions=_suggestions(body.get("suggestions")),
        characters=_number(body.get("characters"), "characters"),
        max_entries=_number(limits.get("entries"), "limits"),
        max_characters=_number(limits.get("characters"), "limits"),
    )


def _version(raw: object) -> Version:
    row = _mapping(raw, "version")
    author, approved = row.get("author"), row.get("approved_by")
    return Version(
        entry=_shared(row),
        withdrawn=_flag(row.get("withdrawn"), "withdrawn"),
        author=_text(author, "author") if author is not None else None,
        approved_by=_text(approved, "approved_by") if approved is not None else None,
    )


def _shaped[T](answer: Answer, read: Callable[[Mapping[str, Any]], T]) -> Read[T]:
    if answer.status != "ok":
        return Read(answer.status)
    try:
        return Read("ok", read(answer.body))
    except ShapeError as exc:
        # The place only; a ShapeError never carries a value of the answer.
        log.warning("memory answer outside its shape at %s", exc)
        return Read("invalid")


# -- what a person types ----------------------------------------------------------------------


def one_line(raw: str) -> str:
    """An entry is one line: a line break of the text field becomes a space. Any other
    character reaches the service as typed, which names what it does not take."""
    return _BREAKS.sub(" ", raw).strip()


def same_text(typed: str, shown: str) -> bool:
    """Whether the service may take `typed` for the text that is shown as `shown`: it
    drops some marks, and the area shows any run of spaces as one. Errs towards yes."""

    def compared(text: str) -> str:
        composed = unicodedata.normalize("NFC", plain_text(text.translate(_DROPPED)))
        return " ".join(composed.split())

    return compared(typed) == compared(shown)


def typed_text(raw: str) -> tuple[str, str | None]:
    text = one_line(raw)
    if not text:
        return text, "required"
    return text, "too_long" if len(text) > TEXT_MAX else None


# -- the calls ---------------------------------------------------------------------------------


class MemoryService:
    """Every call to the service for one person, through the area's module client: the
    exchanged token, the bounds, the correlation id and the audit row are its."""

    def __init__(self, client: ModuleClient, session: Session, module: Module) -> None:
        self.client, self.session, self.module = client, session, module
        self.base = module.endpoint.base_path.rstrip("/")
        self.shared = self.base.rpartition("/")[0] + "/shared"

    async def _get(self, op: str, path: str) -> Answer:
        return await self.client.ask(self.session, self.module, op, path, limit=MAX_BYTES)

    async def _post(
        self,
        op: str,
        path: str,
        key: str,
        *,
        body: Any = None,
        etag: str | None = None,
        method: str = "POST",
    ) -> WriteResult:
        checked = isinstance(body, Mapping) and "text" in body
        return await self.client.submit(
            self.session,
            self.module,
            op=op,
            method=method,
            path=path,
            body=body,
            if_match=etag,
            idempotency_key=key,
            time_limit=CHECK_SECONDS if checked else None,
        )

    # -- the person's own memory
    async def overview(self) -> Read[Overview]:
        return _shaped(await self._get("read", self.base), _overview)

    async def preview(self, view: str) -> Read[Preview]:
        query = urlencode({"module": view, "class": "personal"})
        return _shaped(await self._get("preview", f"{self.base}/preview?{query}"), _preview)

    async def items(
        self, group: str, *, limit: int = LOOKUP_SIZE, token: str | None = None, q: str = ""
    ) -> Read[ItemPage]:
        params = {"limit": str(limit)}
        params |= {"page_token": token} if token else {}
        params |= {"q": q} if q else {}
        path = f"{self.base}/{group}/items?{urlencode(params)}"
        return _shaped(await self._get("items", path), _items)

    async def contributions(self) -> Read[tuple[Contribution, ...]]:
        path = f"{self.base}/{CONTRIBUTIONS}/items?limit={LOOKUP_SIZE}"
        return _shaped(await self._get("items", path), _contributions)

    async def find(self, group: str, item_id: str) -> Read[Item]:
        """The person's item with this id. The service has no route for one item, so the
        pages are read until it shows up; `missing` when it does not."""
        token: str | None = None
        for _ in range(LOOKUP_PAGES if _ID.match(item_id) else 0):
            page = await self.items(group, token=token)
            if page.value is None:
                return Read(page.status)
            for item in page.value.items:
                if item.id == item_id:
                    return Read("ok", item)
            token = page.value.next
            if token is None:
                break
        return Read("missing")

    async def create(self, values: Mapping[str, Any], key: str) -> WriteResult:
        return await self._post("create", f"{self.base}/{ENTRIES}/items", key, body=dict(values))

    async def update(
        self,
        group: str,
        item_id: str,
        values: Mapping[str, Any],
        etag: str,
        key: str,
        *,
        deletes: bool = False,
    ) -> WriteResult:
        """Change an entry, or agree to a proposal. `deletes`: agreeing to this one
        deletes an entry, which the audit row says."""
        path = f"{self.base}/{group}/items/{item_id}/update"
        op = "confirm" if group == PROPOSALS else "update"
        op = "confirm_delete" if deletes else op
        return await self._post(op, path, key, body=dict(values), etag=etag)

    async def delete(self, group: str, item_id: str, etag: str, key: str) -> WriteResult:
        path = f"{self.base}/{group}/items/{item_id}/delete"
        return await self._post("delete", path, key, etag=etag)

    async def delete_all(self, etag: str, key: str) -> WriteResult:
        return await self._post("delete_all", f"{self.base}/{ENTRIES}/delete_all", key, etag=etag)

    async def settings(self, values: Mapping[str, Any], etag: str, key: str) -> WriteResult:
        path = f"{self.base}/{LEARNING}"
        return await self._post("write", path, key, body=dict(values), etag=etag, method="PUT")

    # -- company and teams
    async def mine(self) -> Read[Mine]:
        return _shaped(await self._get("shared", f"{self.shared}/mine"), _mine)

    async def installation(self) -> Installation:
        """What is switched on here at all; unknown when the service does not say."""
        read = await self.mine()
        return read.value.installation if read.value is not None else Installation()

    async def suggest(self, scope: str, values: Mapping[str, Any], key: str) -> WriteResult:
        path = f"{self.shared}/scopes/{scope}/suggest"
        return await self._post("suggest", path, key, body=dict(values))

    async def take_back(self, suggestion: str, key: str) -> WriteResult:
        path = f"{self.shared}/suggestions/{suggestion}/withdraw"
        return await self._post("suggest_withdraw", path, key)

    async def editable(self) -> Read[tuple[Team, ...]]:
        """The teams the person edits now, as the service finds them on this request."""
        answer = await self._get("shared", f"{self.shared}/scopes")
        return _shaped(
            answer, lambda body: tuple(_team(r) for r in _rows(body.get("teams"), "teams"))
        )

    async def scope(self, scope: str) -> Read[Scope]:
        if not _SCOPE.match(scope) or scope == COMPANY:
            return Read("missing")
        teams = await self.editable()
        if teams.value is None:
            return Read(teams.status)
        team = next((t for t in teams.value if t.id == scope), None)
        if team is None:
            return Read("missing")
        answer = await self._get("shared", f"{self.shared}/scopes/{scope}")
        return _shaped(answer, lambda body: _scope(body, team))

    async def history(self, scope: str, entry: str) -> Read[tuple[Version, ...]]:
        if not _ID.match(entry):
            return Read("missing")
        path = f"{self.shared}/scopes/{scope}/entries/{entry}/history"
        return _shaped(
            await self._get("shared", path),
            lambda body: tuple(_version(r) for r in _rows(body.get("versions"), "versions")),
        )

    async def shared_create(self, scope: str, values: Mapping[str, Any], key: str) -> WriteResult:
        path = f"{self.shared}/scopes/{scope}/entries"
        return await self._post("shared_create", path, key, body=dict(values))

    async def shared_update(
        self, scope: str, entry: str, values: Mapping[str, Any], etag: str, key: str
    ) -> WriteResult:
        path = f"{self.shared}/scopes/{scope}/entries/{entry}/update"
        return await self._post("shared_update", path, key, body=dict(values), etag=etag)

    async def shared_withdraw(self, scope: str, entry: str, etag: str, key: str) -> WriteResult:
        path = f"{self.shared}/scopes/{scope}/entries/{entry}/withdraw"
        return await self._post("shared_withdraw", path, key, etag=etag)

    async def accept(
        self, scope: str, suggestion: str, values: Mapping[str, Any] | None, key: str
    ) -> WriteResult:
        """Take the idea of a member with these values, or approve a change as it is."""
        path = f"{self.shared}/scopes/{scope}/suggestions/{suggestion}/accept"
        body = dict(values) if values is not None else None
        return await self._post("shared_accept", path, key, body=body)

    async def reject(self, scope: str, suggestion: str, key: str) -> WriteResult:
        path = f"{self.shared}/scopes/{scope}/suggestions/{suggestion}/reject"
        return await self._post("shared_reject", path, key)
