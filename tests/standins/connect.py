"""A stand-in connection registry with the person operations Mein Bereich uses.

It answers `GET /api/v1/me/accounts`, `/api/v1/me/mandates`, `/api/v1/me/uses`
and `DELETE /api/v1/me/mandates/{account}/{service}` for the person of the
bearer token only, like the registry: the token must name the audience
`papaia-connections` and the client `papaia-me`. What it was asked and for whom
is recorded for the checks; the token itself is never kept. `answer` replaces
the regular answer of a path (a registry outside the contract), `status`
forces an HTTP status for the end of a mandate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from papaia_kit.errors import build_envelope

from standins.idp import IdP

AUDIENCE = "papaia-connections"
PERSON_CLIENT = "papaia-me"
# The kit code the registry answers a forced status with.
CODES = {
    401: "PK-AUTH-001",
    403: "PK-ACCESS-001",
    404: "PK-ACCESS-001",
    409: "PK-CONFLICT-001",
    500: "PK-INTERNAL-001",
    502: "PK-UPSTREAM-001",
    503: "PK-UPSTREAM-001",
}


@dataclass
class Asked:
    method: str
    path: str
    sub: str | None
    azp: str | None
    aud: Any
    correlation_id: str


@dataclass
class StandInRegistry:
    idp: IdP
    # Per person (`sub`): accounts, mandates and uses as the registry answers them.
    accounts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    mandates: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    uses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Path -> (status, JSON body) instead of the regular answer.
    answer: dict[str, tuple[int, Any]] = field(default_factory=dict)
    # Status of `DELETE .../mandates/...` instead of the regular one.
    status: int | None = None
    asked: list[Asked] = field(default_factory=list)

    def _claims(self, request: Request) -> dict[str, Any] | None:
        auth = request.headers.get("authorization", "")
        try:
            claims = self.idp.decode(auth.removeprefix("Bearer "), AUDIENCE)
        except jwt.PyJWTError:
            return None
        if claims.get("azp") != PERSON_CLIENT:
            return None
        return claims

    def redeem(self, sub: str, account: str, service: str, at: str) -> bool:
        """A module's use of the person's account, as the registry decides it.

        The registry lends an account to a module only while that module holds a
        mandate on it; a use it allows shows in the person's uses.
        """
        own = {a.get("id") for a in self.accounts.get(sub, [])}
        held = {(m.get("account"), m.get("service")) for m in self.mandates.get(sub, [])}
        if account not in own or (account, service) not in held:
            return False
        self.uses.setdefault(sub, []).insert(0, {"service": service, "account": account, "at": at})
        return True

    def _error(self, code: str, status: int, cid: str) -> JSONResponse:
        envelope = build_envelope(code, correlation_id=cid, status=status)
        return JSONResponse(envelope.to_dict(), envelope.status)

    def app(self) -> FastAPI:
        app = FastAPI()

        async def answered(request: Request, kind: str) -> Response:
            claims = self._claims(request)
            cid = request.headers.get("x-papaia-correlation-id", "")
            self.asked.append(
                Asked(
                    request.method,
                    request.url.path,
                    None if claims is None else claims.get("sub"),
                    None if claims is None else claims.get("azp"),
                    None if claims is None else claims.get("aud"),
                    cid,
                )
            )
            if claims is None:
                return self._error("PK-AUTH-001", 401, cid)
            if request.url.path in self.answer:
                status, body = self.answer[request.url.path]
                return JSONResponse(body, status)
            table = {"accounts": self.accounts, "mandates": self.mandates, "uses": self.uses}
            return JSONResponse({kind: table[kind].get(str(claims["sub"]), [])})

        @app.get("/api/v1/me/accounts")
        async def accounts(request: Request) -> Response:
            return await answered(request, "accounts")

        @app.get("/api/v1/me/mandates")
        async def mandates(request: Request) -> Response:
            return await answered(request, "mandates")

        @app.get("/api/v1/me/uses")
        async def uses(request: Request) -> Response:
            return await answered(request, "uses")

        @app.delete("/api/v1/me/mandates/{account}/{service}")
        async def end(request: Request, account: str, service: str) -> Response:
            claims = self._claims(request)
            cid = request.headers.get("x-papaia-correlation-id", "")
            self.asked.append(
                Asked(
                    "DELETE",
                    request.url.path,
                    None if claims is None else claims.get("sub"),
                    None if claims is None else claims.get("azp"),
                    None if claims is None else claims.get("aud"),
                    cid,
                )
            )
            if claims is None:
                return self._error("PK-AUTH-001", 401, cid)
            if self.status is not None:
                if self.status == 204:  # noqa: PLR2004
                    return Response(status_code=204)
                return self._error(CODES[self.status], self.status, cid)
            sub = str(claims["sub"])
            own = {a.get("id") for a in self.accounts.get(sub, [])}
            if account not in own:
                return self._error("PK-ACCESS-001", 404, cid)
            kept = [
                m
                for m in self.mandates.get(sub, [])
                if (m.get("account"), m.get("service")) != (account, service)
            ]
            self.mandates[sub] = kept
            return Response(status_code=204)

        return app
