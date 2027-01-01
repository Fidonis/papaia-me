"""Calls to the modules (module API v1 and v2, concept 3.2, D-08) with partial operation.

Every call carries a token for exactly that module and nothing that names the
person: the module reads the person from the token's `sub`. Calls are bounded
in time (concept 3.7: 2 s) and size (3.6: 256 KiB); a module that does not
answer in time, answers too much or answers outside the contract counts as
unreachable, and the others stay usable. The area keeps no answers beyond the
request.

Version 2 (kit `contract/me-contract.md`): every write carries `If-Match` where the
contract asks for it and an `Idempotency-Key` (a UUID as a structured-field
string, new per submitted form), every request an `X-Papaia-Correlation-Id`.
The answer is told apart into stale (with the current ETag), conflict, undo
expired and the rest; each write leaves one `papaia.audit/1` row of the caller
with that correlation id, never a value.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from functools import cache
from typing import Any
from urllib.parse import urlencode

import httpx
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from papaia_kit.catalog.delegations import DelegationLifetime
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id

from app.audit import AuditLog, Result
from app.auth.oidc import OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings, module_tls
from app.core.activity import ModuleActivity, parse_activity
from app.core.delegations import (
    DELEGATION_ID,
    DELEGATIONS,
    PURPOSES,
    Holder,
    HolderView,
    parse_grants,
)
from app.core.fields import from_module, narrow, person_display, to_module
from app.core.registry import OPERATIONS, V2_SCHEMA, DataCategory, Field, Group, Module
from app.core.text import HINT_MAX, TITLE_MAX, TextError, clean, localized
from app.i18n import choose

log = logging.getLogger(__name__)
access_log = logging.getLogger("app.access")

ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STATES = ("active", "ended", "expired")
CODE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
# Contract 3.4 points into the plain request body: /<key>[/<index>].
POINTER = re.compile(r"^/([a-z][a-z0-9_]{0,63})(?:/.*)?$")
# Codes of a field error (contract 3.4), mapped to the area's own catalogue;
# anything else is shown with its code and the module's message as text.
FIELD_CODES = {
    "required": "required",
    "unknown_key": "invalid",
    "wrong_type": "invalid",
    "not_an_option": "invalid_choice",
    "duplicate": "duplicate",
    "out_of_range": "out_of_range",
    "too_long": "too_long",
    "pattern_mismatch": "pattern_mismatch",
    "invalid_time": "invalid_time",
    "invalid_date": "invalid_date",
    "unknown_person": "unknown_person",
}
MAX_ITEMS = 500
MAX_CATEGORIES = 100
# A version as a header carries it (RFC 9110): quoted, visible ASCII. Anything else is none,
# whether a module or a form names it; it goes back in `If-Match`.
ETAG = re.compile(r'(?:W/)?"[!#-~]{1,250}"')
# Contract 3.3: a query of 2 to 64 characters, at most 20 persons of {id, display}.
QUERY_MIN = 2
QUERY_MAX = 64
PERSONS_MAX = 20
PERSON_ID = re.compile(r"^[!-~]{1,255}$")
# The `next_page_token` of a page of items (contract 3.3).
PAGE_TOKEN = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
# Version 2: ids the module hands back (operation, receipt, undo token).
REF = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
COUNT_MAX = 10**9
# Writes whose effect is a deletion; every other write is "write" in the audit row.
DELETING = ("delete", "delete_all", "confirm_delete", "delegation_revoke", "erase")
# The kinds of a request to the data protection contact (`erasure_request`).
REQUEST_KINDS = ("erasure", "rectification")
NOTE_MAX = 2000


class Unreachable(Exception):  # noqa: N818 - a state of the module, not our failure
    pass


class Forbidden(Exception):  # noqa: N818
    pass


@dataclass
class Item:
    id: str
    state: str
    values: dict[str, Any]
    etag: str | None = None
    # What the module allows on this item now; None: what the group declares.
    operations: tuple[str, ...] | None = None
    # Names the module sent with person values ({"id", "display"}).
    display: dict[str, str] = field(default_factory=dict)
    # The keys the module sent for this entry; a form for it asks for nothing else.
    sent: frozenset[str] = frozenset()

    def allows(self, operation: str) -> bool:
        return self.operations is None or operation in self.operations


@dataclass
class GroupView:
    module: Module
    group: Group
    fields: tuple[Field, ...]
    # ok | unreachable | unsupported | widened | invalid | missing
    state: str
    values: dict[str, Any] | None = None
    etag: str | None = None
    items: list[Item] | None = None
    # Runtime entries the area did not take because they widen the declaration.
    dropped: tuple[str, ...] = ()
    # The module's values as it sent them. A value the area cannot read or offer is
    # written back from here unchanged, never as null (contract 3.2: a PUT replaces
    # the whole group).
    raw: dict[str, Any] | None = None
    # How many items a version 2 collection holds, by its own count.
    count: int | None = None

    @property
    def key(self) -> str:
        return f"{self.module.module}/{self.group.id}"

    @property
    def writable(self) -> bool:
        # Version 2: a runtime entry beyond the declaration leaves the group read-only
        # (ME-18-A5); version 1 drops the entry and keeps the field's declaration.
        widened = bool(self.dropped) and self.module.api >= 2  # noqa: PLR2004
        return self.state == "ok" and self.group.writable and not widened


@dataclass
class ModuleView:
    module: Module
    # ok | unreachable | forbidden | unsupported | invalid
    state: str
    groups: list[GroupView] = field(default_factory=list)


@dataclass
class WriteResult:
    # ok | stale | conflict | undo_expired | invalid | step_up | forbidden | not_now
    # | rate_limited | maintenance | unreachable | refused
    status: str
    errors: dict[str, str] = field(default_factory=dict)
    # Plain-text messages of the module per field, shown as text only.
    messages: dict[str, str] = field(default_factory=dict)
    values: dict[str, Any] | None = None
    # The new ETag, or with "stale" the module's current one.
    etag: str | None = None
    # Version 2: reference of the confirmation, one-time undo, receipt of a deletion.
    operation_id: str | None = None
    undo_token: str | None = None
    receipt_id: str | None = None
    deleted: int | None = None
    # Sent with the call (X-Papaia-Correlation-Id); part 3 of every message (MF-09).
    correlation_id: str = ""
    # Seconds a refusal asks to wait (error envelope `retry_after`).
    retry_after: int | None = None
    # The module's own code per field of a 422 (`module_code`), e.g. a blocked topic.
    codes: dict[str, str] = field(default_factory=dict)
    # Version 2: the item a create or an item operation answers with (contract 3.3).
    item: dict[str, Any] | None = None
    # The contract code of a refusal and the module's own code beside it, as sent.
    code: str | None = None
    module_code: str | None = None
    # The write waits for a second person and does not count yet (shared memory).
    pending: bool | None = None


@dataclass
class ItemsPage:
    """One page of a collection's items (contract 3.3, `items_page`)."""

    # ok | unreachable | invalid | forbidden | refused
    status: str
    items: list[Any] = field(default_factory=list)
    etag: str | None = None
    next_page_token: str | None = None


