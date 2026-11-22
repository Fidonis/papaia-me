"""A stand-in MCP server with the standard operation `describe_access` (V-05, PLT-10).

It answers the JSON-RPC calls of the streamable HTTP transport the area makes
(`initialize`, `notifications/initialized`, `tools/call`), checks the bearer
token against its own audience and answers `describe_access` for the person in
the token only. What it was asked and by whom is recorded for the checks; the
token itself is never kept.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from standins.idp import IdP

SESSION = "stand-in-mcp-session"


@dataclass
class Call:
    method: str
    tool: str | None
    sub: str | None
    azp: str | None
    aud: Any
    correlation_id: str
    session: str


@dataclass
class StandInMcp:
    idp: IdP
    audience: str
    # Scopes per person (`sub`); a person without an entry is refused with
    # `forbidden_or_not_found`, like a target system that gives no existence answer.
    scopes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Answer this instead of the structured result (a server outside the contract).
    raw_result: Any = None
    # Answer the tool call as an event stream, as streamable HTTP may.
    event_stream: bool = False
    calls: list[Call] = field(default_factory=list)

    def _error(self, rid: object, cls: str, cid: str) -> JSONResponse:
        data = {
            "code": "PROBE-403",
            "class": cls,
            "message": "Nicht verfügbar.",
            "hint": "",
            "correlation_id": cid,
            "retryable": False,
        }
        return JSONResponse(
            {"jsonrpc": "2.0", "id": rid, "error": {"code": -32003, "message": cls, "data": data}}
        )

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.post("/mcp")
        async def mcp(request: Request) -> Response:
            message = json.loads(await request.body())
            method = str(message.get("method"))
            params = message.get("params") or {}
            tool = params.get("name") if method == "tools/call" else None
            cid = request.headers.get("x-papaia-correlation-id", "")
            claims: dict[str, Any] = {}
            auth = request.headers.get("authorization", "")
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), self.audience)
            except jwt.PyJWTError:
                claims = {}
            self.calls.append(
                Call(
                    method,
                    tool,
                    claims.get("sub"),
                    claims.get("azp"),
                    claims.get("aud"),
                    cid,
                    request.headers.get("mcp-session-id", ""),
                )
            )
            if not claims:
                return JSONResponse({"class": "unauthenticated"}, 401)
            rid = message.get("id")
            if method == "initialize":
                result: dict[str, Any] = {
                    "protocolVersion": params.get("protocolVersion"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "stand-in", "version": "1"},
                }
                return JSONResponse(
                    {"jsonrpc": "2.0", "id": rid, "result": result},
                    headers={"Mcp-Session-Id": SESSION},
                )
            if method.startswith("notifications/"):
                return Response(status_code=202)
            if method != "tools/call" or tool != "describe_access":
                return self._error(rid, "invalid_input", cid)
            if params.get("arguments") != {}:
                return self._error(rid, "invalid_input", cid)
            sub = str(claims["sub"])
            if self.raw_result is not None:
                payload: Any = self.raw_result
            elif sub not in self.scopes:
                return self._error(rid, "forbidden_or_not_found", cid)
            else:
                payload = {"scopes": self.scopes[sub], "as_of": "2026-11-22T10:00:00Z"}
            result = {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "structuredContent": payload,
            }
            answer = {"jsonrpc": "2.0", "id": rid, "result": result}
            if self.event_stream:
                body = f"event: message\ndata: {json.dumps(answer)}\n\n"
                return Response(body, media_type="text/event-stream")
            return JSONResponse(answer)

        return app
