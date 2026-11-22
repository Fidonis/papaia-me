"""Stand-in for the core service `prefs` (architecture D-02) inside the test network.

It answers `GET` and `PUT /api/v1/preferences/me` the way the service does: the
person comes from the token's `sub` only, the token must carry the audience
`papaia-prefs` alone and an `azp` released for it, a write needs a strong
`If-Match` and a stale one gives 412, and every change is checked with the
service's own rules (`prefs.model`). Nothing is stored outside the process.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from prefs import model
from standins.idp import IdP

AUDIENCE = "papaia-prefs"
ME = "/api/v1/preferences/me"
INITIAL_ETAG = "0"


@dataclass
class StandInPrefs:
    idp: IdP
    # Clients released for the audience (the realm sync's allow list).
    released: frozenset[str] = frozenset({"papaia-me", "papaia-flow", "papaia-studio"})
    default_time_zone: str = "Europe/Berlin"
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    etags: dict[str, str] = field(default_factory=dict)
    # (method, sub, azp) of every request that passed the token check.
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    # Answer every request with this status instead (a broken service).
    fail_with: int | None = None

    def defaults(self) -> dict[str, Any]:
        return model.defaults(channel="mail", time_zone=self.default_time_zone)

    def record(self, sub: str) -> dict[str, Any]:
        stored = self.records.get(sub, {})
        return {
            **model.load(stored, self.defaults()),
            "etag": self.etags.get(sub, INITIAL_ETAG),
        }

    def set(self, sub: str, **values: Any) -> None:
        """Change a record behind the area's back, as another module would."""
        self.records[sub] = model.merge(
            model.load(self.records.get(sub, {}), self.defaults()), values
        )
        self.etags[sub] = secrets.token_urlsafe(12)

    def _principal(self, request: Request) -> tuple[str, str] | None:
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer "):
            return None
        try:
            claims = self.idp.decode(header[7:], AUDIENCE)
        except jwt.PyJWTError:
            return None
        if claims.get("aud") != AUDIENCE or claims.get("azp") not in self.released:
            return None
        return str(claims["sub"]), str(claims["azp"])

    def app(self) -> FastAPI:
        app = FastAPI()

        def answer(body: dict[str, Any]) -> JSONResponse:
            return JSONResponse(body, headers={"ETag": f'"{body["etag"]}"'})

        def problem(status: int, klass: str) -> JSONResponse:
            return JSONResponse({"class": klass, "code": "PK-STAND-IN"}, status)

        @app.get(ME)
        async def read(request: Request) -> JSONResponse:
            if self.fail_with is not None:
                return problem(self.fail_with, "internal")
            who = self._principal(request)
            if who is None:
                return problem(401, "unauthenticated")
            self.calls.append(("GET", *who))
            return answer(self.record(who[0]))

        @app.put(ME)
        async def write(request: Request) -> JSONResponse:
            if self.fail_with is not None:
                return problem(self.fail_with, "internal")
            who = self._principal(request)
            if who is None:
                return problem(401, "unauthenticated")
            sub, azp = who
            self.calls.append(("PUT", sub, azp))
            expected = request.headers.get("if-match", "")
            if not (expected.startswith('"') and expected.endswith('"')):
                return problem(400, "invalid_input")
            if expected[1:-1] != self.etags.get(sub, INITIAL_ETAG):
                return problem(412, "conflict")
            try:
                change = model.parse_change(await request.json(), azp=azp)
                current = model.load(self.records.get(sub, {}), self.defaults())
                merged = model.merge(current, change)
            except (ValueError, model.ForeignWelcomeKeyError):
                return problem(400, "invalid_input")
            if model.changed_fields(current, merged) or sub not in self.etags:
                self.records[sub] = merged
                self.etags[sub] = secrets.token_urlsafe(12)
            return answer(self.record(sub))

        return app
