"""Stand-in for the data routes of a module of contract version 2 (kit
`contract/me-contract.md`, section Data): the summary with counts per category,
the deletion of a category (`self`) and the request of a deletion or a correction
(`request`).

It reads the person from the token's `sub` only, asks for a fresh sign-in on a
deletion whose token is older than `step_up_window`, answers a repeated
`Idempotency-Key` with the first answer, and keeps every receipt it hands out in
its deletion journal, as the contract asks, so that tests can see what the area
caused in the module.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from standins.idp import IdP

DATA = "/api/me/data"


@dataclass
class ErasureModule:
    idp: IdP
    audience: str
    # category id -> (title, mode); the order is the order of the summary.
    categories: dict[str, tuple[dict[str, str], str]]
    prefix: str = "rcpt"
    counts: dict[tuple[str, str], int] = field(default_factory=dict)
    journal: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str, dict[str, str], bytes]] = field(default_factory=list)
    answers: dict[tuple[str, str], tuple[int, dict[str, Any]]] = field(default_factory=dict)
    step_up_window: int = 300
    # Answer every deletion with this body instead (to test answers beyond the contract).
    raw_receipt: dict[str, Any] | None = None

    def problem(self, status: int, code: str) -> JSONResponse:
        return JSONResponse(
            {"type": "about:blank", "status": status, "title": code, "code": code},
            status,
            media_type="application/problem+json",
        )

    def writes(self) -> list[tuple[str, str, dict[str, str], bytes]]:
        return [c for c in self.calls if c[0] == "POST"]

    def app(self) -> FastAPI:  # noqa: C901 - one closure per route of the contract
        app = FastAPI()

        async def person(request: Request) -> tuple[str, dict[str, Any]] | Response:
            body = await request.body()
            headers = {k: v for k, v in request.headers.items() if k != "authorization"}
            self.calls.append((request.method, request.url.path, headers, body))
            auth = request.headers.get("authorization", "")
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), self.audience)
            except jwt.PyJWTError:
                return self.problem(401, "unauthorized")
            return str(claims["sub"]), claims

        @app.get(f"{DATA}/summary")
        async def summary(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            return JSONResponse(
                {
                    "contract": 2,
                    "categories": [
                        {
                            "id": cid,
                            "title": title,
                            "count": self.counts.get((sub, cid), 0),
                            "data_class": "personal",
                            "purpose": {"de": "Für die Arbeit.", "en": "For the work."},
                            "retention": {"de": "Bis Sie löschen.", "en": "Until deleted."},
                        }
                        for cid, (title, _mode) in self.categories.items()
                    ],
                }
            )

        def repeated(sub: str, request: Request) -> Response | str:
            key = request.headers.get("idempotency-key", "")
            if not key:
                return self.problem(400, "malformed_request")
            if (sub, key) in self.answers:
                status, body = self.answers[(sub, key)]
                return JSONResponse(body, status)
            return key

        def receipt(
            sub: str, key: str, status: int, body: dict[str, Any], **entry: Any
        ) -> Response:
            self.answers[(sub, key)] = (status, body)
            self.journal.append({"sub": sub, **entry, **body})
            return JSONResponse(body, status)

        @app.post(f"{DATA}/{{category}}/erase")
        async def erase(category: str, request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, claims = found
            if self.categories.get(category, ({}, ""))[1] != "self":
                return self.problem(404, "not_found")
            if time.time() - int(claims.get("auth_time") or 0) > self.step_up_window:
                return self.problem(403, "step_up_required")
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            if json.loads(await request.body() or b"null") != {}:
                return self.problem(400, "malformed_request")
            if self.raw_receipt is not None:
                return JSONResponse(self.raw_receipt)
            deleted = self.counts.get((sub, category), 0)
            self.counts[(sub, category)] = 0
            n = len(self.journal) + 1
            return receipt(
                sub,
                key,
                200,
                {
                    "receipt_id": f"{self.prefix}-{n:04d}",
                    "operation_id": f"op-{self.prefix}-{n}",
                    "mode": "self",
                    "state": "done",
                    "deleted": deleted,
                },
                category=category,
                correlation_id=request.headers.get("x-papaia-correlation-id"),
            )

        @app.post(f"{DATA}/{{category}}/erasure-request")
        async def erasure_request(category: str, request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            sub, _claims = found
            if self.categories.get(category, ({}, ""))[1] != "request":
                return self.problem(404, "not_found")
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            body = json.loads(await request.body() or b"null")
            if not isinstance(body, dict) or set(body) - {"kind", "note"}:
                return self.problem(400, "malformed_request")
            n = len(self.journal) + 1
            return receipt(
                sub,
                key,
                202,
                {
                    "receipt_id": f"req-{self.prefix}-{n:04d}",
                    "operation_id": f"op-{self.prefix}-{n}",
                    "mode": "request",
                    "state": "registered",
                },
                category=category,
                kind=body.get("kind", "erasure"),
                note=body.get("note"),
                correlation_id=request.headers.get("x-papaia-correlation-id"),
            )

        return app
