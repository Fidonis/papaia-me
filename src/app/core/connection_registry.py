"""Client of the connection registry: the person's accounts, mandates and uses (MF-16, ME-13).

The registry (`papaia-connect`, PLT-53) is the one store of saved
credentials. It answers `GET /api/v1/me/accounts`, `/api/v1/me/mandates` and
`/api/v1/me/uses` and `DELETE /api/v1/me/mandates/{account}/{service}` for the
person of the token; no request here names a person. This client

- takes the registry's address from the platform catalog entry `connect`
  only: without that entry (or with one it cannot use) the feature is off and
  nothing is called, not even the exchange;
- uses the signed-in person's token, exchanged through the token keeper for
  exactly the audience `papaia-connect`; never a service identity;
- talks mutual TLS with the area's client certificate and the platform CA only
  (`connect_tls`); without the files the registry is not called;
- keeps of every answer only what the page shows (label, target name and
  services of an account; account, service, start, last use and end of a
  mandate; service, account and time of a use), bounded in length and number,
  and drops everything else; the registry never returns credentials, and none
  would be kept if it did;
- treats 204 and 404 to the end of a mandate as ended (the operation is
  idempotent) and writes one `papaia.audit/1` row for it; every other answer
  is an error in the kit's error model, without an audit row.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlsplit

import httpx
from papaia_kit.catalog import Catalog
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id
from papaia_kit.errors import (
    ErrorClass,
    ErrorEnvelope,
    build_envelope,
    load_catalog,
    parse_envelope,
)

from app.audit import AuditLog
from app.auth.oidc import ModuleTokenError, OIDCError
from app.auth.session import Session
from app.auth.tokens import TokenKeeper
from app.config import Settings, connect_tls

access_log = logging.getLogger("app.access")

ENTRY = "connect"
AUDIENCE = "papaia-connect"
ACCOUNTS = "/api/v1/me/accounts"
MANDATES = "/api/v1/me/mandates"
USES = "/api/v1/me/uses"
# Ids of accounts and services: what the registry issues (hex ids, module names).
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$(?!\n)")
HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,252}[A-Za-z0-9])?$")
MAX_ACCOUNTS = 200
MAX_MANDATES = 1000
MAX_USES = 200
MAX_SERVICES = 64
MAX_LABEL = 80
MAX_TIME = 40
HTTP_OK = 200
HTTP_NO_CONTENT = 204
HTTP_NOT_FOUND = 404
# Class of an answer that carries no valid error envelope, by HTTP status.
STATUS_CLASS = {
    401: ErrorClass.UNAUTHENTICATED,
    403: ErrorClass.FORBIDDEN_OR_NOT_FOUND,
    404: ErrorClass.FORBIDDEN_OR_NOT_FOUND,
    409: ErrorClass.CONFLICT,
    429: ErrorClass.RATE_LIMITED,
    502: ErrorClass.UPSTREAM_UNAVAILABLE,
    503: ErrorClass.UPSTREAM_UNAVAILABLE,
    504: ErrorClass.UPSTREAM_UNAVAILABLE,
}


class RegistryOff(Exception):  # noqa: N818 - a state of the installation, not a failure
    """The catalog has no usable entry `connect`; nothing is called."""


class RegistryError(Exception):
    """An answer other than the expected one, in the kit's error model."""

    def __init__(self, envelope: ErrorEnvelope) -> None:
        super().__init__(f"{envelope.error_class.value} ({envelope.code})")
        self.envelope = envelope


class RegistryNotReleased(RegistryError):  # noqa: N818 - a state of the installation
    """The provider refuses the exchange for `papaia-connect` (`forbidden_or_not_found`):
    the pairing `papaia-me -> papaia-connect` is not approved yet. Not a fault that
    passes; the pages say so calmly instead of showing an error."""


@dataclass(frozen=True)
class Endpoint:
    base: str
    running: bool


@dataclass(frozen=True)
class Account:
    id: str
    label: str | None
    target: str | None
    services: tuple[str, ...]


