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
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.auth.oidc import OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings
from app.core.fields import RuntimeWidening, from_module, narrow_group
from app.core.registry import API_CURRENT, API_MIN, Field, Group, Module
from app.core.text import TITLE_MAX, TextError, localized

log = logging.getLogger(__name__)
access_log = logging.getLogger("app.access")

ITEM_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
STATE = re.compile(r"^[a-z_]{1,32}$")
CODE = re.compile(r"^[a-z0-9_.-]{1,64}$")
POINTER = re.compile(r"^/(?:values/)?([a-z][a-z0-9_]{0,63})(?:/.*)?$")
MAX_ITEMS = 500
MAX_CATEGORIES = 100
ETAG_MAX = 256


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
    values: dict[str, Any] | None = None
    etag: str | None = None


@dataclass
class Category:
    id: str
    title: dict[str, str]
    count: int


@dataclass
class Summary:
    module: Module
    state: str  # ok | unreachable | forbidden | none
    categories: list[Category] = field(default_factory=list)


def _etag(raw: object) -> str | None:
    if isinstance(raw, str) and 0 < len(raw) <= ETAG_MAX and raw.isprintable():
        return raw
    return None


class ModuleClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient, keeper: TokenKeeper) -> None:
        self.s = settings
        self.http = http
        self.keeper = keeper

    def url(self, module: Module, path: str) -> str:
        port = module.endpoint.port or self.s.module_port
        return f"http://{module.endpoint.service}:{port}{path}"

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
        time_limit: float | None = None,
        limit: int | None = None,
    ) -> tuple[int, bytes]:
        limit = limit or self.s.max_response_bytes
        time_limit = time_limit or self.s.module_timeout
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
        content = None
        if body is not None:
            content = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"

        async def call() -> tuple[int, bytes]:
            request = self.http.build_request(
                method, self.url(module, path), headers=headers, content=content
            )
            response = await self.http.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise Unreachable("answer too large")
                    chunks.append(chunk)
                return response.status_code, b"".join(chunks)
            finally:
                await response.aclose()

        try:
            return await asyncio.wait_for(call(), time_limit)
        except (TimeoutError, httpx.HTTPError) as exc:
            raise Unreachable(exc.__class__.__name__) from exc

    def _log(self, session: Session, module: Module, op: str, result: str) -> None:
        # Who, which module, read or write, result; never a value (concept 3.6).
        access_log.info("sub=%s module=%s op=%s result=%s", session.sub, module.module, op, result)

    @staticmethod
    def _json(raw: bytes) -> Any:
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise Unreachable("answer is not JSON") from exc

    # -- reading -----------------------------------------------------------------------
    async def read(self, session: Session, module: Module, today: dt.date) -> ModuleView:
        try:
            view = await self._read(session, module, today)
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
        status, raw = await self._send(session, module, "GET", module.endpoint.base_path)
        if status in (401, 403):
            raise Forbidden
        if status != 200:  # noqa: PLR2004
            raise Unreachable(f"HTTP {status}")
        body = self._json(raw)
        if not isinstance(body, dict) or not isinstance(body.get("groups"), dict):
            raise Unreachable("answer outside the contract")
        contract = body.get("contract")
        if not isinstance(contract, int) or not API_MIN <= contract <= API_CURRENT:
            return self.offline(module, "unsupported")
        if not module.supported:
            return self.offline(module, "unsupported")
        answered: dict[str, Any] = body["groups"]
        views: list[GroupView] = []
        collections = [g for g in module.groups if g.collection]
        items = await asyncio.gather(
            *(self._items(session, module, g) for g in collections), return_exceptions=True
        )
        item_answers = dict(zip([g.id for g in collections], items, strict=True))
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
        try:
            fields = narrow_group(g, entry.get("runtime"))
        except RuntimeWidening as exc:
            log.warning("module %s group %s widened its declaration: %s", module.module, g.id, exc)
            return GroupView(module, g, g.fields, "widened")
        values = entry.get("values")
        etag = _etag(entry.get("etag"))
        if not isinstance(values, dict) or etag is None:
            return GroupView(module, g, fields, "invalid")
        shown = {f.key: from_module(f, values.get(f.key), today) for f in fields}
        return GroupView(module, g, fields, "ok", shown, etag)

    def _collection_view(
        self, module: Module, g: Group, entry: object, answer: object, today: dt.date
    ) -> GroupView:
        if isinstance(answer, SessionEnded):
            raise answer
        if isinstance(answer, BaseException) or not isinstance(answer, dict):
            return GroupView(module, g, g.fields, "unreachable")
        runtime = entry.get("runtime") if isinstance(entry, dict) else None
        if runtime is None:
            runtime = answer.get("runtime")
        try:
            fields = narrow_group(g, runtime)
        except RuntimeWidening as exc:
            log.warning("module %s group %s widened its declaration: %s", module.module, g.id, exc)
            return GroupView(module, g, g.fields, "widened")
        items: list[Item] = []
        raw_items = answer.get("items")
        if not isinstance(raw_items, list):
            return GroupView(module, g, fields, "invalid")
        for raw in raw_items[:MAX_ITEMS]:
            if not isinstance(raw, dict):
                continue
            iid, state, values = raw.get("id"), raw.get("state", "active"), raw.get("values")
            if not isinstance(iid, str) or not ITEM_ID.match(iid) or iid in (".", ".."):
                continue
            if not isinstance(state, str) or not STATE.match(state):
                continue
            if not isinstance(values, dict):
                continue
            shown = {f.key: from_module(f, values.get(f.key), today) for f in fields}
            items.append(Item(iid, state, shown, _etag(raw.get("etag"))))
        return GroupView(module, g, fields, "ok", items=items)

    async def _items(self, session: Session, module: Module, g: Group) -> Any:
        status, raw = await self._send(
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
    def _write_result(self, status: int, raw: bytes) -> WriteResult:
        if 200 <= status < 300:  # noqa: PLR2004
            try:
                body = json.loads(raw) if raw else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                body = {}
            body = body if isinstance(body, dict) else {}
            values = body.get("values")
            return WriteResult(
                "ok",
                values=values if isinstance(values, dict) else None,
                etag=_etag(body.get("etag")),
            )
        if status == 412:  # noqa: PLR2004
            return WriteResult("stale")
        body = {}
        try:
            parsed = json.loads(raw) if raw else {}
            body = parsed if isinstance(parsed, dict) else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            body = {}
        if status == 403:  # noqa: PLR2004
            if body.get("code") == "step_up_required":
                return WriteResult("step_up")
            return WriteResult("forbidden")
        if status == 422:  # noqa: PLR2004
            return WriteResult("invalid", errors=self._errors(body))
        return WriteResult("refused")

    @staticmethod
    def _errors(body: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        raw = body.get("errors")
        if not isinstance(raw, list):
            return {"": "invalid"}
        for err in raw[:50]:
            if not isinstance(err, dict):
                continue
            pointer, code = err.get("pointer"), err.get("code")
            code = code if isinstance(code, str) and CODE.match(code) else "invalid"
            match = POINTER.match(pointer) if isinstance(pointer, str) else None
            out.setdefault(match.group(1) if match else "", code)
        return out or {"": "invalid"}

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
    ) -> WriteResult:
        try:
            status, raw = await self._send(
                session, module, method, path, body=body, if_match=if_match
            )
            result = self._write_result(status, raw)
        except Unreachable:
            result = WriteResult("unreachable")
        self._log(session, module, op, result.status)
        return result

    async def put_group(
        self, session: Session, module: Module, group: Group, values: dict[str, Any], etag: str
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op="write",
            method="PUT",
            path=f"{module.endpoint.base_path}/{group.id}",
            body={"values": values},
            if_match=etag,
        )

    async def create_item(
        self, session: Session, module: Module, group: Group, values: dict[str, Any]
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op="create",
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/items",
            body={"values": values},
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
    ) -> WriteResult:
        return await self._write(
            session,
            module,
            op=operation,
            method="POST",
            path=f"{module.endpoint.base_path}/{group.id}/items/{item.id}/{operation}",
            body={"values": values},
            if_match=item.etag,
        )

    # -- data ---------------------------------------------------------------------------------
    async def summary(self, session: Session, module: Module) -> Summary:
        if module.data.summary is None:
            return Summary(module, "none")
        try:
            status, raw = await self._send(session, module, "GET", module.data.summary)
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
                title = localized(c.get("title"), TITLE_MAX)
            except TextError:
                title = {"de": cid, "en": cid}
            out.append(Category(cid, title, count))
        self._log(session, module, "summary", "ok")
        return Summary(module, "ok", out)

    async def export(self, session: Session, module: Module) -> tuple[str, bytes | None]:
        """(status, JSON bytes) of the module's own export; never stored."""
        if module.data.export is None:
            return "none", None
        try:
            status, raw = await self._send(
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
        if status in (401, 403):
            self._log(session, module, "export", "forbidden")
            return "forbidden", None
        if status != 200:  # noqa: PLR2004
            self._log(session, module, "export", "unreachable")
            return "unreachable", None
        try:
            json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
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
