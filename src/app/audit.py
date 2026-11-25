"""Audit rows of the area in the format `papaia.audit/1` (V-07, MF-43).

The area writes one row per sign-out, per back-channel sign-out, per ended
mandate at the connection registry, per refused exchange, per refused request
from another origin and per refused sign-in into a session another identity
took over. Each row is checked against the kit's schema before it is written,
so it can never carry a token, a value or a text the schema has no place for. Rows go to the logger
`papaia.audit` as one compact JSON line each; the area has no database and no
volume of its own, so the delivery to `papaia-audit` reads them from there.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
from datetime import UTC, datetime
from typing import Any, Literal

from papaia_kit.audit import AUDIT_FORMAT, AuditEventError, validate_event
from papaia_kit.errors import normalize_correlation_id

log = logging.getLogger("papaia.audit")
problems = logging.getLogger(__name__)

WRITER = "papaia-me/me-web"
CATALOG = "me.session"

Result = Literal["allowed", "denied", "error"]
Effect = Literal["read", "write", "send", "delete", "check"]


class AuditLog:
    def __init__(self, client_id: str) -> None:
        self.client_id = client_id
        self._seq = itertools.count(1)
        self._lock = threading.Lock()

    def _write(self, row: dict[str, Any]) -> None:
        with self._lock:
            row["source_seq"] = next(self._seq)
            try:
                validate_event(row)
            except AuditEventError as exc:
                # The check names the rule, never a value of the row.
                problems.error("audit row refused by the schema: %s", exc)
                return
            log.info(json.dumps(row, separators=(",", ":"), sort_keys=True))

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