@dataclass
class CollectionHead:
    """What the group answer says about a collection: its version and its count."""

    # ok | unreachable | invalid | forbidden | unsupported
    status: str
    etag: str | None = None
    count: int | None = None


@dataclass
class Answer:
    """One read of a route a module offers beside the contract's group routes."""

    # ok | unreachable | invalid | forbidden | missing
    status: str
    body: dict[str, Any] = field(default_factory=dict)


@dataclass
class Category:
    id: str
    title: dict[str, str]
    count: int
    # Contract 2 requires both; a module of contract 1 may leave them out (ME-09-A1).
    purpose: dict[str, str] = field(default_factory=dict)
    retention: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Person:
    id: str
    display: str


@dataclass
class PersonSearch:
    # ok | too_short | rate_limited | unreachable | forbidden | refused
    status: str
    persons: list[Person] = field(default_factory=list)


@dataclass
class Summary:
    module: Module
    state: str  # ok | unreachable | forbidden | none
    categories: list[Category] = field(default_factory=list)


def _hint(raw: dict[str, Any], key: str) -> dict[str, str]:
    """A plain-text explanation of a summary category; empty when absent or invalid."""
    if raw.get(key) is None:
        return {}
    try:
        return localized(raw.get(key), HINT_MAX)
    except TextError:
        return {}


def contract_code(body: dict[str, Any]) -> str | None:
    """The contract's error code: `contract_code` of a problem answer, else `code`."""
    for key in ("contract_code", "code"):
        value = body.get(key)
        if isinstance(value, str) and CODE.match(value):
            return value
    return None


def _message(body: dict[str, Any], *names: str) -> dict[str, str]:
    """A module's own message, plain text and bounded, under the key "". `names`: where it may
    stand besides `message`; version 2 has `detail` for it (contract, "Errors")."""
    for name in ("message", *names):
        raw = body.get(name)
        if isinstance(raw, str) and (text := clean(raw)[:HINT_MAX].strip()):
            return {"": text}
    return {}


def module_body(
    fields: tuple[Field, ...], values: dict[str, Any], raw_keys: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """The request body of a write (contract 3.2, 3.3): the plain object of values
    or fields, each in the JSON type the module declared; a person as its id.
    Keys in `raw_keys` carry the module's own value and are sent as they came."""
    by_key = {f.key: f for f in fields}
    # A key that is not editable is never sent: the module refuses it (read_only).
    return {
        k: (to_module(by_key[k], v) if k in by_key and k not in raw_keys else v)
        for k, v in values.items()
        if k not in by_key or by_key[k].editable
    }


def _module_code(body: dict[str, Any]) -> str | None:
    """The module's own code of a refusal as a whole (`module_code` of the error body)."""
    value = body.get("module_code")
    return value if isinstance(value, str) and CODE.match(value) else None


def _count(raw: object) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw <= COUNT_MAX:
        return raw
    return None


def _ref(raw: object) -> str | None:
    return raw if isinstance(raw, str) and REF.match(raw) else None


def form_key_fits(module: Module, given: str) -> bool:
    """Whether a form's own key can be sent to `module` as it is: a canonical UUID
    for version 2; the plain token of version 1 forms otherwise."""
    if module.api >= 2:  # noqa: PLR2004 - contract generation
        try:
            return str(uuid.UUID(given)) == given
        except (ValueError, TypeError, AttributeError):
            return False
    return True


def new_idempotency_key(given: str | None = None) -> str:
    """The `Idempotency-Key` of a version 2 write: a UUID as a structured-field string.

    A form carries its own UUID so that a second submission is the same request;
    anything else is refused before it reaches the module.
    """
    if given is None:
        return f'"{uuid.uuid4()}"'
    try:
        parsed = uuid.UUID(given)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError("Idempotency-Key must be a UUID") from exc
    if str(parsed) != given:
        raise ValueError("Idempotency-Key must be a UUID in its canonical form")
    return f'"{given}"'


def _item(raw: object, g: Group, fields: tuple[Field, ...], today: dt.date) -> Item | None:
    """One item of a collection (contract 3.3); anything else is left out."""
    if not isinstance(raw, dict):
        return None
    iid = raw.get("id")
    if not isinstance(iid, str) or not ITEM_ID.match(iid):
        return None
    state = raw.get("state")
    if state not in STATES:
        return None
    values = raw.get("fields")
    if not isinstance(values, dict):
        return None
    ops = raw.get("operations")
    operations = None
    if isinstance(ops, list):
        operations = tuple(
            o for o in ops if o in OPERATIONS and o != "create" and o in g.operations
        )
    display = {}
    for f in fields:
        if f.type == "person":
            name = person_display(values.get(f.key))
            if name:
                display[f.key] = clean(name)[:TITLE_MAX]
    shown = {f.key: from_module(f, values.get(f.key), today) for f in fields}
    sent = frozenset(k for k in values if isinstance(k, str))
    return Item(iid, state, shown, _etag(raw.get("etag")), operations, display, sent)


def _persons(listed: list[object]) -> list[Person]:
    """At most 20 entries of exactly {id, display}; anything else is left out."""
    out: list[Person] = []
    for entry in listed:
        if len(out) == PERSONS_MAX:
            break
        if not isinstance(entry, dict) or set(entry) != {"id", "display"}:
            continue
        pid, display = entry["id"], entry["display"]
        if not isinstance(pid, str) or not PERSON_ID.match(pid) or not isinstance(display, str):
            continue
        shown = clean(display).strip()
        if not shown or len(shown) > TITLE_MAX:
            continue
        out.append(Person(pid, shown))
    return out


def _seconds(raw: object) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool) and 0 < raw <= 86_400:  # noqa: PLR2004
        return raw
    return None