@dataclass(frozen=True)
class Mandate:
    account: str
    service: str
    granted_at: datetime | None = None
    last_used_at: datetime | None = None
    ends_at: datetime | None = None


@dataclass(frozen=True)
class Use:
    service: str
    account: str
    at: datetime


@dataclass(frozen=True)
class Overview:
    accounts: tuple[Account, ...]
    mandates: tuple[Mandate, ...]
    uses: tuple[Use, ...]


def valid_id(value: object) -> bool:
    return _id(value) is not None


def _id(value: object) -> str | None:
    """The value when it is an id of an account or a service, else None."""
    return value if isinstance(value, str) and ID.fullmatch(value) is not None else None


def _time(value: object) -> datetime | None:
    """An ISO 8601 time with a zone; anything else (also "", "no end") is None."""
    if not isinstance(value, str) or not value or len(value) > MAX_TIME:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _list(payload: object, key: str) -> list[Any] | None:
    if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
        return None
    return payload[key]  # type: ignore[no-any-return]


def _accounts(payload: object) -> tuple[Account, ...] | None:
    items = _list(payload, "accounts")
    if items is None:
        return None
    out: list[Account] = []
    for item in items:
        if len(out) >= MAX_ACCOUNTS:
            break
        if not isinstance(item, dict) or not valid_id(item.get("id")):
            continue
        label = item.get("label")
        target = item.get("target")
        target_id = target.get("id") if isinstance(target, dict) else None
        raw = item.get("services")
        services = [s for s in raw if valid_id(s)] if isinstance(raw, list) else []
        out.append(
            Account(
                id=item["id"],
                label=label if isinstance(label, str) and 0 < len(label) <= MAX_LABEL else None,
                target=target_id if valid_id(target_id) else None,
                services=tuple(dict.fromkeys(services))[:MAX_SERVICES],
            )
        )
    return tuple(out)


def _mandates(payload: object) -> tuple[Mandate, ...] | None:
    items = _list(payload, "mandates")
    if items is None:
        return None
    out: list[Mandate] = []
    for item in items:
        if len(out) >= MAX_MANDATES:
            break
        if not isinstance(item, dict):
            continue
        account, service = _id(item.get("account")), _id(item.get("service"))
        if account is None or service is None:
            continue
        out.append(
            Mandate(
                account=account,
                service=service,
                granted_at=_time(item.get("granted_at")),
                last_used_at=_time(item.get("last_used_at")),
                ends_at=_time(item.get("expires_at")),
            )
        )
    return tuple(out)


def _uses(payload: object) -> tuple[Use, ...] | None:
    items = _list(payload, "uses")
    if items is None:
        return None
    out: list[Use] = []
    for item in items:
        if len(out) >= MAX_USES:
            break
        if not isinstance(item, dict):
            continue
        account, service, at = (
            _id(item.get("account")),
            _id(item.get("service")),
            _time(item.get("at")),
        )
        if account is None or service is None or at is None:
            continue
        out.append(Use(service=service, account=account, at=at))
    return tuple(out)


def parse_accounts(payload: object) -> tuple[Account, ...]:
    """The accounts of an answer; an item outside the contract is left out."""
    return _accounts(payload) or ()


def parse_mandates(payload: object) -> tuple[Mandate, ...]:
    return _mandates(payload) or ()


def parse_uses(payload: object) -> tuple[Use, ...]:
    return _uses(payload) or ()


def with_last_use(mandates: tuple[Mandate, ...], uses: tuple[Use, ...]) -> tuple[Mandate, ...]:
    """Each mandate with its last use, from the person's uses when the registry names none."""
    last: dict[tuple[str, str], datetime] = {}
    for use in uses:
        key = (use.account, use.service)
        if key not in last or use.at > last[key]:
            last[key] = use.at
    return tuple(
        m
        if m.last_used_at is not None or (m.account, m.service) not in last
        else Mandate(m.account, m.service, m.granted_at, last[(m.account, m.service)], m.ends_at)
        for m in mandates
    )


