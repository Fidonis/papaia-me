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
- `papaia-audit` `GET /v1/me/operations` (papaia-kit#105, "Person route"): the
  person's own operations with effect write, send or delete through any module,
  also through Work, the chat or an add-on's tool server, one entry per
  operation, without values and without object ids. Same client, token and
  bounds as the reads; only the first page (at most 100) is read.

Nothing of either answer is logged; a log line names the person's `sub`, the
source, the operation and the result only (concept 3.6).
"""

from __future__ import annotations

import asyncio
import copy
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
from papaia_kit.audit import audit_schema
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
OPERATIONS_PATH = "/v1/me/operations"
# The route answers at most 100 operations per page; only the first is read.
OPERATIONS_LIMIT = 100
OPERATION_KEYS = frozenset(
    {"time", "catalog_id", "operation", "effect", "result", "correlation_id"}
)

# The answer of `GET /v1/me/operations` as papaia-kit#105 defines it (audit.v1
# 1.5.0, `person_operation` and `person_operations_page`), resolved against the
# `$defs` of the audit.v1 schema of the installed kit. Kit 0.3.1 carries neither definition
# nor a helper: replace this local copy and `parse_operations` with
# `papaia_kit.audit.person.validate_person_page` once a kit release has it.
_PERSON_OPERATION = {
    "type": "object",
    "additionalProperties": False,
    "required": sorted(OPERATION_KEYS),
    "properties": {
        "time": {"$ref": "#/$defs/body/properties/time"},
        "catalog_id": {
            "allOf": [
                {"$ref": "#/$defs/body/properties/catalog_id"},
                {"type": "string"},
            ]
        },
        "operation": {
            "allOf": [
                {"$ref": "#/$defs/body/properties/operation"},
                {"type": "string"},
            ]
        },
        "effect": {"enum": ["write", "send", "delete"]},
        "result": {"$ref": "#/$defs/body/properties/result"},
        "correlation_id": {"$ref": "#/$defs/correlation_id"},
        "object_type": {"$ref": "#/$defs/object_ref/properties/type"},
        "data_class": {
            "allOf": [
                {"$ref": "#/$defs/body/properties/data_class"},
                {"type": "string"},
            ]
        },
    },
}
_PERSON_OPERATIONS_PAGE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["operations", "next_page_token"],
    "properties": {
        "operations": {"type": "array", "maxItems": OPERATIONS_LIMIT, "items": _PERSON_OPERATION},
        "next_page_token": {
            "anyOf": [
                {
                    "allOf": [
                        {"$ref": "#/$defs/token_free"},
                        {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 256,
                            "pattern": "^[A-Za-z0-9._-]+$(?!\\n)",
                        },
                    ]
                },
                {"type": "null"},
            ]
        },
    },
}


@cache
def _operations_validator() -> Draft202012Validator:
    """The page definition beside the `$defs` of the kit's audit.v1 schema."""
    defs = copy.deepcopy(audit_schema()["$defs"])
    return Draft202012Validator({"$defs": defs, **_PERSON_OPERATIONS_PAGE})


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


@dataclass(frozen=True)
class Operation:
    """One of the person's own operations as `papaia-audit` answers it, without values."""

    time: dt.datetime
    catalog_id: str
    operation: str
    effect: str  # write | send | delete
    result: str  # allowed | denied | error
    correlation_id: str
    object_type: str | None = None
    data_class: str | None = None


@dataclass
class AuditOperations:
    state: str  # ok | off | unreachable
    operations: list[Operation] = field(default_factory=list)
    # The service holds older operations than the page read here.
    more: bool = False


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


def parse_operations(body: Any) -> list[Operation] | None:
    """The operations of a `/v1/me/operations` answer, or None when anything is outside
    the kit's `person_operations_page`: an unknown key (an object id, a detail, the
    source), another effect, a time without milliseconds, more than 100 entries."""
    if not _operations_validator().is_valid(body):
        return None
    out: list[Operation] = []
    for raw in body["operations"]:
        moment = parse_time(raw["time"])
        if moment is None:
            return None
        out.append(
            Operation(
                time=moment,
                catalog_id=raw["catalog_id"],
                operation=raw["operation"],
                effect=raw["effect"],
                result=raw["result"],
                correlation_id=raw["correlation_id"],
                object_type=raw.get("object_type"),
                data_class=raw.get("data_class"),
            )
        )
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

    def _log(self, session: Session, result: str, op: str = "me_reads") -> None:
        access_log.info(
            "sub=%s service=%s op=%s result=%s", session.sub, AUDIT_AUDIENCE, op, result
        )

    async def _get(self, session: Session, path: str, op: str) -> tuple[str, Any]:
        """("ok", body) of one GET for the person, else ("off" | "unreachable", None)."""
        if self.http is None or self.s.audit_url is None:
            return "off", None
        try:
            token = await self.keeper.module_token(session, AUDIT_AUDIENCE)
        except SessionEnded:
            raise
        except OIDCError:
            self._log(session, "no_token", op)
            return "unreachable", None
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: new_correlation_id(),
        }
        try:
            status, raw = await bounded_get(
                self.http,
                self.s.audit_url + path,
                headers,
                self.s.module_timeout,
                self.s.max_response_bytes,
            )
        except OSError:
            self._log(session, "unreachable", op)
            return "unreachable", None
        if status != 200:  # noqa: PLR2004
            self._log(session, f"status_{status}", op)
            return "unreachable", None
        try:
            return "ok", json.loads(raw)
        except ValueError:
            return "ok", None

    async def reads(self, session: Session) -> AuditReads:
        state, body = await self._get(session, AUDIT_PATH, "me_reads")
        if state != "ok":
            return AuditReads(state)
        reads = parse_reads(body)
        if reads is None:
            self._log(session, "invalid")
            return AuditReads("unreachable")
        self._log(session, "ok")
        return AuditReads("ok", reads)

    async def operations(self, session: Session) -> AuditOperations:
        """The first page of the person's own operations (`GET /v1/me/operations`)."""
        op = "me_operations"
        state, body = await self._get(session, f"{OPERATIONS_PATH}?limit={OPERATIONS_LIMIT}", op)
        if state != "ok":
            return AuditOperations(state)
        operations = parse_operations(body)
        if operations is None:
            self._log(session, "invalid", op)
            return AuditOperations("unreachable")
        self._log(session, "ok", op)
        return AuditOperations("ok", operations, more=body["next_page_token"] is not None)
