"""A stand-in of the preference store `prefs` for the area's tests (D-02).

It answers `GET` and `PUT /api/v1/preferences/me`, `GET /api/v1/channels` and
`POST /api/v1/channels/mail/test` the way the service does and keeps records in
memory; the test message is only recorded, never sent (`mail_tests`). The person comes from
the token's `sub` only; the token must carry the audience `papaia-prefs`
alone and an `azp` released for it. A write needs a strong `If-Match` and a
stale one gives 412. Every change is checked with the store's own rules
(`prefs.model`), so a value the area sends is accepted or refused exactly as
the store would, including a newly chosen channel the operator switched off
(`disabled`, ME-07-A7). The real service with its check chain, database and
audit is tested in tests/test_prefs.py.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from prefs import model
from standins.idp import IdP

ME = "/api/v1/preferences/me"
CHANNELS = "/api/v1/channels"
MAIL_TEST = "/api/v1/channels/mail/test"
AUDIENCE = "papaia-prefs"


@dataclass
class StandInPrefs:
    idp: IdP
    default_channel: str = "mail"
    time_zone: str = "Europe/Berlin"
    # Clients released for the audience (the realm sync's allow list).
    released: frozenset[str] = frozenset({"papaia-me", "papaia-flow", "papaia-studio"})
    records: dict[str, dict[str, Any]] = field(default_factory=dict)
    etags: dict[str, str] = field(default_factory=dict)
    # (method, sub, azp) of every request that passed the token check.
    calls: list[tuple[str, str, str]] = field(default_factory=list)
    # Every accepted or refused write: (sub, If-Match, body, correlation id).
    writes: list[tuple[str, str, Any, str]] = field(default_factory=list)
    # Answer the next write with this status and nothing else (429, 503, ...).
    fail_next: int | None = None
    # Answer every request with this status instead (a broken service).
    fail_with: int | None = None
    # Channels the operator switched off (`PREFS_DISABLED_CHANNELS`).
    disabled: frozenset[str] = frozenset()
    # Every test message asked for: (sub, azp, body, correlation id).
    mail_tests: list[tuple[str, str, bytes, str]] = field(default_factory=list)
    # The answer to a test message: status and, for a refusal, the envelope.
    mail_test_answer: tuple[int, dict[str, Any] | None] = (202, None)

    def record(self, sub: str) -> dict[str, Any]:
        if sub not in self.records:
            self.records[sub] = model.defaults(
                channel=self.default_channel, time_zone=self.time_zone
            )
            self.etags[sub] = "e-0"
        return self.records[sub]

    def change_elsewhere(self, sub: str, change: dict[str, Any]) -> None:
        """Another surface of the person saved in between (a new etag)."""
        self.records[sub] = model.merge(self.record(sub), change)
        self.etags[sub] = "e-" + uuid.uuid4().hex[:8]

    def set(self, sub: str, **values: Any) -> None:
        """Change a record behind the area's back, as another module would."""
        self.change_elsewhere(sub, values)

    def _principal(self, request: Request) -> tuple[str, str] | None:
        raw = request.headers.get("authorization", "")
        if not raw.startswith("Bearer "):
            return None
        try:
            claims = self.idp.decode(raw.removeprefix("Bearer "), AUDIENCE)
        except jwt.PyJWTError:
            return None
        if claims.get("aud") != AUDIENCE or claims.get("azp") not in self.released:
            return None
        sub = claims.get("sub")
        return (sub, str(claims["azp"])) if isinstance(sub, str) else None

    def _answer(self, sub: str) -> JSONResponse:
        etag = self.etags[sub]
        body = {**self.record(sub), "etag": etag, "updated_at": "2026-11-22T08:00:00Z"}
        return JSONResponse(body, headers={"ETag": f'"{etag}"', "Cache-Control": "no-store"})

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.get(ME)
        async def read(request: Request) -> Response:
            if self.fail_with is not None:
                return JSONResponse({"class": "internal"}, self.fail_with)
            who = self._principal(request)
            if who is None:
                return JSONResponse({"class": "unauthenticated"}, 401)
            self.calls.append(("GET", *who))
            self.record(who[0])
            return self._answer(who[0])

        @app.put(ME)
        async def write(request: Request) -> Response:
            if self.fail_with is not None:
                return JSONResponse({"class": "internal"}, self.fail_with)
            who = self._principal(request)
            if who is None:
                return JSONResponse({"class": "unauthenticated"}, 401)
            sub, azp = who
            self.calls.append(("PUT", sub, azp))
            self.record(sub)
            if_match = request.headers.get("if-match", "")
            raw = await request.body()
            try:
                body: Any = json.loads(raw) if raw else None
            except ValueError:
                body = None
            self.writes.append(
                (sub, if_match, body, request.headers.get("x-papaia-correlation-id", ""))
            )
            if self.fail_next is not None:
                status, self.fail_next = self.fail_next, None
                return JSONResponse({"class": "stand_in_failure"}, status)
            if not (if_match.startswith('"') and if_match.endswith('"')):
                return JSONResponse({"class": "invalid_input"}, 400)
            if if_match.strip('"') != self.etags[sub]:
                return JSONResponse({"class": "conflict"}, 412)
            try:
                change = model.parse_change(body, azp=azp)
                merged = model.merge(self.records[sub], change)
            except (model.InvalidPreferencesError, PermissionError):
                return JSONResponse({"class": "invalid_input"}, 400)
            if model.newly_disabled(self.records[sub], merged, self.disabled):
                return JSONResponse(
                    {"class": "invalid_input", "contract_code": "channel_disabled"}, 422
                )
            self.records[sub] = merged
            self.etags[sub] = "e-" + uuid.uuid4().hex[:8]
            return self._answer(sub)

        @app.get(CHANNELS)
        async def channels(request: Request) -> Response:
            if self.fail_with is not None:
                return JSONResponse({"class": "internal"}, self.fail_with)
            who = self._principal(request)
            if who is None:
                return JSONResponse({"class": "unauthenticated"}, 401)
            self.calls.append(("GET channels", *who))
            body = {
                "channels": model.channel_states(self.disabled),
                "effective_channel": model.effective_channel(self.record(who[0]), self.disabled),
            }
            return JSONResponse(body, headers={"Cache-Control": "no-store"})

        @app.post(MAIL_TEST)
        async def mail_test(request: Request) -> Response:
            if self.fail_with is not None:
                return JSONResponse({"class": "internal"}, self.fail_with)
            who = self._principal(request)
            if who is None:
                return JSONResponse({"class": "unauthenticated"}, 401)
            cid = request.headers.get("x-papaia-correlation-id", "")
            self.mail_tests.append((*who, await request.body(), cid))
            status, envelope = self.mail_test_answer
            if envelope is None:
                return JSONResponse({"channel": "mail", "status": "sent"}, status)
            return JSONResponse({**envelope, "correlation_id": cid}, status)

        return app