def _etag(raw: object) -> str | None:
    if isinstance(raw, str) and ETAG.fullmatch(raw):
        return raw
    return None


class Malformed(Unreachable):
    """The module answered, but not in a form the area can read: not JSON, nested
    beyond what the parser follows, or outside the contract. The module is shown
    as invalid; nothing of it is used."""


def parse_json(raw: bytes) -> Any:
    """A module's answer as JSON. Nesting deep enough to exhaust the parser's
    recursion (a few hundred kilobytes of brackets fit in an allowed answer)
    counts as a malformed answer of that module, never as a failure of the area."""
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise Malformed(exc.__class__.__name__) from exc


class ModuleHttp:
    """One HTTP client per module, each trusting the platform CA and that module's own
    CA only (`module_tls`), so a module's CA never vouches for another module."""

    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.s = settings
        self.transport = transport
        self._clients: dict[str, httpx.AsyncClient] = {}

    def get(self, module: Module) -> httpx.AsyncClient:
        return self.client(module.module)

    def client(self, name: str) -> httpx.AsyncClient:
        """The client of one module or connection (catalog id), trusting its CA only."""
        client = self._clients.get(name)
        if client is None:
            client = httpx.AsyncClient(
                transport=self.transport,
                follow_redirects=False,
                verify=module_tls(self.s, name),
            )
            self._clients[name] = client
        return client

    async def aclose(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.aclose()


class ModuleClient:
    def __init__(
        self,
        settings: Settings,
        http: httpx.AsyncClient | ModuleHttp,
        keeper: TokenKeeper,
        *,
        audit: AuditLog | None = None,
    ) -> None:
        self.s = settings
        self.http = http
        self.keeper = keeper
        self.audit = audit

    def _http(self, module: Module) -> httpx.AsyncClient:
        return self.http.get(module) if isinstance(self.http, ModuleHttp) else self.http

    def url(self, module: Module, path: str) -> str:
        ep = module.endpoint
        port = ep.port or self.s.module_port
        return f"{ep.scheme}://{ep.service}:{port}{path}"

    # -- one bounded call ----------------------------------------------------------------
    async def _send(
        self,
        session: Session,
        module: Module,
        method: str,
        path: str,
        *,
        body: Any = None,
        if_match: str | None = None,
        idempotency_key: str | None = None,
        time_limit: float | None = None,
        limit: int | None = None,
        correlation_id: str | None = None,
    ) -> tuple[int, bytes, str | None]:
        limit = limit or self.s.max_response_bytes
        time_limit = time_limit or self.s.module_timeout
        if module.endpoint.scheme != "https" and self.s.security_profile == "kritis":
            # Plain http only where the declaration says so and never under kritis.
            log.warning("module %s: plain http refused under kritis", module.module)
            raise Unreachable("plain http")
        try:
            token = await self.keeper.module_token(session, module.endpoint.audience)
        except SessionEnded:
            raise
        except OIDCError as exc:
            log.warning("no token for module %s: %s", module.module, exc)
            raise Unreachable("token") from exc
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: correlation_id or new_correlation_id(),
            # The language of this page, for a reason the module gives in its own words.
            "Accept-Language": choose(session.lang, session.token_locale, self.s.default_lang),
        }
        if if_match is not None:
            headers["If-Match"] = if_match
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        content = None
        if body is not None:
            content = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"

        http = self._http(module)

        async def call() -> tuple[int, bytes, str | None]:
            request = http.build_request(
                method, self.url(module, path), headers=headers, content=content
            )
            response = await http.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise Malformed("answer too large")
                    chunks.append(chunk)
                return response.status_code, b"".join(chunks), response.headers.get("etag")
            finally:
                await response.aclose()

        try:
            return await asyncio.wait_for(call(), time_limit)
        except (TimeoutError, httpx.HTTPError) as exc:
            raise Unreachable(exc.__class__.__name__) from exc

    @staticmethod
    def _step_up(raw: bytes) -> bool:
        """A 403 that names `step_up_required` (contract 3.6)."""
        try:
            body = parse_json(raw) if raw else None
        except Malformed:
            return False
        return isinstance(body, dict) and contract_code(body) == "step_up_required"

    def _log(self, session: Session, module: Module, op: str, result: str) -> None:
        # Who, which module, read or write, result; never a value (concept 3.6).
        access_log.info("sub=%s module=%s op=%s result=%s", session.sub, module.module, op, result)

    @staticmethod
    def _json(raw: bytes) -> Any:
        return parse_json(raw)

    # -- reading -----------------------------------------------------------------------
    async def read(self, session: Session, module: Module, today: dt.date) -> ModuleView:
        if not module.running:
            # The catalog says the module is stopped: nobody to ask (PLT-73).
            view = self.offline(module, "unreachable")
            self._log(session, module, "read", view.state)
            return view
        try:
            view = await self._read(session, module, today)
        except Malformed:
            # An answer too large or outside the contract: an event without content
            # (ME-43-A2), and the module is shown as unreachable, never in part.
            log.warning("me.module_invalid module=%s", module.module)
            view = self.offline(module, "invalid")
        except Unreachable:
            view = self.offline(module, "unreachable")
        except Forbidden:
            view = ModuleView(module, "forbidden")
        self._log(session, module, "read", view.state)
        return view

    def offline(self, module: Module, state: str) -> ModuleView:
        groups = [GroupView(module, g, g.fields, state) for g in module.groups]
        return ModuleView(module, state, groups)

    async def _read(self, session: Session, module: Module, today: dt.date) -> ModuleView:
        status, raw, _tag = await self._send(session, module, "GET", module.endpoint.base_path)
        if status in (401, 403):
            raise Forbidden
        if status != 200:  # noqa: PLR2004
            raise Unreachable(f"HTTP {status}")
        body = self._json(raw)
        if not isinstance(body, dict) or not isinstance(body.get("groups"), dict):
            raise Malformed("answer outside the contract")
        contract = body.get("contract")
        # The answer counts the same generation as the declaration (D-08).
        if not isinstance(contract, int) or contract != module.api:
            return self.offline(module, "unsupported")
        if not module.supported:
            return self.offline(module, "unsupported")
        answered: dict[str, Any] = body["groups"]
        views: list[GroupView] = []
        # A collection's items come from its items route (contract 3.3).
        collections = [
            g
            for g in module.groups
            if g.collection and (module.api < 2 or g.id in answered)  # noqa: PLR2004
        ]
        items = await asyncio.gather(
            *(self._items(session, module, g) for g in collections), return_exceptions=True
        )
        item_answers: dict[str, Any] = dict(zip([g.id for g in collections], items, strict=True))
        for g in module.groups:
            entry = answered.get(g.id)
            if g.id not in answered and (module.api >= 2 or not g.collection):  # noqa: PLR2004
                # Not meant for this person, says the contract: it is shown nowhere. The line
                # lets an operator find a module that forgets one. A collection of version 1
                # need not be in this answer.
                log.info("me.group_left_out module %s group %s", module.module, g.id)
                continue
            if g.collection:
                views.append(self._collection_view(module, g, entry, item_answers[g.id], today))
            else:
                views.append(self._group_view(module, g, entry, today))
        return ModuleView(module, "ok", views)

    def _group_view(self, module: Module, g: Group, entry: object, today: dt.date) -> GroupView:
        if not isinstance(entry, dict):
            return GroupView(module, g, g.fields, "missing")
        fields, dropped = self._narrow(module, g, entry.get("runtime"))
        values = entry.get("values")
        etag = _etag(entry.get("etag"))
        if not isinstance(values, dict) or etag is None:
            return GroupView(module, g, fields, "invalid", dropped=dropped)
        shown = {f.key: from_module(f, values.get(f.key), today) for f in fields}
        return GroupView(module, g, fields, "ok", shown, etag, dropped=dropped, raw=values)

    @staticmethod
    def _narrow(
        module: Module, g: Group, runtime: object
    ) -> tuple[tuple[Field, ...], tuple[str, ...]]:
        fields, dropped = narrow(g, runtime)
        if dropped:
            # me.declaration_mismatch: keys only, never a value (ME-18-A5).
            log.warning(
                "me.declaration_mismatch module %s group %s: runtime entries beyond the "
                "declaration dropped: %s",
                module.module,
                g.id,
                ", ".join(dropped),
            )
        return fields, dropped

    def _collection_view(
        self, module: Module, g: Group, entry: object, answer: object, today: dt.date
    ) -> GroupView:
        if isinstance(answer, SessionEnded):
            raise answer
        if isinstance(answer, BaseException) or not isinstance(answer, dict):
            return GroupView(module, g, g.fields, "unreachable")
        runtime = entry.get("runtime") if isinstance(entry, dict) else None
        fields, dropped = self._narrow(module, g, runtime)
        items: list[Item] = []
        raw_items = answer.get("items")
        if not isinstance(raw_items, list):
            return GroupView(module, g, fields, "invalid", dropped=dropped)
        for raw in raw_items[:MAX_ITEMS]:
            item = _item(raw, g, fields, today)
            if item is not None:
                items.append(item)
        count = _count(entry.get("count")) if isinstance(entry, dict) else None
        return GroupView(module, g, fields, "ok", items=items, dropped=dropped, count=count)

    async def _items(self, session: Session, module: Module, g: Group) -> Any:
        status, raw, _tag = await self._send(
            session, module, "GET", f"{module.endpoint.base_path}/{g.id}/items"
        )
        if status != 200:  # noqa: PLR2004
            raise Unreachable(f"HTTP {status}")
        return self._json(raw)

    async def items_page(
        self,
        session: Session,
        module: Module,
        group: Group,
        *,
        limit: int,
        page_token: str | None = None,
        q: str | None = None,
    ) -> ItemsPage:
        """One page of a collection, with the module's search where `q` is given."""
        params = {"limit": str(limit)}
        if page_token is not None:
            params["page_token"] = page_token
        if q is not None:
            params["q"] = q
        path = f"{module.endpoint.base_path}/{group.id}/items?{urlencode(params)}"
        page = await self._items_page(session, module, path)
        self._log(session, module, "items", page.status)
        return page

    async def _items_page(self, session: Session, module: Module, path: str) -> ItemsPage:  # noqa: PLR0911
        if not module.running:
            return ItemsPage("unreachable")
        try:
            status, raw, _tag = await self._send(session, module, "GET", path)
            if status in (401, 403):
                return ItemsPage("forbidden")
            if status in (400, 404, 422):
                return ItemsPage("refused")
            if status != 200:  # noqa: PLR2004
                return ItemsPage("unreachable")
            body = self._json(raw)
        except Malformed:
            return ItemsPage("invalid")
        except Unreachable:
            return ItemsPage("unreachable")
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            return ItemsPage("invalid")
        token = body.get("next_page_token")
        if token is not None and not (isinstance(token, str) and PAGE_TOKEN.match(token)):
            return ItemsPage("invalid")
        return ItemsPage("ok", body["items"][:MAX_ITEMS], _etag(body.get("etag")), token)

    async def collection_head(
        self, session: Session, module: Module, group: Group
    ) -> CollectionHead:
        """The version and the count of a collection from the module's group answer."""
        if not module.running:
            return CollectionHead("unreachable")
        try:
            status, raw, _tag = await self._send(session, module, "GET", module.endpoint.base_path)
            if status in (401, 403):
                return CollectionHead("forbidden")
            if status != 200:  # noqa: PLR2004
                return CollectionHead("unreachable")
            body = self._json(raw)
        except Malformed:
            return CollectionHead("invalid")
        except Unreachable:
            return CollectionHead("unreachable")
        groups = body.get("groups") if isinstance(body, dict) else None
        if not isinstance(groups, dict):
            return CollectionHead("invalid")
        if body.get("contract") != module.api:
            return CollectionHead("unsupported")
        entry = groups.get(group.id)
        count = entry.get("count") if isinstance(entry, dict) else None
        etag = _etag(entry.get("etag")) if isinstance(entry, dict) else None
        if etag is None or not isinstance(count, int) or isinstance(count, bool):
            return CollectionHead("invalid")
        if not 0 <= count <= COUNT_MAX:
            return CollectionHead("invalid")
        return CollectionHead("ok", etag, count)

    async def read_all(
        self, session: Session, modules: tuple[Module, ...], today: dt.date
    ) -> list[ModuleView]:
        """All modules in parallel; one slow module does not hold up the others."""
        results = await asyncio.gather(
            *(self.read(session, m, today) for m in modules), return_exceptions=True
        )
        views: list[ModuleView] = []
        for module, result in zip(modules, results, strict=True):
            if isinstance(result, SessionEnded):
                raise result
            if isinstance(result, BaseException):
                log.error("reading module %s failed: %r", module.module, result)
                views.append(self.offline(module, "unreachable"))
            else:
                views.append(result)
        return views

    # -- writing --------------------------------------------------------------------------
    def _write_result(
        self, status: int, raw: bytes, etag_header: str | None, api: int = 1
    ) -> WriteResult:
        """The outcome of a write; a refusal keeps the codes it was sent with."""
        body: dict[str, Any] = {}
        try:
            parsed = parse_json(raw) if raw else {}
            body = parsed if isinstance(parsed, dict) else {}
        except Malformed:
            body = {}
        result = self._outcome(status, body, etag_header, api)
        if result.status != "ok":
            result.code, result.module_code = contract_code(body), _module_code(body)
        return result

    def _outcome(
        self, status: int, body: dict[str, Any], etag_header: str | None, api: int
    ) -> WriteResult:
        if 200 <= status < 300:  # noqa: PLR2004
            values = body.get("values")
            deleted = body.get("deleted")
            item = body.get("item")
            pending = body.get("pending")
            return WriteResult(
                "ok",
                values=values if isinstance(values, dict) else None,
                item=item if isinstance(item, dict) else None,
                etag=_etag(body.get("etag")) or _etag(etag_header),
                operation_id=_ref(body.get("operation_id")),
                undo_token=_ref(body.get("undo_token")),
                receipt_id=_ref(body.get("receipt_id")),
                deleted=deleted
                if isinstance(deleted, int)
                and not isinstance(deleted, bool)
                and 0 <= deleted <= COUNT_MAX
                else None,
                pending=pending if isinstance(pending, bool) else None,
            )
        code = contract_code(body)
        reason = _message(body, *(["detail"] if api >= 2 else []))  # noqa: PLR2004
        if status == 403 and code == "step_up_required":  # noqa: PLR2004
            return WriteResult("step_up")
        # 412 stale; 428 the module wants If-Match: both mean "read again" (contract 3.6).
        # A stale answer of version 2 names the current ETag.
        if status in (412, 428) or code in ("stale", "precondition_required"):
            return WriteResult("stale", etag=_etag(body.get("etag")))
        # Version 2: the Idempotency-Key was used for another request, or the undo
        # token is spent; nothing was changed.
        if api >= 2 and status == 409 and code in ("conflict", "undo_expired"):  # noqa: PLR2004
            return WriteResult(code)
        if status in (401, 403):
            return WriteResult("forbidden", messages=reason if status == 403 else {})  # noqa: PLR2004
        if status == 429 or code == "rate_limited":  # noqa: PLR2004
            return WriteResult("rate_limited", retry_after=_seconds(body.get("retry_after")))
        if status == 503 and code == "maintenance":  # noqa: PLR2004
            return WriteResult("maintenance")
        if status >= 500:  # noqa: PLR2004
            return WriteResult("unreachable")
        if status == 422 or code == "invalid":  # noqa: PLR2004
            errors, messages = self._errors(body, reason)
            return WriteResult(
                "invalid", errors=errors, messages=messages, codes=self._module_codes(body)
            )
        if status in (405, 409) or code == "not_allowed_now":  # noqa: PLR2004
            # not_allowed_now: the operation does not fit the item's state.
            return WriteResult("not_now", messages=reason)
        return WriteResult("refused")

    @staticmethod
    def _errors(
        body: dict[str, Any], reason: dict[str, str]
    ) -> tuple[dict[str, str], dict[str, str]]:
        out: dict[str, str] = {}
        messages: dict[str, str] = {}
        raw = body.get("errors")
        if not isinstance(raw, list):
            return {"": "invalid"}, reason
        for err in raw[:50]:
            if not isinstance(err, dict):
                continue
            pointer, code = err.get("pointer"), err.get("code")
            code = code if isinstance(code, str) and CODE.match(code) else "invalid"
            match = POINTER.match(pointer) if isinstance(pointer, str) else None
            key = match.group(1) if match else ""
            out.setdefault(key, FIELD_CODES.get(code, code))
            text = _message(err).get("")
            if text and key not in messages:
                messages[key] = text
        # What the module says of the form as a whole.
        return (out or {"": "invalid"}), reason | messages

    @staticmethod
    def _module_codes(body: dict[str, Any]) -> dict[str, str]:
        """The module's own code of each field error (`module_code`), where it names one."""
        out: dict[str, str] = {}
        raw = body.get("errors")
        for err in raw[:50] if isinstance(raw, list) else []:
            if not isinstance(err, dict):
                continue
            pointer, code = err.get("pointer"), err.get("module_code")
            match = POINTER.match(pointer) if isinstance(pointer, str) else None
            if match and isinstance(code, str) and CODE.match(code):
                out.setdefault(match.group(1), code)
        return out

    async def _write(
        self,
        session: Session,
        module: Module,
        *,
        op: str,
        method: str,
        path: str,
        body: Any,
        if_match: str | None = None,
        idempotency_key: str | None = None,
        time_limit: float | None = None,
    ) -> WriteResult:
        correlation_id = new_correlation_id()
        try:
            status, raw, tag = await self._send(
                session,
                module,
                method,
                path,
                body=body,
                if_match=if_match,
                idempotency_key=idempotency_key,
                correlation_id=correlation_id,
                time_limit=time_limit,
            )
            result = self._write_result(status, raw, tag, module.api)
        except Unreachable:
            result = WriteResult("unreachable")
        result.correlation_id = correlation_id
        self._log(session, module, op, result.status)
        self._audit(session, module, op, result, correlation_id)
        return result

    def _audit(
        self, session: Session, module: Module, op: str, result: WriteResult, correlation_id: str
    ) -> None:
        """One caller row per write: who, which module entry, which operation and the
        outcome; never a value, a field name of the person's content or a token."""
        if self.audit is None:
            return
        outcome: Result = "denied"
        if result.status == "ok":
            outcome = "allowed"
        elif result.status == "unreachable":
            outcome = "error"
        self.audit.operation(
            operation=f"me.{op}",
            effect="delete" if op in DELETING else "write",
            result=outcome,
            sub=session.sub,
            role="caller",
            correlation_id=correlation_id,
            error_code=None if outcome == "allowed" else result.status,
            count=result.deleted if outcome == "allowed" and op == "erase" else None,
            catalog_id=module.exposes or module.module,
        )

    # -- routes a module offers beside the contract's groups ------------------------------
    async def ask(
        self, session: Session, module: Module, op: str, path: str, *, limit: int | None = None
    ) -> Answer:
        """One JSON object from a route of the module, read with the person's token. `limit`
        replaces the usual bound of an answer's size."""
        answer = await self._ask(session, module, path, limit)
        self._log(session, module, op, answer.status)
        return answer

    async def _ask(
        self, session: Session, module: Module, path: str, limit: int | None = None
    ) -> Answer:
        if not module.running:
            return Answer("unreachable")
        try:
            status, raw, _tag = await self._send(session, module, "GET", path, limit=limit)
            if status in (401, 403):
                return Answer("forbidden")
            if status == 404:  # noqa: PLR2004
                return Answer("missing")
            if status != 200:  # noqa: PLR2004
                return Answer("unreachable")
            body = self._json(raw)
        except Malformed:
            return Answer("invalid")
        except Unreachable:
            return Answer("unreachable")
        return Answer("ok", body) if isinstance(body, dict) else Answer("invalid")

    async def submit(
        self,
        session: Session,
        module: Module,
        *,
        op: str,
        path: str,
        body: Any = None,
        if_match: str | None = None,
        idempotency_key: str,
        method: str = "POST",
        time_limit: float | None = None,
    ) -> WriteResult:
        """One write to such a route, with the form's own key; one audit row as always."""
        return await self._write(
            session,
            module,
            op=op,
            method=method,
            path=path,
            body=body,
            if_match=if_match,
            idempotency_key=new_idempotency_key(idempotency_key),
            time_limit=time_limit,
        )

    @staticmethod
    def _key(module: Module, given: str | None) -> str | None:
        """Version 2: always a key, the form's own when it has one."""
        if module.api >= 2:  # noqa: PLR2004 - contract generation
            return new_idempotency_key(given)
        return given

    async def put_group(
        self,
        session: Session,
        module: Module,
        group: Group,
        values: dict[str, Any],
        etag: str,
        *,
        raw_keys: frozenset[str] = frozenset(),
        idempotency_key: str | None = None,
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op="write",
            method="PUT",
            path=f"{module.endpoint.base_path}/{group.id}",
            body=module_body(group.fields, values, raw_keys),
            if_match=etag,
            idempotency_key=self._key(module, idempotency_key),
        )

    async def create_item(
        self,
        session: Session,
        module: Module,
        group: Group,
        values: dict[str, Any],
        *,
        fields: tuple[Field, ...] | None = None,
        idempotency_key: str | None = None,
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op="create",
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/items",
            body=module_body(fields or group.fields, values),
            # A repeated form post answers with the first item (contract 3.3).
            idempotency_key=self._key(module, idempotency_key) or secrets.token_urlsafe(18),
        )

    async def operate_item(
        self,
        session: Session,
        module: Module,
        group: Group,
        item: Item,
        *,
        operation: str,
        values: dict[str, Any],
        fields: tuple[Field, ...] = (),
        idempotency_key: str | None = None,
    ) -> WriteResult:
        # Contract 3.3: If-Match and an Idempotency-Key. A repeated post meets a new
        # item tag and is answered 412, so a fresh key per post is enough.
        if operation not in group.operations or operation == "create":
            raise ValueError(f"operation {operation!r} is not declared for this group")
        return await self._write(
            session,
            module,
            op=operation,
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/items/{item.id}/{operation}",
            # Version 2 deletes without a body.
            body=None if operation == "delete" else module_body(fields, values),
            if_match=item.etag,
            idempotency_key=self._key(module, idempotency_key) or secrets.token_urlsafe(18),
        )

    async def delete_all(
        self,
        session: Session,
        module: Module,
        group: Group,
        etag: str,
        *,
        idempotency_key: str | None = None,
    ) -> WriteResult:
        """Version 2: every item of a collection at once, against its ETag (D-08)."""
        if not group.collection or not group.delete_all:
            raise ValueError("delete_all is not declared for this group")
        return await self._write(
            session,
            module,
            op="delete_all",
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/delete_all",
            body=None,
            if_match=etag,
            idempotency_key=new_idempotency_key(idempotency_key),
        )

    async def undo(
        self,
        session: Session,
        module: Module,
        undo_token: str,
        *,
        idempotency_key: str | None = None,
    ) -> WriteResult:
        """Version 2: take back a write with the module's one-time token (15 s)."""
        if module.api < 2 or _ref(undo_token) is None:  # noqa: PLR2004
            raise ValueError("undo needs a module of version 2 and its token")
        return await self._write(
            session,
            module,
            op="undo",
            method="POST",
            path=f"{module.endpoint.base_path}/undo",
            body={"undo_token": undo_token},
            idempotency_key=new_idempotency_key(idempotency_key),
        )

    async def persons(
        self, session: Session, module: Module, group: Group, query: str
    ) -> PersonSearch:
        """The persons the caller may name in `group` (contract 3.3). Only the query
        is sent; the module decides from the token who may be named."""
        query = query.strip()
        if not QUERY_MIN <= len(query) <= QUERY_MAX:
            return PersonSearch("too_short")
        path = f"{module.endpoint.base_path}/{group.id}/persons?" + urlencode({"q": query})
        try:
            status, raw, _tag = await self._send(session, module, "GET", path)
        except Unreachable:
            self._log(session, module, "persons", "unreachable")
            return PersonSearch("unreachable")
        if status == 429:  # noqa: PLR2004
            result = PersonSearch("rate_limited")
        elif status in (401, 403):
            result = PersonSearch("forbidden")
        elif status != 200:  # noqa: PLR2004
            result = PersonSearch("refused")
        else:
            try:
                body = self._json(raw)
            except Unreachable:
                body = None
            listed = body.get("persons") if isinstance(body, dict) else None
            if not isinstance(listed, list):
                result = PersonSearch("refused")
            else:
                result = PersonSearch("ok", _persons(listed))
        self._log(session, module, "persons", result.status)
        return result

    # -- delegations (MF-17) ------------------------------------------------------------------
    async def delegations(
        self, session: Session, module: Module, holder: Holder, lifetime: DelegationLifetime
    ) -> HolderView:
        """What `module` holds in the person's name, asked with her own token."""
        if not module.running:
            view = HolderView(module, holder, "unreachable")
        else:
            try:
                status, raw, _tag = await self._send(session, module, "GET", DELEGATIONS)
                if status in (401, 403):
                    view = HolderView(module, holder, "forbidden")
                elif status != 200:  # noqa: PLR2004
                    view = HolderView(module, holder, "unreachable")
                else:
                    grants = parse_grants(self._json(raw), module, holder, lifetime)
                    view = HolderView(
                        module, holder, "invalid" if grants is None else "ok", grants or []
                    )
            except Malformed:
                view = HolderView(module, holder, "invalid")
            except Unreachable:
                view = HolderView(module, holder, "unreachable")
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
                # An answer the parser did not foresee spoils only this holder's
                # section, never the page or the other holder (MF-45).
                log.warning("me.delegations_unreadable module=%s", module.module)
                view = HolderView(module, holder, "invalid")
        self._log(session, module, "delegations", view.state)
        return view

    async def revoke_delegation(
        self, session: Session, module: Module, delegation_id: str, purpose: str
    ) -> WriteResult:
        """Revoke one purpose of a delegation at its holder; no fresh sign-in (ME-14-A5)."""
        if not DELEGATION_ID.match(delegation_id) or purpose not in PURPOSES:
            raise ValueError("delegation id or purpose outside the contract")
        return await self._write(
            session,
            module,
            op="delegation_revoke",
            method="DELETE",
            path=f"{DELEGATIONS}/{delegation_id}/{purpose}",
            body=None,
            idempotency_key=new_idempotency_key(),
        )

    # -- data ---------------------------------------------------------------------------------
    async def summary(self, session: Session, module: Module) -> Summary:
        if module.data.summary is None:
            return Summary(module, "none")
        try:
            status, raw, _tag = await self._send(session, module, "GET", module.data.summary)
        except Unreachable:
            self._log(session, module, "summary", "unreachable")
            return Summary(module, "unreachable")
        if status in (401, 403):
            self._log(session, module, "summary", "forbidden")
            return Summary(module, "forbidden")
        try:
            body = self._json(raw) if status == 200 else None  # noqa: PLR2004
        except Unreachable:
            body = None
        cats = body.get("categories") if isinstance(body, dict) else None
        if not isinstance(cats, list):
            self._log(session, module, "summary", "invalid")
            return Summary(module, "unreachable")
        out: list[Category] = []
        for c in cats[:MAX_CATEGORIES]:
            if not isinstance(c, dict):
                continue
            cid, count = c.get("id"), c.get("count")
            if not isinstance(cid, str) or not CODE.match(cid):
                continue
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                continue
            try:
                # Required (contract 3.5): a person reads titles, never table names.
                title = localized(c.get("title"), TITLE_MAX)
            except TextError:
                log.warning("module %s: category %s without a title left out", module.module, cid)
                continue
            out.append(Category(cid, title, count, _hint(c, "purpose"), _hint(c, "retention")))
        self._log(session, module, "summary", "ok")
        return Summary(module, "ok", out)

    async def activity(self, session: Session, module: Module) -> ModuleActivity:
        """The person's latest writes in the module (`data.activity`, MF-18), no values."""
        if module.data.activity is None:
            return ModuleActivity(module, "none")
        try:
            status, raw, _tag = await self._send(session, module, "GET", module.data.activity)
        except Unreachable:
            self._log(session, module, "activity", "unreachable")
            return ModuleActivity(module, "unreachable")
        if status in (401, 403):
            self._log(session, module, "activity", "forbidden")
            return ModuleActivity(module, "forbidden")
        try:
            body = self._json(raw) if status == 200 else None  # noqa: PLR2004
        except Unreachable:
            body = None
        entries = parse_activity(module, body) if body is not None else None
        if entries is None:
            self._log(session, module, "activity", "invalid")
            return ModuleActivity(module, "unreachable")
        self._log(session, module, "activity", "ok")
        return ModuleActivity(module, "ok", entries)

    async def erase(
        self,
        session: Session,
        module: Module,
        category: DataCategory,
        *,
        kind: str = "erasure",
        note: str | None = None,
        idempotency_key: str | None = None,
    ) -> WriteResult:
        """Version 2: delete a category (`self`) or register a request (`request`) at
        the category's `erasure_endpoint` (MF-32). Only the module's receipt counts:
        an answer outside `erasure_receipt` is a module outside the contract.

        One `papaia.audit/1` row of the caller with the correlation id and, for a
        deletion, the number deleted; never the category's content or the note."""
        if module.api < 2 or category.endpoint is None:  # noqa: PLR2004
            raise ValueError("erasure needs a version 2 category with its endpoint")
        body: dict[str, str] = {}
        if category.erasure == "self":
            op = "erase"
        elif category.erasure == "request" and kind in REQUEST_KINDS and request_note(note or ""):
            op = "erasure_request" if kind == "erasure" else "rectification_request"
            body = {"kind": kind} | ({"note": note} if note else {})
        else:
            raise ValueError("no deletion route for this category")
        correlation_id = new_correlation_id()
        try:
            status, raw, tag = await self._send(
                session,
                module,
                "POST",
                category.endpoint,
                body=body,
                idempotency_key=new_idempotency_key(idempotency_key),
                correlation_id=correlation_id,
            )
            result = self._write_result(status, raw, tag, module.api)
            if result.status == "ok" and not erasure_receipt(raw, category.erasure):
                log.warning("me.module_invalid module=%s op=%s", module.module, op)
                result = WriteResult("refused")
        except Unreachable:
            result = WriteResult("unreachable")
        result.correlation_id = correlation_id
        self._log(session, module, op, result.status)
        self._audit(session, module, op, result, correlation_id)
        return result

    async def export(self, session: Session, module: Module) -> tuple[str, bytes | None]:
        """(status, JSON bytes) of the module's own export; never stored."""
        if module.data.export is None:
            return "none", None
        try:
            status, raw, _tag = await self._send(
                session,
                module,
                "GET",
                module.data.export,
                time_limit=self.s.export_timeout,
                limit=self.s.max_export_bytes,
            )
        except Unreachable as exc:
            result = "too_large" if str(exc) == "answer too large" else "unreachable"
            self._log(session, module, "export", result)
            return result, None
        if status == 403 and self._step_up(raw):  # noqa: PLR2004
            # The module's own check of `auth_time` (ME-33-A2); never "forbidden",
            # which would hide the module from the person.
            self._log(session, module, "export", "step_up_required")
            return "step_up_required", None
        if status in (401, 403):
            self._log(session, module, "export", "forbidden")
            return "forbidden", None
        if status != 200:  # noqa: PLR2004
            self._log(session, module, "export", "unreachable")
            return "unreachable", None
        try:
            parse_json(raw)
        except Malformed:
            self._log(session, module, "export", "invalid")
            return "invalid", None
        self._log(session, module, "export", "ok")
        return "included", raw


@cache
def _contract(name: str) -> Draft202012Validator:
    """A definition of the kit's contract version 2, checked as the kit states it."""
    schema = json.loads(V2_SCHEMA.read_text(encoding="utf-8"))
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": f"#/$defs/{name}"})


def erasure_receipt(raw: bytes, mode: str) -> bool:
    """The answer is a receipt of the contract for the category's mode."""
    try:
        body = parse_json(raw)
    except Malformed:
        return False
    if not isinstance(body, dict) or not _contract("erasure_receipt").is_valid(body):
        return False
    return bool(body.get("mode") == mode)


def request_note(note: str) -> bool:
    """The person's note fits `erasure_request.note`: plain text of at most NOTE_MAX."""
    return len(note) <= NOTE_MAX and bool(_contract("plain_text").is_valid(note))


async def gather_exports(
    client: ModuleClient, session: Session, modules: tuple[Module, ...]
) -> AsyncIterator[tuple[Module, str, bytes | None]]:
    """One module after the other, so at most one export is held in memory."""
    for module in modules:
        status, raw = await client.export(session, module)
        yield module, status, raw
