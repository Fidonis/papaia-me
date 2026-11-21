"""Calls to the modules (module API v1, concept 3.2) with partial operation.

Every call carries a token for exactly that module and nothing that names the
person: the module reads the person from the token's `sub`. Calls are bounded
in time (concept 3.7: 2 s) and size (3.6: 256 KiB); a module that does not
answer in time, answers too much or answers outside the contract counts as
unreachable, and the others stay usable. The area keeps no answers beyond the
request.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from app.auth.oidc import OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings, module_tls
from app.core.fields import from_module, narrow, person_display, to_module
from app.core.registry import API_CURRENT, API_MIN, OPERATIONS, Field, Group, Module
from app.core.text import HINT_MAX, TITLE_MAX, TextError, clean, localized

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
ETAG_MAX = 256
# Contract 3.3: a query of 2 to 64 characters, at most 20 persons of {id, display}.
QUERY_MIN = 2
QUERY_MAX = 64
PERSONS_MAX = 20
PERSON_ID = re.compile(r"^[!-~]{1,255}$")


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

    @property
    def key(self) -> str:
        return f"{self.module.module}/{self.group.id}"

    @property
    def writable(self) -> bool:
        return self.state == "ok" and self.group.writable


@dataclass
class ModuleView:
    module: Module
    # ok | unreachable | forbidden | unsupported | invalid
    state: str
    groups: list[GroupView] = field(default_factory=list)


@dataclass
class WriteResult:
    # ok | stale | invalid | step_up | forbidden | unreachable | refused
    status: str
    errors: dict[str, str] = field(default_factory=dict)
    # Plain-text messages of the module per field, shown as text only.
    messages: dict[str, str] = field(default_factory=dict)
    values: dict[str, Any] | None = None
    etag: str | None = None


@dataclass
class Category:
    id: str
    title: dict[str, str]
    count: int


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


def contract_code(body: dict[str, Any]) -> str | None:
    """The contract's error code: `contract_code` of a problem answer, else `code`."""
    for key in ("contract_code", "code"):
        value = body.get(key)
        if isinstance(value, str) and CODE.match(value):
            return value
    return None


def _message(body: dict[str, Any]) -> dict[str, str]:
    """A module's own message, plain text and bounded, under the key ""."""
    raw = body.get("message")
    if not isinstance(raw, str):
        return {}
    text = clean(raw)[:HINT_MAX].strip()
    return {"": text} if text else {}


