"""Stand-in module that offers the module API v1 (contract section 3).

It keeps values per person, read from the token's `sub` only, checks `If-Match`
per group, answers 422 with field pointers, asks for a fresh sign-in on
sensitive groups and records every request it receives, so tests can show what
the area sends. Switches make it answer like a broken or hostile module.

`style` makes it answer in the shapes the connected modules chose where the
contract left room or where they differ from it:

* ``flow``: errors as problem details with a module code and `contract_code`;
  collections carried in the group answer (`kind`, `items`, `etag`, `runtime`)
  with flat items (no `state`, no item `etag`); item posts need an
  `Idempotency-Key`; summary categories without titles.
* ``assist``: `403 {code: step_up_required, max_age}`; `422 {errors: [{pointer,
  code, message}]}`; summary categories as a mapping of counts.
* ``contract``: the shapes of the contract document (collections with `count`
  in the group answer, items with `fields`, `state` and `etag`, persons as
  `{id, display}`).

Every style takes the plain values object as the body of a write, as the
connected modules do.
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

FLOW_CODES = {
    "invalid": "FLOW-ME-SETTINGS-INVALID",
    "stale": "FLOW-ME-SETTINGS-STALE",
    "precondition_required": "FLOW-ME-SETTINGS-PRECONDITION-REQUIRED",
    "step_up_required": "FLOW-ME-STEP-UP-REQUIRED",
}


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
    style: str = "contract"
    runtime: dict[str, dict[str, Any]] = field(default_factory=dict)
    sensitive: set[str] = field(default_factory=set)
    collections: set[str] = field(default_factory=set)
    summary_path: str = "/api/v1/me/data/summary"
    export_path: str = "/api/v1/me/data/export"
    values: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    versions: dict[tuple[str, str], int] = field(default_factory=dict)
    # Items in the contract's shape: {id, state, fields, etag?, operations?}.
    items: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)
    # Names of persons, for {id, display} (contract) answers.
    people: dict[str, str] = field(default_factory=dict)
    seen: list[Seen] = field(default_factory=list)
    idempotent: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Items whose state changed elsewhere right before an operation reaches them.
    not_now: set[str] = field(default_factory=set)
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

    # -- answers in the module's style --------------------------------------------
    def error(self, status: int, code: str, **extra: Any) -> JSONResponse:
        if self.style == "flow":
            body = {
                "type": f"urn:papaia:flow:error:{FLOW_CODES.get(code, code)}",
                "status": status,
                "code": FLOW_CODES.get(code, code),
                "title": code,
                "detail": "",
                **({"contract_code": code} if code in FLOW_CODES else {}),
                **extra,
            }
        elif self.style == "assist" and code == "step_up_required":
            body = {"code": code, "max_age": 300, "message": "Bitte erneut anmelden.", **extra}
        else:
            body = {"code": code, **extra}
        return JSONResponse(body, status)

    def invalid(self, errors: list[tuple[str, str]]) -> JSONResponse:
        if self.style == "contract":
            listed = [{"pointer": f"/values/{k}", "code": c} for k, c in errors]
        elif self.style == "assist":
            listed = [
                {"pointer": f"/{k}", "code": c, "message": f"Nicht möglich: {c}"} for k, c in errors
            ]
        else:
            listed = [{"pointer": f"/{k}", "code": c} for k, c in errors]
        if self.style == "assist":
            return JSONResponse({"errors": listed}, 422)
        return self.error(422, "invalid", errors=listed)

    def item_etag(self, item: dict[str, Any]) -> str:
        raw = json.dumps(item, sort_keys=True)
        return '"' + hashlib.sha256(raw.encode()).hexdigest()[:12] + '"'

    def shown_item(self, item: dict[str, Any]) -> dict[str, Any]:
        if self.style == "flow":
            # Flat, like Flow's deputies: only active ones, no state, no item tag.
            return {"id": item["id"], **item["fields"], "operations": ["end", "renew"]}
        out = dict(item)
        out["etag"] = self.item_etag(item)
        fields = dict(item["fields"])
        for key, value in fields.items():
            if isinstance(value, str) and value in self.people:
                fields[key] = {"id": value, "display": self.people[value]}
        out["fields"] = fields
        out.setdefault(
            "operations", ["end", "renew"] if item.get("state", "active") == "active" else []
        )
        return out

    def shown_items(self, sub: str, group: str) -> list[dict[str, Any]]:
        items = self.items.get((sub, group), [])
        if self.style == "flow":
            items = [i for i in items if i.get("state", "active") == "active"]
        return [self.shown_item(i) for i in items]

    def collection_etag(self, sub: str, group: str) -> str:
        raw = json.dumps(self.items.get((sub, group), []), sort_keys=True)
        return '"' + hashlib.sha256(raw.encode()).hexdigest()[:12] + '"'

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
                runtime = self.runtime.get(gid, {})
                if gid in self.collections:
                    if self.style == "flow":
                        groups[gid] = {
                            "kind": "collection",
                            "items": self.shown_items(sub, gid),
                            "etag": self.collection_etag(sub, gid),
                            "runtime": runtime,
                        }
                    else:
                        groups[gid] = {
                            "etag": self.collection_etag(sub, gid),
                            "count": len(self.items.get((sub, gid), [])),
                            "runtime": runtime,
                        }
                    continue
                groups[gid] = {
                    "values": self.get(sub, gid),
                    "etag": self.etag(sub, gid),
                    "runtime": runtime,
                }
            groups.update(self.extra_groups)
            return JSONResponse({"contract": self.contract, "groups": groups})

        @app.put(base + "/{group}")
        async def write(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group not in self.groups or group in self.collections:
                return JSONResponse({"code": "unknown_group"}, 404)
            sent = request.headers.get("if-match")
            if not sent:
                return self.error(428, "precondition_required")
            if sent != self.etag(sub, group):
                return self.error(412, "stale", etag=self.etag(sub, group))
            if group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            values = json.loads(await request.body())
            if not isinstance(values, dict):
                return self.invalid([("", "wrong_type")])
            # The plain values object: every declared key, nothing else.
            declared = set(self.groups[group])
            errors = [(k, "unknown_key") for k in values if k not in declared]
            errors += [(k, "required") for k in declared if k not in values]
            errors += [(k, c) for k, c in self.reject.items() if k in values]
            if errors:
                return self.invalid(errors)
            self.set(sub, group, values)
            tag = self.etag(sub, group)
            return JSONResponse({"values": values, "etag": tag}, headers={"ETag": tag})

        @app.get(base + "/{group}/items")
        async def list_items(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            return JSONResponse(
                {"etag": self.collection_etag(sub, group), "items": self.shown_items(sub, group)}
            )

        @app.post(base + "/{group}/items")
        async def create(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            key = request.headers.get("idempotency-key")
            if self.style == "flow" and not key:
                return JSONResponse({"code": "FLOW-API-IDEMPOTENCY-KEY-REQUIRED"}, 400)
            if group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            if key and key in self.idempotent:
                return JSONResponse(self.shown_item(self.idempotent[key]), 201)
            fields = json.loads(await request.body())
            items = self.items.setdefault((sub, group), [])
            item = {"id": f"i{len(items) + 1}", "state": "active", "fields": fields}
            items.append(item)
            if key:
                self.idempotent[key] = item
            return JSONResponse(self.shown_item(item), 201)

        @app.post(base + "/{group}/items/{item_id}/{operation}")
        async def operate(group: str, item_id: str, operation: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            items = self.items.get((sub, group), [])
            item = next((i for i in items if i["id"] == item_id), None)
            if item is None:
                return JSONResponse({"code": "unknown_item"}, 404)
            if self.style != "flow" and request.headers.get("if-match") != self.item_etag(item):
                return self.error(412, "stale")
            if item.get("state", "active") != "active" or item_id in self.not_now:
                return self.error(409, "not_allowed_now", message="Schon beendet.")
            if operation == "renew" and group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            body = json.loads(await request.body() or b"{}")
            if operation == "end":
                item["state"] = "ended"
            elif operation == "renew":
                item["fields"].update(body)
            return JSONResponse(self.shown_item(item))

        @app.get(self.summary_path)
        async def summary(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            count = sum(1 for (s, _g) in self.values if s == sub)
            items = sum(len(v) for (s, _g), v in self.items.items() if s == sub)
            if self.style == "assist":
                return JSONResponse(
                    {"contract": 1, "categories": {"settings": count, "records": items}}
                )
            if self.style == "flow":
                cats = [
                    {"id": "settings", "count": count, "truncated": False},
                    {"id": "records", "count": items, "truncated": False},
                ]
                return JSONResponse({"contract": 1, "module": "flow", "categories": cats})
            return JSONResponse(
                {
                    "contract": 1,
                    "categories": [
                        {
                            "id": "settings",
                            "title": {"de": "Einstellungen", "en": "Settings"},
                            "count": count,
                        },
                        {"id": "records", "title": {"de": "Einträge"}, "count": items},
                    ],
                }
            )

        @app.get(self.export_path)
        async def export(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            data = {
                "contract": 1,
                "subject": sub,
                "data": {g: self.get(sub, g) for g in self.groups if g not in self.collections},
                "padding": "x" * self.export_padding,
            }
            return JSONResponse(data)

        return app