def _error(cls: ErrorClass, correlation_id: str) -> RegistryError:
    code = load_catalog().class_codes[cls]
    return RegistryError(build_envelope(code, correlation_id=correlation_id))


def endpoint_of(catalog: Catalog | None) -> Endpoint | None:
    """The registry's https address from the catalog entry `connect`, or None.

    The entry must be the registry as a person client reaches it: kind `rest`,
    audience exactly `papaia-connect`, persons accepted and an https address
    without query or fragment (the registry speaks mutual TLS only).
    """
    entry = catalog.entry(ENTRY) if catalog is not None else None
    if entry is None or entry.kind != "rest":
        return None
    data = entry.data
    address = data.get("address")
    if data.get("audience") != AUDIENCE or "person" not in (data.get("identity") or ()):
        return None
    if not isinstance(address, str):
        return None
    parts = urlsplit(address)
    try:
        parts.port  # noqa: B018 - raises on a port outside the range
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme != "https" or not HOST.match(host) or parts.query or parts.fragment:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    running = entry.state is None or entry.state.value == "running"
    return Endpoint(base=address.rstrip("/"), running=running)


class RegistryClient:
    """Reads and ends for the signed-in person only; one instance per running area."""

    def __init__(
        self,
        settings: Settings,
        keeper: TokenKeeper,
        audit: AuditLog,
        catalog: Callable[[], Catalog | None],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.s = settings
        self.keeper = keeper
        self.audit = audit
        self.catalog = catalog
        self.transport = transport

    def endpoint(self) -> Endpoint | None:
        return endpoint_of(self.catalog())

    def available(self) -> bool:
        """Whether the catalog names a registry this client can call."""
        return self.endpoint() is not None

    def paired(self) -> bool:
        """Whether the area holds the client files the registry asks for (the pairing).

        The core mounts them only while the profiles `me` and `connect` are both
        on; without them every call would fail the handshake, so the pages leave the
        registry out instead of showing an error.
        """
        s = self.s
        return None not in (
            s.connect_ca_file,
            s.connect_cert_file,
            s.connect_key_file,
        )

    def ready(self) -> bool:
        """Catalog entry and pairing: only then do the pages show the registry."""
        return self.paired() and self.available()

    # --- reads ---------------------------------------------------------------

    async def accounts(self, session: Session) -> tuple[Account, ...]:
        payload = await self._read(session, ACCOUNTS)
        return self._checked(_accounts(payload))

    async def mandates(self, session: Session) -> tuple[Mandate, ...]:
        return self._checked(_mandates(await self._read(session, MANDATES)))

    async def uses(self, session: Session) -> tuple[Use, ...]:
        return self._checked(_uses(await self._read(session, USES)))

    async def overview(self, session: Session) -> Overview:
        """Accounts, mandates (with their last use) and uses with one exchanged token."""
        base, cid = self._base(), new_correlation_id()
        token = await self._token(session, cid)
        a, m, u = await asyncio.gather(
            self._get(session, base, ACCOUNTS, token, cid),
            self._get(session, base, MANDATES, token, cid),
            self._get(session, base, USES, token, cid),
        )
        accounts, mandates, uses = (
            self._checked(_accounts(a), cid),
            self._checked(_mandates(m), cid),
            self._checked(_uses(u), cid),
        )
        return Overview(accounts, with_last_use(mandates, uses), uses)

    # --- ending a mandate ----------------------------------------------------

    async def end_mandate(self, session: Session, account_id: object, service_id: object) -> str:
        """End the mandate of `service` on the person's `account`; the correlation id.

        204 and 404 both mean the mandate is not running any more. The path is
        built from validated ids only; an id outside the rule is refused before
        any exchange or request.
        """
        base, cid = self._base(), new_correlation_id()
        account, service = _id(account_id), _id(service_id)
        if account is None or service is None:
            raise _error(ErrorClass.INVALID_INPUT, cid)
        token = await self._token(session, cid)
        path = f"{MANDATES}/{quote(account, safe='')}/{quote(service, safe='')}"
        status, _ctype, body = await self._call(session, "DELETE", base, path, token=token, cid=cid)
        if status not in (HTTP_NO_CONTENT, HTTP_NOT_FOUND):
            raise self._refused(status, body, cid)
        self.audit.operation(
            operation="end_mandate",
            effect="delete",
            result="allowed",
            sub=session.sub,
            role="caller",
            correlation_id=cid,
            catalog_id=ENTRY,
            object_ref={"type": "mandate", "id": account},
        )
        return cid

    # --- transport -----------------------------------------------------------

    def _base(self) -> str:
        endpoint = self.endpoint()
        if endpoint is None:
            raise RegistryOff("no catalog entry connect")
        if not endpoint.running:
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, new_correlation_id())
        return endpoint.base

    def _checked[T](self, value: T | None, cid: str | None = None) -> T:
        if value is None:
            raise _error(ErrorClass.CONTRACT_MISMATCH, cid or new_correlation_id())
        return value

    async def _token(self, session: Session, cid: str) -> str:
        if connect_tls(self.s) is None:
            # No client certificate: the registry would refuse the handshake, so
            # neither the exchange nor the request is made.
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, cid)
        try:
            return await self.keeper.module_token(session, AUDIENCE)
        except ModuleTokenError as exc:
            if exc.error_class == ErrorClass.FORBIDDEN_OR_NOT_FOUND:
                code = load_catalog().class_codes[ErrorClass.FORBIDDEN_OR_NOT_FOUND]
                raise RegistryNotReleased(build_envelope(code, correlation_id=cid)) from None
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, cid) from None
        except OIDCError:
            # No token for now, for example because the provider does not answer: not a refusal.
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, cid) from None

    async def _read(self, session: Session, path: str) -> object:
        base, cid = self._base(), new_correlation_id()
        token = await self._token(session, cid)
        return await self._get(session, base, path, token, cid)

    async def _get(self, session: Session, base: str, path: str, token: str, cid: str) -> object:
        status, ctype, body = await self._call(session, "GET", base, path, token=token, cid=cid)
        if status != HTTP_OK:
            raise self._refused(status, body, cid)
        if ctype.split(";", 1)[0].strip().lower() != "application/json":
            raise _error(ErrorClass.CONTRACT_MISMATCH, cid)
        try:
            return json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            raise _error(ErrorClass.CONTRACT_MISMATCH, cid) from None

    async def _call(
        self, session: Session, method: str, base: str, path: str, *, token: str, cid: str
    ) -> tuple[int, str, bytes]:
        context = connect_tls(self.s)
        if context is None:
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, cid)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: cid,
        }
        status = 0
        try:
            async with (
                httpx.AsyncClient(
                    transport=self.transport,
                    verify=context,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=self.s.module_timeout,
                ) as http,
                http.stream(method, base + path, headers=headers) as response,
            ):
                status = response.status_code
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self.s.max_response_bytes:
                        raise _error(ErrorClass.CONTRACT_MISMATCH, cid)
                    chunks.append(chunk)
                return status, response.headers.get("content-type", ""), b"".join(chunks)
        except (httpx.HTTPError, TimeoutError, OSError):
            raise _error(ErrorClass.UPSTREAM_UNAVAILABLE, cid) from None
        finally:
            # Who, which operation, which status; never a token, label or id.
            access_log.info(
                "sub=%s registry=%s %s status=%s correlation_id=%s",
                session.sub,
                method,
                path.split("/")[4],
                status,
                cid,
            )

    def _refused(self, status: int, body: bytes, cid: str) -> RegistryError:
        """The registry's own envelope when it is valid, else the class of the status."""
        try:
            return RegistryError(parse_envelope(json.loads(body)))
        except (ValueError, UnicodeDecodeError, RecursionError):
            pass
        cls = STATUS_CLASS.get(status, ErrorClass.INTERNAL_ERROR)
        return _error(cls, cid)
