"""Stand-in for the memory of the assistant behind the module API of contract version 2
(kit `contract/me-contract.md`; the module's side is the assistant's memory).

It serves the collection `memory_entries` (role `memory`): the group answer with
`etag` and `count`, the pages of items with `limit`, `page_token` and the search
`q`, and the item operations `update` and `delete` and `delete_all`. Like the
module it reads the person from the token's `sub` only, answers an entry of
another person like one that does not exist (404), needs `If-Match` and an
`Idempotency-Key` on every write, refuses a text on a blocked topic with the
field error `not_allowed` and the module code `ASSIST-MEMORY-BLOCKED-TOPIC`,
and asks for a fresh sign-in before `delete_all`.

Every change lands in `journal` the way the module keeps its log: action,
person, entry and correlation id, never a text. `recall` is what a turn of the
assistant reads from the same store, so a test can show that a correction or a
deletion is what the assistant uses next.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from standins.idp import IdP

BASE = "/api/v2/me"
GROUP = "memory_entries"
LIMIT_DEFAULT, LIMIT_MAX = 20, 100
# A topic the module never stores (the module's block list, one word is enough here).
BLOCKED = re.compile(r"gesundheit|diagnose", re.IGNORECASE)


@dataclass
class Entry:
    id: str
    text: str
    label: str = "persoenlich"
    created_at: str = "2026-11-20T09:14:03Z"
    created_by: str = "person"
    conversation: str | None = "Reiseplanung"
    expires: str | None = None
    locked: bool = False


@dataclass
class MemoryModule:
    idp: IdP
    audience: str
    entries: dict[str, list[Entry]] = field(default_factory=dict)
    journal: list[dict[str, str]] = field(default_factory=list)
    seen: list[tuple[str, str, str, dict[str, str], bytes]] = field(default_factory=list)
    step_up_window: int = 300
    answered: dict[tuple[str, str], tuple[int, dict[str, Any]]] = field(default_factory=dict)

    # -- the store, as the assistant reads it --------------------------------------
    def recall(self, sub: str) -> list[str]:
        """The texts a turn of the assistant for `sub` takes into its request."""
        return [e.text for e in self.entries.get(sub, []) if not e.locked]

    def writes(self) -> list[tuple[str, str, str, dict[str, str], bytes]]:
        return [s for s in self.seen if s[0] == "POST"]

    @staticmethod
    def _tag(raw: object) -> str:
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16]
        return f'"{digest}"'

    def item(self, e: Entry) -> dict[str, Any]:
        source: dict[str, Any] = {"kind": "conversation" if e.conversation else "me"}
        if e.conversation:
            source.update(ref="c-81", title=e.conversation)
        fields: dict[str, Any] = {
            "text": e.text,
            "origin": {"source": source, "created_at": e.created_at, "created_by": e.created_by},
            "label": e.label,
        }
        if e.expires is not None:
            fields["expires"] = e.expires
        operations = ["delete"] if e.locked else ["update", "delete"]
        # As the assistant sends a locked entry: its use has ended, only deleting is left.
        fields["status"] = "gesperrt" if e.locked else "aktiv"
        state = "ended" if e.locked else "active"
        body = {"id": e.id, "state": state, "fields": fields, "operations": operations}
        return {**body, "etag": self._tag(body)}

    def collection_etag(self, sub: str) -> str:
        return self._tag([self.item(e)["etag"] for e in self.entries.get(sub, [])])

    # -- answers ---------------------------------------------------------------------
    @staticmethod
    def problem(status: int, code: str, **extra: Any) -> JSONResponse:
        body = {"type": "about:blank", "status": status, "title": code, "code": code, **extra}
        return JSONResponse(body, status, media_type="application/problem+json")

    def app(self) -> FastAPI:  # noqa: C901, PLR0915 - one closure per route of the contract
        app = FastAPI()

        @app.middleware("http")
        async def no_store(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        async def person(request: Request) -> tuple[str, dict[str, Any]] | Response:
            body = await request.body()
            headers = {k: v for k, v in request.headers.items() if k != "authorization"}
            path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            auth = request.headers.get("authorization", "")
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), self.audience)
            except jwt.PyJWTError:
                self.seen.append((request.method, path, "", headers, body))
                return self.problem(401, "unauthorized")
            sub = str(claims["sub"])
            self.seen.append((request.method, path, sub, headers, body))
            return sub, claims

        def own(sub: str, item_id: str) -> Entry | None:
            return next((e for e in self.entries.get(sub, []) if e.id == item_id), None)

        def repeated(sub: str, request: Request) -> Response | str:
            key = request.headers.get("idempotency-key", "")
            if not key:
                return self.problem(400, "malformed_request")
            if (sub, key) in self.answered:
                status, body = self.answered[(sub, key)]
                return JSONResponse(body, status)
            return key

        def log(action: str, sub: str, entry: str, request: Request, **facts: str) -> None:
            cid = request.headers.get("x-papaia-correlation-id", "")
            self.journal.append(
                {"action": action, "sub": sub, "entry": entry, "correlation_id": cid, **facts}
            )

        @app.get(BASE)
        async def read(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            group = {"etag": self.collection_etag(sub), "count": len(self.entries.get(sub, []))}
            return JSONResponse(
                {"contract": 2, "module": "papaia-assist", "groups": {GROUP: group}}
            )

        @app.get(f"{BASE}/data/summary")
        async def summary(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            category = {
                "id": "memory",
                "title": {"de": "Gedächtnis", "en": "Memory"},
                "count": len(self.entries.get(sub, [])),
                "data_class": "personal",
                "purpose": {"de": "Damit Assistant Sie kennt.", "en": "So it knows you."},
                "retention": {"de": "Bis Sie löschen.", "en": "Until deleted."},
            }
            return JSONResponse({"contract": 2, "categories": [category]})

        @app.get(f"{BASE}/data/export")
        async def export(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, claims = found
            if time.time() - int(claims.get("auth_time") or 0) > self.step_up_window:
                return self.problem(403, "step_up_required", max_age=300)
            rows = [
                {"id": e.id, "text": e.text, "label": e.label} for e in self.entries.get(sub, [])
            ]
            return JSONResponse({"contract": 2, "module": "papaia-assist", "tables": {GROUP: rows}})

        @app.get(f"{BASE}/{GROUP}/items")
        async def items(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            query = dict(request.query_params)
            if set(query) - {"limit", "page_token", "q"}:
                return self.problem(400, "malformed_request")
            try:
                limit = int(query.get("limit", LIMIT_DEFAULT))
                token = query.get("page_token")
                offset = int(base64.urlsafe_b64decode(token + "==").decode()[1:]) if token else 0
            except ValueError:
                return self.problem(400, "malformed_request")
            q = query.get("q")
            if not 1 <= limit <= LIMIT_MAX or (q is not None and not 2 <= len(q) <= 64):  # noqa: PLR2004
                return self.problem(400, "malformed_request")
            listed = [self.item(e) for e in self.entries.get(sub, [])]
            etag = self.collection_etag(sub)
            if q is not None:
                listed = [i for i in listed if q.casefold() in i["fields"]["text"].casefold()]
            page = listed[offset : offset + limit]
            more = offset + limit < len(listed)
            nxt = base64.urlsafe_b64encode(f"o{offset + limit}".encode()).decode().rstrip("=")
            return JSONResponse(
                {"etag": etag, "items": page, "next_page_token": nxt if more else None}
            )

        @app.post(f"{BASE}/{GROUP}/items/{{item_id}}/{{operation}}")
        async def operate(item_id: str, operation: str, request: Request) -> Response:  # noqa: PLR0911
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            entry = own(sub, item_id)
            if entry is None or operation not in ("update", "delete"):
                return self.problem(404, "unknown_item")
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            sent = request.headers.get("if-match")
            if not sent:
                return self.problem(428, "precondition_required")
            current = self.item(entry)
            if sent != current["etag"]:
                return self.problem(412, "stale", etag=current["etag"])
            if operation not in current["operations"]:
                return self.problem(409, "not_allowed_now")
            if operation == "delete":
                self.entries[sub].remove(entry)
                body: dict[str, Any] = {
                    "operation_id": f"op-del-{item_id}",
                    "receipt_id": f"rcpt-{item_id}",
                    "deleted": 1,
                }
                log("memory.deleted", sub, item_id, request)
                self.answered[(sub, key)] = (200, body)
                return JSONResponse(body)
            raw = json.loads(await request.body() or b"null")
            if not isinstance(raw, dict):
                return self.problem(400, "malformed_request")
            errors = [
                {
                    "pointer": f"/{k}",
                    "code": "read_only" if k in current["fields"] else "unknown_key",
                }
                for k in raw
                if k != "text"
            ]
            text = raw.get("text")
            if not isinstance(text, str) or not text.strip():
                errors.append({"pointer": "/text", "code": "required"})
            elif len(text) > 2000:  # noqa: PLR2004
                errors.append({"pointer": "/text", "code": "too_long"})
            elif BLOCKED.search(text):
                errors.append(
                    {
                        "pointer": "/text",
                        "code": "not_allowed",
                        "module_code": "ASSIST-MEMORY-BLOCKED-TOPIC",
                    }
                )
            if errors:
                return self.problem(422, "invalid", errors=errors)
            entry.text = str(text).strip()
            log("memory.changed", sub, item_id, request)
            item = self.item(entry)
            body = {"operation_id": f"op-upd-{item_id}", "item": item}
            self.answered[(sub, key)] = (200, body)
            return JSONResponse(body, headers={"ETag": item["etag"]})

        @app.post(f"{BASE}/{GROUP}/delete_all")
        async def delete_all(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, claims = found
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            sent = request.headers.get("if-match")
            if not sent:
                return self.problem(428, "precondition_required")
            if sent != self.collection_etag(sub):
                return self.problem(412, "stale", etag=self.collection_etag(sub))
            if time.time() - int(claims.get("auth_time") or 0) > self.step_up_window:
                return self.problem(403, "step_up_required", max_age=300)
            n = len(self.entries.get(sub, []))
            self.entries[sub] = []
            receipt = f"rcpt-all-{len(self.journal) + 1:04d}"
            log("memory.deleted", sub, "*", request, count=str(n), receipt=receipt)
            body: dict[str, Any] = {
                "operation_id": f"op-all-{len(self.journal)}",
                "receipt_id": receipt,
                "deleted": n,
            }
            self.answered[(sub, key)] = (200, body)
            return JSONResponse(body)

        return app
