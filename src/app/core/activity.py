"""'Aktivität' (MF-18, GV-31): the person's own writes and the audit reads about her.

The area keeps no list of its own. Two sources are asked at the moment the
person opens the page, each with a token for exactly that audience:

- each module that declares `data.activity` (contract 2, "Activity"): the
  person's latest writes without values; the answer is checked against the
  kit's schema `activity_response`, anything else counts as unreachable;
- `papaia-audit` `GET /v1/me/reads` (governance GV-03, GV-31; W-28): each read
  or export of the audit log with a confirmed person filter about the person,
  with the time, the role (never the name of the auditor) and the period read.
  The area's client certificate identifies it; the person comes from the token.

Nothing of either answer is logged; a log line names the person's `sub`, the
source, the operation and the result only (concept 3.6).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import httpx
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from papaia_kit import schemas_dir
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id

from app.auth.oidc import OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings
from app.core.registry import Module

log = logging.getLogger(__name__)
access_log = logging.getLogger("app.access")

AUDIT_AUDIENCE = "papaia-audit"
AUDIT_PATH = "/v1/me/reads"
AUDITOR_ROLE = "papaia-auditor"
# GV-03: at most 500 reads per answer (`ME_READS_MAX` of papaia-audit).
MAX_READS = 500
READ_KEYS = frozenset({"time", "role", "from", "to", "confirmed"})
# The kit's timestamp of contract 2: RFC 3339 in UTC with `Z`.
TIMESTAMP = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(\.[0-9]{1,6})?Z\Z"
)
PERIODS = (7, 30, 90)
DEFAULT_PERIOD = 30


@cache
def _validator() -> Draft202012Validator:
    """The kit's `activity_response`; never a copy in this repository."""
    schema = json.loads((schemas_dir() / "me-contract.v2.schema.json").read_text("utf-8"))
    return Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/activity_response"})


def parse_time(raw: object) -> dt.datetime | None:
    if not isinstance(raw, str) or not TIMESTAMP.match(raw):
        return None
    try:
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass(frozen=True)
class Entry:
    time: dt.datetime
    module: Module
    action: str
    operation_id: str
    # The group or the data category the write touched.
    key: str | None = None
    correlation_id: str | None = None

    @property
    def reference(self) -> str:
        return self.correlation_id or self.operation_id


@dataclass
class ModuleActivity:
    module: Module
    state: str  # ok | none | unreachable | forbidden
    entries: list[Entry] = field(default_factory=list)


@dataclass(frozen=True)
class AuditRead:
    time: dt.datetime
    start: dt.datetime
    end: dt.datetime


@dataclass
class AuditReads:
    state: str  # ok | off | unreachable
    reads: list[AuditRead] = field(default_factory=list)


def parse_activity(module: Module, body: Any) -> list[Entry] | None:
    """The entries of a `data.activity` answer, or None when it is outside the contract."""
    if not _validator().is_valid(body):
        return None
    out: list[Entry] = []
    for raw in body["entries"]:
        moment = parse_time(raw["time"])
        if moment is None:
            return None
        out.append(
            Entry(
                time=moment,
                module=module,
                action=raw["action"],
                operation_id=raw["operation_id"],
                key=raw.get("group") or raw.get("category"),
                correlation_id=raw.get("correlation_id"),
            )
        )
    return out


def parse_reads(body: Any) -> list[AuditRead] | None:
    """The reads of a `/v1/me/reads` answer, or None when anything is outside GV-31:
    an unknown key (a name, a reason, a `sub`), another role, an open or reversed period."""
    if not isinstance(body, dict) or set(body) != {"reads"}:
        return None
    reads = body["reads"]
    if not isinstance(reads, list) or len(reads) > MAX_READS:
        return None
    out: list[AuditRead] = []
    for raw in reads:
        if not isinstance(raw, dict) or set(raw) != READ_KEYS:
            return None
        if raw["role"] != AUDITOR_ROLE or raw["confirmed"] is not True:
            return None
        at, start, end = (parse_time(raw[k]) for k in ("time", "from", "to"))
        if at is None or start is None or end is None or end < start:
            return None
        out.append(AuditRead(at, start, end))
    return out


async def bounded_get(
    http: httpx.AsyncClient, url: str, headers: dict[str, str], seconds: float, limit: int
) -> tuple[int, bytes]:
    """One GET, at most `limit` bytes within `seconds`; raises OSError otherwise."""

    async def call() -> tuple[int, bytes]:
        async with http.stream("GET", url, headers=headers) as response:
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    raise OSError("answer too large")
                chunks.append(chunk)
            return response.status_code, b"".join(chunks)

    try:
        return await asyncio.wait_for(call(), seconds)
    except (TimeoutError, httpx.HTTPError) as exc:
        raise OSError(exc.__class__.__name__) from None


class AuditReader:
    """`GET /v1/me/reads` of `papaia-audit` for the signed-in person (GV-31)."""

    def __init__(
        self, settings: Settings, http: httpx.AsyncClient | None, keeper: TokenKeeper
    ) -> None:
        self.s = settings
        self.http = http
        self.keeper = keeper

    @property
    def configured(self) -> bool:
        return self.http is not None and self.s.audit_url is not None

    def _log(self, session: Session, result: str) -> None:
        access_log.info(
            "sub=%s service=%s op=me_reads result=%s", session.sub, AUDIT_AUDIENCE, result
        )

    async def reads(self, session: Session) -> AuditReads:
        if self.http is None or self.s.audit_url is None:
            return AuditReads("off")
        try:
            token = await self.keeper.module_token(session, AUDIT_AUDIENCE)
        except SessionEnded:
            raise
        except OIDCError:
            self._log(session, "no_token")
            return AuditReads("unreachable")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: new_correlation_id(),
        }
        try:
            status, raw = await bounded_get(
                self.http,
                self.s.audit_url + AUDIT_PATH,
                headers,
                self.s.module_timeout,
                self.s.max_response_bytes,
            )
        except OSError:
            self._log(session, "unreachable")
            return AuditReads("unreachable")
        if status != 200:  # noqa: PLR2004
            self._log(session, f"status_{status}")
            return AuditReads("unreachable")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        reads = parse_reads(body)
        if reads is None:
            self._log(session, "invalid")
            return AuditReads("unreachable")
        self._log(session, "ok")
        return AuditReads("ok", reads)
