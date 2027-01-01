"""Stand-in module that offers the module API v1 (contract section 3).

It keeps values per person, read from the token's `sub` only, checks `If-Match`
per group, answers 422 with field pointers, asks for a fresh sign-in on
sensitive groups and records every request it receives, so tests can show what
the area sends. Switches make it answer like a broken or hostile module.

Every style answers in the shapes of the contract (papaia ADR 0020, contract
text in the kit): the plain values object as the body of a
write, collections with `count` in the group answer and items with `fields`,
`state` and `etag`, persons as `{id, display}`, titled summary categories, and
the person search. `style` only changes the error envelope the contract allows:

* ``flow``: problem details with Flow's own code and `contract_code`; item
  posts need an `Idempotency-Key`.
* ``assist``: Assist's own code with `contract_code` and a `message`; `422`
  entries carry `module_code` and `message`.
* ``contract``: the contract's code in `code`.

The real answers of the modules are replayed from their golden files in
`tests/test_golden_modules.py`; this stand-in covers what those files cannot
(failures, hostile answers, other persons).
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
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
    "not_allowed_now": "FLOW-API-DELEGATION-REFUSED",
    "rate_limited": "FLOW-API-RATE-LIMITED",
}
ASSIST_CODES = {
    "invalid": "ASSIST-SETTINGS-INVALID",
    "stale": "ASSIST-SETTINGS-STALE",
    "precondition_required": "ASSIST-SETTINGS-IF-MATCH",
    "step_up_required": "ASSIST-SETTINGS-STEP-UP",
}
# Contract 3.3: at most 20 persons, a query of 2 to 64 characters.
PERSONS_MAX = 20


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
    # The whole answer to a new entry, a refusal in the module's own words for example.
    answer_to_create: tuple[int, dict[str, Any]] | None = None
    # What a refused update changes in the entry, for example a count of attempts.
    on_reject: Callable[[dict[str, Any]], None] | None = None
    step_up_window: int = 300
    export_padding: int = 0
    # Memory entries per person; a module with this set holds the category
    # `memory_entries` in its summary and export (tables keyed by category).
    memory: dict[str, list[dict[str, Any]]] | None = None
    # The export answers `step_up_required` to a token whose sign-in is too old.
    fresh_export: bool = False
    raw_body: bytes | None = None
    # An answer to every write, sent as it is (to test answers beyond the contract).
    raw_write: bytes | None = None
    # Status and contract code every item create answers with instead of creating.
    create_refusal: tuple[int, str] | None = None
    extra_groups: dict[str, Any] = field(default_factory=dict)
    # Groups left out of the answer: not meant for this person (contract, "Read all groups").
    left_out: set[str] = field(default_factory=set)
    # Version 2 shapes (kit `contract/me-contract.md`): `status` in every error,
    # an `operation_id` in every write result and `Cache-Control: no-store`.
    v2_shapes: bool = False
    # Declared item fields per collection; a create with another key answers 422.
    item_keys: dict[str, set[str]] = field(default_factory=dict)
    # Person searches allowed per person before 429 (contract 3.3).
    search_bound: int = 30
    searches: dict[str, int] = field(default_factory=dict)
    # Version 2: a created item comes with a one-time undo token (D-08, MF-21).
    issue_undo: bool = False
    undo_tokens: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    # Seconds a refusal names in `retry_after` (error envelope, 429).
    retry_after: int | None = None
    # Delegations the module holds per person (MF-17), the rows of
    # `GET .../delegations`; None: the module holds none and has no such route.
    held: dict[str, list[dict[str, Any]]] | None = None
    # Runs waiting per person that act in her name; revoking `flow.run` halts them
    # (the holder's revocation, D-09) and records when.
    waiting_runs: dict[str, list[str]] = field(default_factory=dict)
    halted: dict[str, float] = field(default_factory=dict)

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
        if code == "step_up_required":
            extra = {"max_age": 300, **extra}
        if self.style == "flow":
            own = FLOW_CODES.get(code, f"FLOW-{code.upper()}")
            body = {
                "type": f"urn:papaia:flow:error:{own}",
                "status": status,
                "code": own,
                "title": code,
                "detail": "",
                "contract_code": code,
                **extra,
            }
        elif self.style == "assist":
            own = ASSIST_CODES.get(code, f"ASSIST-{code.upper()}")
            body = {"code": own, "contract_code": code, "message": "Bitte prüfen.", **extra}
        elif self.v2_shapes:
            body = {"status": status, "code": code, **extra}
        else:
            body = {"code": code, **extra}
        return JSONResponse(body, status)

    def invalid(self, errors: list[tuple[str, str]]) -> JSONResponse:
        listed: list[dict[str, str]] = []
        for key, code in errors:
            entry = {"pointer": f"/{key}" if key else "", "code": code}
            if self.style == "assist":
                entry["module_code"] = f"ASSIST-{code.upper()}"
                entry["message"] = f"Nicht möglich: {code}"
            listed.append(entry)
        return self.error(422, "invalid", errors=listed)

    def item_etag(self, item: dict[str, Any]) -> str:
        raw = json.dumps(item, sort_keys=True)
        return '"' + hashlib.sha256(raw.encode()).hexdigest()[:12] + '"'

    def shown_item(self, item: dict[str, Any]) -> dict[str, Any]:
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
        return [self.shown_item(i) for i in items]

    def collection_etag(self, sub: str, group: str) -> str:
        raw = json.dumps(self.items.get((sub, group), []), sort_keys=True)
        return '"' + hashlib.sha256(raw.encode()).hexdigest()[:12] + '"'

    # -- the ASGI app ---------------------------------------------------------------
    def app(self) -> FastAPI:  # noqa: PLR0915 - one closure per route of the contract
        app = FastAPI()
        base = self.base_path

        if self.v2_shapes:

            @app.middleware("http")
            async def no_store(request: Request, call_next: Any) -> Response:
                response: Response = await call_next(request)
                response.headers["Cache-Control"] = "no-store"
                return response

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
                return (
                    self.error(401, "unauthorized")
                    if self.v2_shapes
                    else JSONResponse({"code": "unauthorized"}, 401)
                )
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
            groups = {gid: body for gid, body in groups.items() if gid not in self.left_out}
            return JSONResponse({"contract": self.contract, "groups": groups})

        @app.put(base + "/{group}")
        async def write(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group not in self.groups:
                return self.error(404, "unknown_group")
            if group in self.collections:
                return self.error(405, "not_allowed_now")
            sent = request.headers.get("if-match")
            if not sent:
                return self.error(428, "precondition_required")
            if sent != self.etag(sub, group):
                return self.error(412, "stale", etag=self.etag(sub, group))
            if group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            if self.raw_write is not None:
                return Response(self.raw_write, media_type="application/json")
            values = json.loads(await request.body())
            if not isinstance(values, dict):
                return self.error(400, "malformed_request")
            # The plain values object: every declared key, nothing else.
            declared = set(self.groups[group])
            errors = [(k, "unknown_key") for k in values if k not in declared]
            errors += [(k, "required") for k in declared if k not in values]
            errors += [(k, c) for k, c in self.reject.items() if k in values]
            if errors:
                return self.invalid(errors)
            self.set(sub, group, values)
            tag = self.etag(sub, group)
            result: dict[str, Any] = {"values": values, "etag": tag}
            if self.v2_shapes:
                result["operation_id"] = f"op-{self.versions[(sub, group)]}"
            return JSONResponse(result, headers={"ETag": tag})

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
                return self.error(400, "malformed_request")
            if group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            if self.answer_to_create is not None:
                status, said = self.answer_to_create
                return JSONResponse(said, status)
            if self.create_refusal is not None:
                extra: dict[str, Any] = {}
                if self.retry_after is not None:
                    extra["retry_after"] = self.retry_after
                status, code = self.create_refusal
                return self.error(status, code, **extra)
            if key and key in self.idempotent:
                return JSONResponse(self.shown_item(self.idempotent[key]), 201)
            fields = json.loads(await request.body())
            if not isinstance(fields, dict):
                return self.error(400, "malformed_request")
            known = self.item_keys.get(group)
            unknown = [(k, "unknown_key") for k in fields if known is not None and k not in known]
            if unknown:
                return self.invalid(unknown)
            items = self.items.setdefault((sub, group), [])
            item = {"id": f"i{len(items) + 1}", "state": "active", "fields": fields}
            items.append(item)
            if key:
                self.idempotent[key] = item
            answer = self.shown_item(item)
            if self.issue_undo:
                token = f"u-{len(self.undo_tokens) + 1}-{item['id']}"
                self.undo_tokens[token] = (sub, group, str(item["id"]))
                answer.update(operation_id=f"op-{item['id']}", undo_token=token)
            return JSONResponse(answer, 201)

        @app.post(base + "/undo")
        async def undo(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            body = json.loads(await request.body() or b"{}")
            taken = self.undo_tokens.pop(str(body.get("undo_token")), None)
            if taken is None or taken[0] != sub:
                return self.error(409, "undo_expired")
            _sub, group, item_id = taken
            items = self.items.get((sub, group), [])
            self.items[(sub, group)] = [i for i in items if i["id"] != item_id]
            return JSONResponse({"operation_id": f"op-undo-{item_id}"})

        @app.post(base + "/{group}/items/{item_id}/{operation}")
        async def operate(group: str, item_id: str, operation: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            items = self.items.get((sub, group), [])
            item = next((i for i in items if i["id"] == item_id), None)
            if item is None:
                return self.error(404, "unknown_item")
            if self.style == "flow" and not request.headers.get("idempotency-key"):
                return self.error(400, "malformed_request")
            sent = request.headers.get("if-match")
            if not sent:
                return self.error(428, "precondition_required")
            if sent != self.item_etag(item):
                return self.error(412, "stale")
            if item.get("state", "active") != "active" or item_id in self.not_now:
                return self.error(409, "not_allowed_now", message="Schon beendet.")
            if operation in ("renew", "update") and group in self.sensitive and not fresh(request):
                return self.error(403, "step_up_required")
            body = json.loads(await request.body() or b"{}")
            if operation == "end":
                item["state"] = "ended"
            elif operation == "delete":
                items.remove(item)
                return JSONResponse({"operation_id": f"op-del-{item_id}"})
            elif operation == "update" and self.reject:
                if self.on_reject is not None:
                    self.on_reject(item)
                return self.invalid([(k, c) for k, c in self.reject.items() if k in body])
            elif operation in ("renew", "update"):
                item["fields"].update(body)
            return JSONResponse(self.shown_item(item))

        @app.get(base + "/{group}/persons")
        async def persons(group: str, request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if group not in self.collections:
                return self.error(404, "unknown_group")
            self.searches[sub] = self.searches.get(sub, 0) + 1
            if self.searches[sub] > self.search_bound:
                response = self.error(429, "rate_limited")
                response.headers["Retry-After"] = "60"
                return response
            q = (request.query_params.get("q") or "").strip()
            if not 2 <= len(q) <= 64:  # noqa: PLR2004
                return self.error(400, "malformed_request")
            # Never the caller; only {id, display}.
            found = sorted(
                (
                    {"id": pid, "display": name}
                    for pid, name in self.people.items()
                    if pid != sub and q.casefold() in name.casefold()
                ),
                key=lambda p: p["display"],
            )
            return JSONResponse({"persons": found[:PERSONS_MAX]})

        @app.get(self.summary_path)
        async def summary(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            count = sum(1 for (s, _g) in self.values if s == sub)
            items = sum(len(v) for (s, _g), v in self.items.items() if s == sub)
            if self.v2_shapes:
                return JSONResponse(
                    {
                        "contract": 2,
                        "categories": [
                            {
                                "id": "settings",
                                "title": {"de": "Einstellungen", "en": "Settings"},
                                "count": count,
                                "purpose": {"de": "Ihre Einstellungen.", "en": "Your settings."},
                                "retention": {"de": "Bis Sie sie ändern.", "en": "Until changed."},
                            }
                        ],
                    }
                )
            return JSONResponse(
                {
                    "contract": 1,
                    "categories": [
                        {
                            "id": "settings",
                            "title": {"de": "Einstellungen", "en": "Settings"},
                            "count": count,
                            "purpose": {"de": "Ihre Einstellungen.", "en": "Your settings."},
                            "retention": {"de": "Bis Sie sie ändern.", "en": "Until changed."},
                        },
                        {
                            "id": "records",
                            "title": {"de": "Einträge", "en": "Records"},
                            "count": items,
                        },
                        *(
                            [
                                {
                                    "id": "memory_entries",
                                    "title": {"de": "Gedächtnis", "en": "Memory"},
                                    "count": len(self.memory.get(sub, [])),
                                }
                            ]
                            if self.memory is not None
                            else []
                        ),
                    ],
                }
            )

        @app.get(self.export_path)
        async def export(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            if self.fresh_export and not fresh(request):
                return self.error(403, "step_up_required")
            data: dict[str, Any] = {
                "contract": 1,
                "subject": sub,
                "data": {g: self.get(sub, g) for g in self.groups if g not in self.collections},
                "padding": "x" * self.export_padding,
            }
            if self.memory is not None:
                data["tables"] = {
                    "memory_entries": self.memory.get(sub, []),
                    "person_settings": [{"subject": sub, **self.get(sub, g)} for g in self.groups],
                }
            return JSONResponse(data)

        if self.held is not None:
            held = self.held
            # The address both holders really serve, whatever their base path is
            # (tests/test_purpose_retention.py checks it against their recordings).
            root = "/api/v1/me/delegations"

            @app.get(root)
            async def held_list(request: Request) -> Response:
                sub = await person(request)
                if isinstance(sub, Response):
                    return sub
                return JSONResponse(held.get(sub, []))

            @app.delete(root + "/{did}/{purpose}")
            async def held_revoke(did: str, purpose: str, request: Request) -> Response:
                sub = await person(request)
                if isinstance(sub, Response):
                    return sub
                row = next(
                    (
                        r
                        for r in held.get(sub, [])
                        if r["id"] == did
                        and purpose in r["purposes"]
                        and r.get("state", "active") == "active"
                    ),
                    None,
                )
                if row is None:
                    return self.error(404, "not_found")
                row["purposes"] = [p for p in row["purposes"] if p != purpose]
                if not row["purposes"]:
                    row["state"] = "revoked"
                if purpose == "flow.run":
                    for run in self.waiting_runs.pop(sub, []):
                        self.halted[run] = time.time()
                return Response(status_code=204)

        return app
