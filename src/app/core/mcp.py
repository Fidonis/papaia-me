"""One tool call on a tool server of the catalog (streamable HTTP, JSON-RPC 2.0).

The area calls a tool server the way any client of the platform does:
`initialize`, `notifications/initialized` and one `tools/call`, with the
person's token exchanged for exactly the server's audience. Nothing of the
exchange is kept beyond the call: no session survives it, and an answer is
read up to the area's bound only.

`call_tool` answers the structured result of the tool, or the error class the
server refused it with (`forbidden_or_not_found` also for a 403 of the
transport). Anything outside the transport rules raises `Unanswered`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

import httpx
from papaia_kit.correlation import CORRELATION_HEADER, mcp_meta

PROTOCOL_VERSION = "2025-06-18"
MAX_SESSION_ID = 256
SESSION_ID = re.compile(r"^[!-~]+$")
HTTP_OK = 200
HTTP_FORBIDDEN = 403
NOTIFICATION_OK = frozenset({200, 202, 204})
FORBIDDEN = "forbidden_or_not_found"
# Codes a tool states at the start of its error text that the area tells the
# person apart (the search server's refusals of a file and of a data class
# above the route class); any other error text is the class `error`.
TOOL_ERROR_CODES = frozenset(
    {
        "class_exceeded",
        "no_text",
        "unsupported_file",
        "file_too_large",
        "extraction_unavailable",
        "extraction_failed",
    }
)


class Unanswered(Exception):  # noqa: N818 - a state of the server, not our failure
    pass


def message_of(content_type: str, body: bytes, request_id: int) -> dict[str, Any]:
    """The JSON-RPC response `request_id` from a JSON or event-stream answer."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Unanswered("not UTF-8") from exc
    media = content_type.split(";", 1)[0].strip().lower()
    if media == "text/event-stream":
        # An event stream ends a line with CR, LF or both. `splitlines` would also
        # cut at U+2028, U+2029 and U+0085, which stand unescaped inside the JSON.
        lines = re.split(r"\r\n|\r|\n", text)
        candidates = [line[5:].strip() for line in lines if line.startswith("data:")]
    elif media == "application/json":
        candidates = [text]
    else:
        raise Unanswered("unexpected content type")
    for candidate in candidates:
        try:
            message = json.loads(candidate)
        except (json.JSONDecodeError, RecursionError):
            continue
        if isinstance(message, dict) and message.get("id") == request_id:
            return message
    raise Unanswered("no response message")


def payload_of(message: dict[str, Any]) -> tuple[object, str | None]:
    """The structured result of the tool call, or the error class it was refused with."""
    error = message.get("error")
    if error is not None:
        data = error.get("data") if isinstance(error, dict) else None
        cls = data.get("class") if isinstance(data, dict) else None
        return None, cls if isinstance(cls, str) else "error"
    result = message.get("result")
    if not isinstance(result, dict):
        return None, "error"
    if result.get("isError") is True:
        return None, _error_code(result)
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured, None
    content = result.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        try:
            return json.loads(str(content[0].get("text", ""))), None
        except (json.JSONDecodeError, RecursionError):
            return None, "error"
    return None, "error"


def _error_code(result: dict[str, Any]) -> str:
    """The code of a tool error from `TOOL_ERROR_CODES`, else `error`; never its text."""
    content = result.get("content")
    if isinstance(content, list) and content and isinstance(content[0], dict):
        text = content[0].get("text")
        if isinstance(text, str):
            code = text.split(":", 1)[0].strip()
            if code in TOOL_ERROR_CODES:
                return code
    return "error"


async def _post(
    http: httpx.AsyncClient,
    url: str,
    headers: Mapping[str, str],
    message: dict[str, Any],
    max_bytes: int,
    *,
    wait: float | None,
) -> tuple[int, str, bytes, str | None]:
    content = json.dumps(message).encode()
    async with http.stream(
        "POST",
        url,
        headers=dict(headers),
        content=content,
        timeout=httpx.USE_CLIENT_DEFAULT if wait is None else wait,
    ) as response:
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise Unanswered("answer too large")
            chunks.append(chunk)
        return (
            response.status_code,
            response.headers.get("content-type", ""),
            b"".join(chunks),
            response.headers.get("mcp-session-id"),
        )


async def call_tool(  # noqa: PLR0913
    http: httpx.AsyncClient,
    url: str,
    token: str,
    tool: str,
    arguments: Mapping[str, Any],
    *,
    correlation_id: str,
    max_bytes: int,
    extra_headers: Mapping[str, str] | None = None,
    wait: float | None = None,
) -> tuple[object, str | None]:
    """Call `tool` with `arguments` for the person of `token`; (result, refused class).

    `wait` is how long each request waits for its answer; without it the client's own
    timeout applies, which is too short for a tool that works for longer than that.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        CORRELATION_HEADER: correlation_id,
        **(extra_headers or {}),
    }
    init = {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "papaia-me", "version": "1"},
    }
    status, ctype, body, session_id = await _post(
        http,
        url,
        headers,
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init},
        max_bytes,
        wait=wait,
    )
    if status == HTTP_FORBIDDEN:
        return None, FORBIDDEN
    if status != HTTP_OK or not isinstance(message_of(ctype, body, 1).get("result"), dict):
        raise Unanswered(f"initialize HTTP {status}")
    if session_id is not None:
        if len(session_id) > MAX_SESSION_ID or not SESSION_ID.fullmatch(session_id):
            raise Unanswered("session id outside the transport rules")
        headers["Mcp-Session-Id"] = session_id
        headers["MCP-Protocol-Version"] = PROTOCOL_VERSION
    status, _ctype, _body, _sid = await _post(
        http,
        url,
        headers,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        max_bytes,
        wait=wait,
    )
    if status not in NOTIFICATION_OK:
        raise Unanswered(f"initialized HTTP {status}")
    call = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": tool, "arguments": dict(arguments), "_meta": mcp_meta(correlation_id)},
    }
    status, ctype, body, _sid = await _post(http, url, headers, call, max_bytes, wait=wait)
    if status == HTTP_FORBIDDEN:
        return None, FORBIDDEN
    if status != HTTP_OK:
        raise Unanswered(f"tools/call HTTP {status}")
    return payload_of(message_of(ctype, body, 2))