def module_body(
    fields: tuple[Field, ...], values: dict[str, Any], raw_keys: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """The request body of a write (contract 3.2, 3.3): the plain object of values
    or fields, each in the JSON type the module declared; a person as its id.
    Keys in `raw_keys` carry the module's own value and are sent as they came."""
    by_key = {f.key: f for f in fields}
    return {
        k: (to_module(by_key[k], v) if k in by_key and k not in raw_keys else v)
        for k, v in values.items()
    }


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
    return Item(iid, state, shown, _etag(raw.get("etag")), operations, display)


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


def _etag(raw: object) -> str | None:
    if isinstance(raw, str) and 0 < len(raw) <= ETAG_MAX and raw.isprintable():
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
        client = self._clients.get(module.module)
        if client is None:
            client = httpx.AsyncClient(
                transport=self.transport,
                follow_redirects=False,
                verify=module_tls(self.s, module.module),
            )
            self._clients[module.module] = client
        return client

    async def aclose(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.aclose()


class ModuleClient:
    def __init__(
        self, settings: Settings, http: httpx.AsyncClient | ModuleHttp, keeper: TokenKeeper
    ) -> None:
        self.s = settings
        self.http = http
        self.keeper = keeper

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
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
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
                        raise Unreachable("answer too large")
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
        try:
            view = await self._read(session, module, today)
        except Malformed:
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
        if not isinstance(contract, int) or not API_MIN <= contract <= API_CURRENT:
            return self.offline(module, "unsupported")
        if not module.supported:
            return self.offline(module, "unsupported")
        answered: dict[str, Any] = body["groups"]
        views: list[GroupView] = []
        # A collection's items come from its items route (contract 3.3).
        collections = [g for g in module.groups if g.collection]
        items = await asyncio.gather(
            *(self._items(session, module, g) for g in collections), return_exceptions=True
        )
        item_answers: dict[str, Any] = dict(zip([g.id for g in collections], items, strict=True))
        for g in module.groups:
            entry = answered.get(g.id)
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
            log.warning(
                "module %s group %s: runtime entries beyond the declaration dropped: %s",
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
        return GroupView(module, g, fields, "ok", items=items, dropped=dropped)

    async def _items(self, session: Session, module: Module, g: Group) -> Any:
        status, raw, _tag = await self._send(
            session, module, "GET", f"{module.endpoint.base_path}/{g.id}/items"
        )
        if status != 200:  # noqa: PLR2004
            raise Unreachable(f"HTTP {status}")
        return self._json(raw)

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
    def _write_result(self, status: int, raw: bytes, etag_header: str | None) -> WriteResult:
        body: dict[str, Any] = {}
        try:
            parsed = parse_json(raw) if raw else {}
            body = parsed if isinstance(parsed, dict) else {}
        except Malformed:
            body = {}
        if 200 <= status < 300:  # noqa: PLR2004
            values = body.get("values")
            return WriteResult(
                "ok",
                values=values if isinstance(values, dict) else None,
                etag=_etag(body.get("etag")) or _etag(etag_header),
            )
        code = contract_code(body)
        if status == 403 and code == "step_up_required":  # noqa: PLR2004
            return WriteResult("step_up")
        # 412 stale; 428 the module wants If-Match: both mean "read again" (contract 3.6).
        if status in (412, 428) or code in ("stale", "precondition_required"):
            return WriteResult("stale")
        if status in (401, 403):
            return WriteResult("forbidden")
        if status == 422 or code == "invalid":  # noqa: PLR2004
            errors, messages = self._errors(body)
            return WriteResult("invalid", errors=errors, messages=messages)
        if status in (405, 409) or code == "not_allowed_now":  # noqa: PLR2004
            # not_allowed_now: the operation does not fit the item's state.
            return WriteResult("not_now", messages=_message(body))
        return WriteResult("refused")

    @staticmethod
    def _errors(body: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
        out: dict[str, str] = {}
        messages: dict[str, str] = {}
        raw = body.get("errors")
        if not isinstance(raw, list):
            return {"": "invalid"}, _message(body)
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
        return (out or {"": "invalid"}), messages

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
    ) -> WriteResult:
        try:
            status, raw, tag = await self._send(
                session,
                module,
                method,
                path,
                body=body,
                if_match=if_match,
                idempotency_key=idempotency_key,
            )
            result = self._write_result(status, raw, tag)
        except Unreachable:
            result = WriteResult("unreachable")
        self._log(session, module, op, result.status)
        return result

    async def put_group(
        self,
        session: Session,
        module: Module,
        group: Group,
        values: dict[str, Any],
        etag: str,
        *,
        raw_keys: frozenset[str] = frozenset(),
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op="write",
            method="PUT",
            path=f"{module.endpoint.base_path}/{group.id}",
            body=module_body(group.fields, values, raw_keys),
            if_match=etag,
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
            idempotency_key=idempotency_key or secrets.token_urlsafe(18),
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
    ) -> WriteResult:
        # Contract 3.3: If-Match and an Idempotency-Key. A repeated post meets a new
        # item tag and is answered 412, so a fresh key per post is enough.
        return await self._write(
            session,
            module,
            op=operation,
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/items/{item.id}/{operation}",
            body=module_body(fields, values),
            if_match=item.etag,
            idempotency_key=secrets.token_urlsafe(18),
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
            out.append(Category(cid, title, count))
        self._log(session, module, "summary", "ok")
        return Summary(module, "ok", out)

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


async def gather_exports(
    client: ModuleClient, session: Session, modules: tuple[Module, ...]
) -> AsyncIterator[tuple[Module, str, bytes | None]]:
    """One module after the other, so at most one export is held in memory."""
    for module in modules:
        status, raw = await client.export(session, module)
        yield module, status, raw
