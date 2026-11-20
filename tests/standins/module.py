"""Stand-in module that offers the module API v1 of concept 3.2.

It keeps values per person, read from the token's `sub` only, checks `If-Match`
per group, answers 422 with field pointers, asks for a fresh sign-in on
sensitive groups and records every request it receives, so tests can show what
the area sends. Switches make it answer like a broken or hostile module.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from standins.idp import IdP


@dataclass
class Seen:
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes
    sub: str | None


@dataclass
class StandInModule:
    idp: IdP
    audience: str
    base_path: str
    groups: dict[str, dict[str, Any]]  # group id -> default values
    runtime: dict[str, dict[str, Any]] = field(default_factory=dict)
    sensitive: set[str] = field(default_factory=set)
    collections: set[str] = field(default_factory=set)
    summary_path: str = "/api/v1/me/data/summary"
    export_path: str = "/api/v1/me/data/export"
    values: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    versions: dict[tuple[str, str], int] = field(default_factory=dict)
    items: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)
    forbidden: bool = False
    contract: int = 1
    reject: dict[str, str] = field(default_factory=dict)  # key -> error code on PUT
    step_up_window: int = 300
    export_padding: int = 0
    raw_body: bytes | None = None
    extra_groups: dict[str, Any] = field(default_factory=dict)

    # -- state helpers ----------------------------------------------------------
    def get(self, sub: str, group: str) -> dict[str, Any]:
        return dict(self.values.get((sub, group), self.groups[group]))

    def set(self, sub: str, group: str, values: dict[str, Any]) -> None:
        self.values[(sub, group)] = dict(values)
        self.versions[(sub, group)] = self.versions.get((sub, group), 0) + 1

    def etag(self, sub: str, group: str) -> str:
        raw = json.dumps([self.get(sub, group), self.versions.get((sub, group), 0)])
        return '"' + hashlib.sha256(f"{sub}{raw}".encode()).hexdigest()[:16] + '"'

    def requests_by(self, sub: str) -> list[Seen]:
        return [s for s in self.seen if s.sub == sub]

    # -- the ASGI app ---------------------------------------------------------------
    def app(self) -> FastAPI:  # noqa: PLR0915 - one closure per route of the contract
        app = FastAPI()
        base = self.base_path

        async def person(request: Request) -> str | Response:
            body = await request.body()
            auth = request.headers.get("authorization", "")
            sub = None
            if auth.startswith("Bearer "):
                try:
                    claims = self.idp.decode(auth[7:], self.audience)
                    sub = str(claims["sub"])
                    request.state.claims = claims
                except jwt.PyJWTError:
                    sub = None
            headers = {k: v for k, v in request.headers.items() if k != "authorization"}
            self.seen.append(
                Seen(request.method, request.url.path, request.url.query, headers, body, sub)
            )
            if sub is None:
                return JSONResponse({"code": "unauthorized"}, 401)
            if self.forbidden:
                return JSONResponse({"code": "forbidden"}, 403)
            return sub

        def fresh(request: Request) -> bool:
            auth_time = int(request.state.claims.get("auth_time") or 0)
            return time.time() - auth_time <= self.step_up_window

        @app.get(base)
        async def read(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if self.raw_body is not None:
                return Response(self.raw_body, media_type="application/json")
            groups: dict[str, Any] = {}
            for gid in self.groups:
                if gid in self.collections:
                    groups[gid] = {"runtime": self.runtime.get(gid, {})}
                    continue
                groups[gid] = {
                    "values": self.get(sub, gid),
                    "etag": self.etag(sub, gid),
                    "runtime": self.runtime.get(gid, {}),
                }
            groups.update(self.extra_groups)
            return JSONResponse({"contract": self.contract, "groups": groups})

        @app.put(base + "/{group}")
        async def write(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group not in self.groups or group in self.collections:
                return JSONResponse({"code": "not_found"}, 404)
            if request.headers.get("if-match") != self.etag(sub, group):
                return JSONResponse({"code": "stale"}, 412)
            if group in self.sensitive and not fresh(request):
                return JSONResponse({"code": "step_up_required"}, 403)
            body = json.loads(await request.body())
            values = body.get("values")
            if not isinstance(values, dict):
                return JSONResponse({"errors": [{"pointer": "/values", "code": "invalid"}]}, 422)
            errors = [
                {"pointer": f"/values/{key}", "code": code}
                for key, code in self.reject.items()
                if key in values
            ]
            if errors:
                return JSONResponse({"errors": errors}, 422)
            self.set(sub, group, values)
            return JSONResponse({"values": values, "etag": self.etag(sub, group)})

        @app.get(base + "/{group}/items")
        async def list_items(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            items = self.items.get((sub, group), [])
            return JSONResponse({"items": items, "runtime": self.runtime.get(group, {})})

        @app.post(base + "/{group}/items")
        async def create(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group in self.sensitive and not fresh(request):
                return JSONResponse({"code": "step_up_required"}, 403)
            body = json.loads(await request.body())
            items = self.items.setdefault((sub, group), [])
            item = {"id": f"i{len(items) + 1}", "state": "active", "values": body["values"]}
            items.append(item)
            return JSONResponse(item, 201)

        @app.post(base + "/{group}/items/{item_id}/{operation}")
        async def operate(group: str, item_id: str, operation: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group in self.sensitive and not fresh(request):
                return JSONResponse({"code": "step_up_required"}, 403)
            items = self.items.get((sub, group), [])
            item = next((i for i in items if i["id"] == item_id), None)
            if item is None:
                return JSONResponse({"code": "not_found"}, 404)
            body = json.loads(await request.body() or b"{}")
            if operation == "end":
                item["state"] = "ended"
            elif operation == "renew":
                item["values"].update(body.get("values", {}))
            return JSONResponse(item)

        @app.get(self.summary_path)
        async def summary(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            count = sum(1 for (s, _g) in self.values if s == sub)
            items = sum(len(v) for (s, _g), v in self.items.items() if s == sub)
            return JSONResponse(
                {
                    "categories": [
                        {
                            "id": "settings",
                            "title": {"de": "Einstellungen", "en": "Settings"},
                            "count": count,
                        },
                        {"id": "records", "title": {"de": "Einträge"}, "count": items},
                    ]
                }
            )

        @app.get(self.export_path)
        async def export(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            data = {
                "person": sub,
                "settings": {g: self.get(sub, g) for g in self.groups if g not in self.collections},
                "padding": "x" * self.export_padding,
            }
            return JSONResponse(data)

        return app
