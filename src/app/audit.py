"""Audit rows of the area in the format `papaia.audit/1` (V-07, MF-43).

The area writes one row per sign-out, per back-channel sign-out, per ended
mandate at the connection registry, per refused exchange, per refused request
from another origin, per refused sign-in into a session another identity
took over and per write it makes in a module for the person. Each row is
checked against the kit's schema before it is written, so it can never carry
a token, a value or a text the schema has no place for. Every row goes to the
logger `papaia.audit` as one compact JSON line.

Delivery to papaia-audit: Me is one audit source (`papaia-me`) with one
outbox, the kit outbox in `prefs-db` (`prefs.relay` says why). The area has no
database and no volume (ME-36-A1), so it hands its rows to `prefs`, which
queues them in that outbox in the same sequence as its own rows. The rows of a
request are handed over before its answer leaves (`AuditHandOver`): signed
with the key of the source certificate, retried within the request, and with
one `relay_id` for all attempts, so a repeat adds nothing. When `prefs` does not
take them after the last attempt, the request is answered with an error
instead of its result, and the error log names the reason, the number of rows
and their correlation ids; nothing is dropped without a trace. The effect a
row records may have happened before (a module write, an ended session); the
module keeps its own row of it with the same correlation id.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Literal

import httpx
from papaia_kit.audit import AUDIT_FORMAT, AuditEventError
from papaia_kit.audit.outbox import prepare_row
from papaia_kit.errors import normalize_correlation_id
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from prefs.relay import (
    MAX_RELAY_ROWS,
    ME_WEB_WRITER,
    RELAY_PATH,
    SIGNATURE_HEADER,
    RelayError,
    Signer,
    encode,
    new_relay_id,
)

log = logging.getLogger("papaia.audit")
problems = logging.getLogger(__name__)

WRITER = ME_WEB_WRITER
CATALOG = "me.session"
# Rows written outside a request wait for the next hand-over; there are none in
# the area today, the bound only keeps a mistake from growing without end.
MAX_LOOSE = 1000

Result = Literal["allowed", "denied", "error"]
Effect = Literal["read", "write", "send", "delete", "check"]

# The rows of the request being answered (set by AuditHandOver).
_PENDING: ContextVar[list[dict[str, Any]] | None] = ContextVar("me_audit_rows", default=None)


class AuditRelay:
    """Hands rows to `prefs` (`POST <ME_PREFS_URL>/internal/v1/audit/rows`), signed.

    `attempts` calls at most, with the waits in between; a refusal (4xx) is not
    repeated, it would be refused again. The client is the area's client for
    `prefs` and is bound in the lifespan.
    """

    def __init__(
        self,
        prefs_url: str,
        signer: Signer,
        *,
        attempts: int = 3,
        waits: Sequence[float] = (0.2, 0.5),
        timeout: float = 2.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if attempts < 1 or len(waits) < attempts - 1:
            raise ValueError("each attempt after the first needs a wait")
        self.url = prefs_url.rstrip("/") + RELAY_PATH
        self.signer = signer
        self.attempts = attempts
        self.waits = tuple(waits)
        self.timeout = timeout
        self.clock = clock
        self.client: httpx.AsyncClient | None = None

    async def hand_over(self, rows: Sequence[dict[str, Any]]) -> bool:
        """True when `prefs` queued every row; else the error log names them."""
        for start in range(0, len(rows), MAX_RELAY_ROWS):
            chunk = rows[start : start + MAX_RELAY_ROWS]
            reason = await self._send(chunk)
            if reason is not None:
                left = rows[start:]
                problems.error(
                    "audit rows not handed to prefs (%s): %d rows, correlation ids %s",
                    reason,
                    len(left),
                    ",".join(str(row.get("correlation_id")) for row in left),
                )
                return False
        return True

    async def _send(self, rows: Sequence[dict[str, Any]]) -> str | None:
        """None when `prefs` took the rows; else the reason code of the last attempt."""
        if self.client is None:
            return "not_started"
        body = encode(rows, relay_id=new_relay_id(), issued_at=int(self.clock()))
        try:
            signature = await asyncio.to_thread(self.signer.sign, body)
        except RelayError as exc:
            return exc.reason
        headers = {"Content-Type": "application/json", SIGNATURE_HEADER: signature}
        reason = "unreachable"
        for attempt in range(self.attempts):
            if attempt:
                await asyncio.sleep(self.waits[attempt - 1])
            try:
                answer = await self.client.post(
                    self.url, content=body, headers=headers, timeout=self.timeout
                )
            except httpx.HTTPError as exc:
                reason = f"unreachable {type(exc).__name__}"
                continue
            if answer.status_code == 200:  # noqa: PLR2004
                return None
            reason = f"status {answer.status_code}"
            if 400 <= answer.status_code < 500:  # noqa: PLR2004
                break
        return reason


class AuditLog:
    def __init__(self, client_id: str, relay: AuditRelay | None = None) -> None:
        self.client_id = client_id
        self.relay = relay
        self._lock = threading.Lock()
        self._loose: list[dict[str, Any]] = []

    def _write(self, row: dict[str, Any]) -> None:
        try:
            # The kit's check of a submission; `prefs` gives the row its `source_seq`.
            prepare_row(row, 1)
        except AuditEventError as exc:
            # The check names the rule, never a value of the row.
            problems.error("audit row refused by the schema: %s", exc)
            return
        log.info(json.dumps(row, separators=(",", ":"), sort_keys=True))
        if self.relay is None:
            return
        pending = _PENDING.get()
        if pending is not None:
            pending.append(row)
            return
        with self._lock:
            if len(self._loose) >= MAX_LOOSE:
                problems.error("audit row outside a request not kept: %d rows wait", MAX_LOOSE)
                return
            self._loose.append(row)

    async def hand_over(self, rows: list[dict[str, Any]]) -> bool:
        """Hand the waiting rows and then `rows` to `prefs`; `rows` is emptied."""
        with self._lock:
            waiting, self._loose = self._loose, []
        taken, rows[:] = [*waiting, *rows], []
        if self.relay is None or not taken:
            return True
        return await self.relay.hand_over(taken)

    @staticmethod
    def _base(correlation_id: str | None, result: Result, event: str) -> dict[str, Any]:
        now = datetime.now(UTC)
        return {
            "format": AUDIT_FORMAT,
            "time": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z",
            "correlation_id": normalize_correlation_id(correlation_id),
            "writer": WRITER,
            "result": result,
            "event": event,
        }

    def operation(
        self,
        *,
        operation: str,
        effect: Effect,
        result: Result,
        sub: str,
        role: Literal["caller", "server"],
        correlation_id: str | None = None,
        error_code: str | None = None,
        count: int | None = None,
        catalog_id: str = CATALOG,
        object_ref: dict[str, str] | None = None,
    ) -> None:
        """One operation of a person on the area's sessions, or, with `catalog_id`
        of a module's entry, one write the area made in that module for the person.

        `azp` is the area's client: the session belongs to it, whichever side
        (browser or provider) asked for the operation.
        """
        row = self._base(correlation_id, result, "operation")
        row.update(
            {
                "role": role,
                "sub": sub,
                "identity_kind": "person",
                "service_account": None,
                "azp": self.client_id,
                "catalog_id": catalog_id,
                "operation": operation,
                "effect": effect,
            }
        )
        if error_code is not None:
            row["error_code"] = error_code
        if count is not None:
            row["detail"] = {"count": count}
        if object_ref is not None:
            # Type and id only, never a title or label (the schema has no place for one).
            row["object_ref"] = dict(object_ref)
        self._write(row)

    def session_taken_over(
        self, *, actor: str | None, person: str, correlation_id: str | None = None
    ) -> None:
        """A sign-in into a session another identity took over, refused (ME-34-A2).

        `sub` is the acting identity, `object_ref` the person whose session it was;
        when the token does not name the actor in a usable form, `sub` is the person.
        """
        row = self._base(correlation_id, "denied", "login_failed")
        row.update(
            {
                "role": "server",
                "sub": actor or person,
                "identity_kind": "person",
                "service_account": None,
                "azp": self.client_id,
                "catalog_id": CATALOG,
                "operation": "login",
                "effect": "check",
                "object_ref": {"type": "person", "id": person},
                "error_code": "impersonated_session",
            }
        )
        self._write(row)

    def exchange_rejected(
        self, *, sub: str, audience: str | None, reason: str, correlation_id: str | None
    ) -> None:
        row = self._base(correlation_id, "denied", "exchange_rejected")
        row.update(
            {
                "role": "caller",
                "sub": sub,
                "identity_kind": "person",
                "service_account": None,
                "azp": self.client_id,
                "error_code": reason,
            }
        )
        if audience is not None:
            row["aud"] = audience
        self._write(row)


class AuditHandOver:
    """ASGI middleware: the rows of a request reach `prefs` before its answer leaves.

    When `prefs` does not take them, the answer is replaced by `failed(request)`.
    Rows written after the answer started (a streamed export) are handed over
    when the request ends; a failure there is logged, the answer is already out.
    """

    def __init__(
        self, app: ASGIApp, *, audit: AuditLog, failed: Callable[[Request], Response]
    ) -> None:
        self.app = app
        self.audit = audit
        self.failed = failed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        audit = self.audit
        if scope["type"] != "http" or audit.relay is None:
            await self.app(scope, receive, send)
            return
        rows: list[dict[str, Any]] = []
        replaced = False

        async def guarded(message: Message) -> None:
            nonlocal replaced
            if replaced:
                return
            if message["type"] == "http.response.start" and not await audit.hand_over(rows):
                replaced = True
                await self.failed(Request(scope))(scope, receive, send)
                return
            await send(message)

        token = _PENDING.set(rows)
        try:
            await self.app(scope, receive, guarded)
        finally:
            _PENDING.reset(token)
            if rows:
                await audit.hand_over(rows)
