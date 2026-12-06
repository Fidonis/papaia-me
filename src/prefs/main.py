"""HTTP interface of `prefs` (architecture D-02, routes for the person).

- `GET /api/v1/preferences/me`: all fields of the caller, with `ETag`.
- `PUT /api/v1/preferences/me`: change some fields of the caller; `If-Match`
  is required, a stale etag gives 412. One `papaia.audit/1` row per write
  attempt names the changed fields, never their values.
- `PUT /api/v1/preferences/{sub}`: there is no way to write for someone else;
  every call is refused (403) and audited (PLT-84-A4).
- `GET /api/v1/preferences/{sub}`: the notification fields and the time zone
  of a person, only for the notify service accounts with the realm role
  `prefs-read` (D-02, RE-09, PLT-84-A3); `locale`, `appearance`,
  `welcome_seen` and any other attribute are refused (403).
- `GET /api/v1/channels`: every channel with its state (`enabled`, or
  `disabled` with the reason `operator` when `PREFS_DISABLED_CHANNELS` names
  it, ME-07-A7, or `no_address` for mail while the relay is set up but
  `PREFS_NOTIFICATIONS_URL` is empty). The person's token also gets the effective channel of their
  own record; the notify service accounts get the states alone. Nobody
  switches a channel through the interface: that is the operator's setting.
- `POST /api/v1/channels/mail/test`: one plain text test mail to the verified
  address of the caller's own token, through the platform's mail relay, at most
  3 per person and channel within 10 minutes (ME-07-A8, MF-12). The body must
  be empty; the address never comes from the request. One `papaia.audit/1` row
  per call names the channel and the outcome, never the address or the text.
- `POST /internal/v1/audit/rows`: me-web hands over its `papaia.audit/1` rows,
  signed with the key of the source certificate `papaia-me`; they join the one
  outbox of the source in the same sequence as prefs' own rows (`prefs.relay`).
- `GET /readyz`: the outbox depth and the age of its oldest row.

Every request passes the check chain of the kit first: signature, issuer,
audience `papaia-prefs` alone, `azp` released in the allow list, the identity
kind of the route (a person on `/me` and on writes, a service account on the
read for others), revocation, module role and effect. The person comes only
from the token's `sub` or, for a service account's read, from the path.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from papaia_kit.audit import AuditEventError, event_names
from papaia_kit.audit.outbox import prepare_row
from papaia_kit.audit.transport import HttpsIngestTransport, IngestTransport
from papaia_kit.audit.writer import AuditWriter
from papaia_kit.authz import (
    AuthzDenied,
    AzpAllowList,
    CheckChain,
    Effect,
    IdentityKind,
    JwksCache,
    Principal,
    ServerConfig,
    Trust,
    bearer_token,
)
from papaia_kit.authz import Request as AuthzRequest
from papaia_kit.correlation import CORRELATION_HEADER
from papaia_kit.errors import ErrorEnvelope, build_envelope, normalize_correlation_id
from starlette.concurrency import run_in_threadpool

from prefs import mail, model
from prefs.config import AUDIENCE, WRITER, PrefsSettings
from prefs.migrations import migrate
from prefs.relay import (
    KEEP_RELAY_IDS,
    MAX_RELAY_BYTES,
    ME_WEB_WRITER,
    RELAY_PATH,
    SIGNATURE_HEADER,
    Relay,
    RelayError,
    Verifier,
    decode,
)
from prefs.store import INITIAL_ETAG, Database, Stored

log = logging.getLogger("prefs")

CATALOG_ID = "prefs"
MAX_BODY_BYTES = 16 * 1024
JWKS_TIMEOUT = 3.0
ME = "/api/v1/preferences/me"
OF_PERSON = "/api/v1/preferences/{sub}"
CHANNELS = "/api/v1/channels"
MAIL_TEST = "/api/v1/channels/mail/test"
# At most this many test messages per person and channel within the window (ME-07-A8).
TEST_LIMIT = 3
TEST_WINDOW = 600
READ_ROLE = "prefs-read"
# The service accounts that read notification preferences (D-02 route table,
# RE-09, RE-74). The realm role alone is not enough: an account outside this
# set is refused even when the realm grants it the role.
NOTIFY_READERS = frozenset({"svc-assist-notify", "svc-flow-notify", "svc-studio-notify"})
# Readers keep the values at most 300 s (D-02).
READER_CACHE = "private, max-age=300"
# The subject character set of papaia.audit/1 (kit check chain).
_SUBJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,254}")

_INPUT = "PK-INPUT-001"
_AUTH = "PK-AUTH-001"
_CONFLICT = "PK-CONFLICT-001"
_ACCESS = "PK-ACCESS-001"
_RATE = "PK-RATE-001"
_UPSTREAM = "PK-UPSTREAM-001"
# Contract code of a test message without a verified address in the token.
EMAIL_NOT_VERIFIED = "email_not_verified"
# Contract code of a write that chooses a channel the operator switched off.
CHANNEL_DISABLED = "channel_disabled"

# A refusal of `store`: kit code, HTTP status and the optional contract code.
Refusal = tuple[str, int, str | None]


def _timestamp(now: float) -> str:
    moment = datetime.fromtimestamp(now, UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_constant(name: str) -> Any:
    raise ValueError("non-standard JSON constant")


class _Allowlist:
    """The mounted `azp-allowlist.json`, re-read when the realm sync replaces it."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._stamp: tuple[int, int] | None = None
        self._current = AzpAllowList.from_dict({"version": 1, "audiences": {}})

    def current(self) -> AzpAllowList:
        with self._lock:
            try:
                stat = self._path.stat()
                stamp = (stat.st_mtime_ns, stat.st_size)
                if stamp != self._stamp:
                    self._current = AzpAllowList.from_file(self._path)
                    self._stamp = stamp
            except (OSError, ValueError) as error:
                # Fail closed: an unreadable list releases nobody.
                log.error("allow list unusable, refusing every token: %s", type(error).__name__)
                self._current = AzpAllowList.from_dict({"version": 1, "audiences": {}})
                self._stamp = None
            return self._current


_IDENTITY = ("sub", "identity_kind", "azp")


def _storable(row: dict[str, Any]) -> bool:
    if row.get("event") not in event_names():
        return False
    return row.get("event") != "operation" or all(row.get(k) is not None for k in _IDENTITY)


def _fetch_jwks(url: str) -> Callable[[], object]:
    def fetch() -> object:
        response = httpx.get(url, timeout=JWKS_TIMEOUT)
        response.raise_for_status()
        return response.json()

    return fetch


class Service:
    def __init__(
        self,
        settings: PrefsSettings,
        database: Database,
        writer: AuditWriter,
        jwks: Callable[[], object],
        clock: Callable[[], float],
    ) -> None:
        self.settings = settings
        self.database = database
        self.writer = writer
        self.clock = clock
        self.keys = JwksCache(jwks)
        self.allowlist = _Allowlist(settings.allowlist_file)
        self._defaults = model.defaults(
            channel=settings.default_channel, time_zone=settings.default_time_zone
        )

    # -- audit -----------------------------------------------------------------
    def _audit_alone(self, row: dict[str, Any]) -> None:
        """Sink of the check chain: a refusal is recorded in a transaction of its own.

        Rows the audit format has no place for yet (a refusal before the token's
        identity is verified, the origin header event; kit contract/authz.md)
        go to the service log instead. They never carry the token.
        """
        if not _storable(row):
            log.warning("audit row kept in the log: %s", json.dumps(row, sort_keys=True))
            return
        with self.database.transaction() as conn:
            self.writer.write(conn, row)

    def _row(
        self,
        principal: Principal,
        *,
        operation: str,
        effect: Effect,
        result: str,
        error_code: str | None = None,
        fields: list[str] | None = None,
        object_ref: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "format": "papaia.audit/1",
            "time": _timestamp(self.clock()),
            "writer": WRITER,
            "result": result,
            "event": "operation",
            **principal.audit_fields(),
            "catalog_id": CATALOG_ID,
            "operation": operation,
            "effect": effect.value,
            "error_code": error_code,
        }
        if fields is not None:
            row["detail"] = {
                "objects": [f"preferences.{name}" for name in fields],
                "count": len(fields),
            }
        if object_ref is not None:
            row["object_ref"] = object_ref
        return row

    # -- check chain -------------------------------------------------------------
    def check(
        self,
        request: Request,
        operation: str,
        effect: Effect,
        *,
        kind: IdentityKind = IdentityKind.PERSON,
        also: IdentityKind | None = None,
        role: str | None = None,
    ) -> Principal:
        config = ServerConfig(
            audience=AUDIENCE,
            issuer=self.settings.issuer,
            trust=Trust.PLATFORM,
            writer=WRITER,
            allowlist=self.allowlist.current(),
        )
        chain = CheckChain(
            config,
            self.keys,
            audit=self._audit_alone,
            # The signed revocation list has no loader in the kit yet; step 5 is
            # off until it has one.
            revocations=None,
            clock=self.clock,
            lang=self.settings.lang,
        )
        token = bearer_token(request.headers.get("authorization")) or ""
        return chain.check(
            token,
            AuthzRequest(
                catalog_id=CATALOG_ID,
                operation=operation,
                effect=effect,
                correlation_id=request.headers.get(CORRELATION_HEADER),
                origin_header=request.headers.get("x-papaia-origin-azp"),
                identity_kinds=frozenset({kind} if also is None else {kind, also}),
                no_role_required=role is None,
                roles=frozenset() if role is None else frozenset({role}),
            ),
        )

    def record_alone(
        self,
        principal: Principal,
        *,
        operation: str,
        error_code: str,
        effect: Effect = Effect.WRITE,
    ) -> None:
        """A refusal after the chain, recorded in a transaction of its own."""
        self._audit_alone(
            self._row(
                principal,
                operation=operation,
                effect=effect,
                result="denied",
                error_code=error_code,
            )
        )

    def take_relay(self, relay: Relay) -> int | None:
        """Queue me-web's rows in the outbox, in order; None when the relay id was taken.

        Every row is checked before anything is written: the writer must be
        me-web's, and the kit refuses a row its schema has no place for or that
        brings its own `source_seq`. Relay id and rows share one transaction.
        """
        for row in relay.rows:
            if row.get("writer") != ME_WEB_WRITER:
                raise RelayError("relay.writer")
            try:
                prepare_row(row, 1)
            except AuditEventError:
                raise RelayError("relay.schema") from None
        with self.database.transaction() as conn:
            now = int(self.clock())
            if not self.database.claim_relay(conn, relay.relay_id, now=now, keep=KEEP_RELAY_IDS):
                return None
            for row in relay.rows:
                self.writer.write(conn, row)
        return len(relay.rows)

    def read(self, sub: str) -> dict[str, Any]:
        with self.database.transaction() as conn:
            stored = self.database.get(conn, sub)
        return self.view(stored)

    def read_notifications(self, sub: str, fields: tuple[str, ...]) -> dict[str, Any]:
        """The named notification fields of `sub`; defaults for a person who never saved."""
        current = self.read(sub)
        return {name: current[name] for name in fields}

    # -- records -------------------------------------------------------------------
    def channels(self, principal: Principal) -> dict[str, Any]:
        """Channel states; for a person also the effective channel of their record."""
        disabled = self.settings.off_channels
        no_address = frozenset({"mail"}) if self.settings.mail_without_link else frozenset()
        body: dict[str, Any] = {
            "channels": model.channel_states(self.settings.disabled_channels, no_address)
        }
        if principal.identity_kind is IdentityKind.PERSON:
            body["effective_channel"] = model.effective_channel(self.read(principal.sub), disabled)
        return body

    def count_test(self, principal: Principal, channel: str) -> int | None:
        """Count a test message before anything else; seconds to wait when over the limit."""
        with self.database.transaction() as conn:
            return self.database.count_test(
                conn,
                principal.sub,
                channel,
                now=int(self.clock()),
                window=TEST_WINDOW,
                limit=TEST_LIMIT,
            )

    def record_test(self, principal: Principal, channel: str, outcome: str) -> None:
        """One row per test message: channel and outcome, never address, subject or text."""
        result = {"sent": "allowed", "refused": "denied", "rate_limited": "denied"}
        self._audit_alone(
            self._row(
                principal,
                operation="channel.test",
                effect=Effect.SEND,
                result=result.get(outcome, "error"),
                error_code=None if outcome == "sent" else outcome,
                object_ref={"type": "channel", "id": channel},
            )
        )

    def mail_language(self, sub: str) -> str:
        """The person's language for the mail; the installation's for `browser`."""
        locale = self.read(sub).get("locale")
        return locale if locale in ("de", "en") else self.settings.lang

    def store(
        self, principal: Principal, change: dict[str, Any], expected: str
    ) -> dict[str, Any] | Refusal:
        """Apply `change` if the record is still at `expected`; else a refusal.

        A change that newly chooses a channel the operator switched off is
        refused (ME-07-A7); a stored choice of such a channel is kept.

        The record and its audit row are written in one transaction; a refusal
        writes nothing here and is recorded by the caller.
        """
        with self.database.transaction() as conn:
            stored = self.database.get(conn, principal.sub)
            current = self.view(stored)
            if current["etag"] != expected:
                return _CONFLICT, 412, None
            before = model.load(current, current)
            try:
                after = model.merge(before, change)
            except model.InvalidPreferencesError:
                return _INPUT, 400, None
            if model.newly_disabled(before, after, self.settings.off_channels):
                return _INPUT, 422, CHANNEL_DISABLED
            fields = model.changed_fields(before, after)
            etag, updated = current["etag"], current["updated_at"]
            if fields or stored is None:
                etag, updated = secrets.token_urlsafe(16), _timestamp(self.clock())
                written = self.database.put(
                    conn,
                    principal.sub,
                    after,
                    expected_etag=expected,
                    etag=etag,
                    updated_at=updated,
                )
                if not written:
                    return _CONFLICT, 412, None
            self.writer.write(
                conn,
                self._row(
                    principal,
                    operation="write_own",
                    effect=Effect.WRITE,
                    result="allowed",
                    fields=fields,
                ),
            )
        return {**after, "etag": etag, "updated_at": updated}

    def view(self, stored: Stored | None) -> dict[str, Any]:
        if stored is None:
            values = model.load({}, self._defaults)
            return {**values, "etag": INITIAL_ETAG, "updated_at": None}
        values = model.load(stored.document, self._defaults)
        return {**values, "etag": stored.etag, "updated_at": stored.updated_at}


def _if_match(value: str | None) -> str | None:
    """The one strong etag of `If-Match`; lists, `*` and weak etags are not accepted."""
    if value is None:
        return None
    value = value.strip()
    if len(value) > 2 and value.startswith('"') and value.endswith('"'):  # noqa: PLR2004
        inner = value[1:-1]
        if inner and '"' not in inner and "," not in inner:
            return inner
    return ""


async def _bounded_body(request: Request, limit: int = MAX_BODY_BYTES) -> bytes | None:
    """The request body, or None when it is larger than `limit`."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _answer(body: dict[str, Any], correlation_id: str) -> JSONResponse:
    return JSONResponse(
        body,
        headers={
            "ETag": f'"{body["etag"]}"',
            "Cache-Control": "no-store",
            CORRELATION_HEADER: correlation_id,
        },
    )


def _problem(envelope: ErrorEnvelope) -> JSONResponse:
    return JSONResponse(
        envelope.to_dict(),
        status_code=envelope.status,
        headers={
            **envelope.http_headers(),
            "Cache-Control": "no-store",
            CORRELATION_HEADER: envelope.correlation_id,
        },
    )


def _refuse(
    code: str,
    status: int,
    correlation_id: object,
    lang: str,
    contract_code: str | None = None,
) -> JSONResponse:
    return _problem(
        build_envelope(
            code,
            correlation_id=correlation_id,
            lang=lang,
            status=status,
            contract_code=contract_code,
        )
    )


def _parse_body(raw: bytes) -> object:
    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=_reject_duplicates, parse_constant=_reject_constant
    )


def _routes(app: FastAPI, service: Service) -> None:
    lang = service.settings.lang

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get(ME)
    def read_own(request: Request) -> Response:
        try:
            principal = service.check(request, "read_own", Effect.READ)
        except AuthzDenied as error:
            return _problem(error.envelope)
        return _answer(service.read(principal.sub), principal.correlation_id)

    @app.put(ME)
    async def write_own(request: Request) -> Response:
        raw = await _bounded_body(request)
        return await run_in_threadpool(_write_own, request, raw)

    def _write_own(request: Request, raw: bytes | None) -> Response:
        try:
            principal = service.check(request, "write_own", Effect.WRITE)
        except AuthzDenied as error:
            return _problem(error.envelope)

        def refused(code: str, status: int, contract_code: str | None = None) -> JSONResponse:
            service.record_alone(principal, operation="write_own", error_code=code)
            return _refuse(code, status, principal.correlation_id, lang, contract_code)

        expected = _if_match(request.headers.get("if-match"))
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if not expected or raw is None or content_type != "application/json":
            return refused(_INPUT, 400)
        try:
            change = model.parse_change(_parse_body(raw), azp=principal.azp)
        except model.ForeignWelcomeKeyError:
            return refused(_ACCESS, 403)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return refused(_INPUT, 400)
        outcome = service.store(principal, change, expected)
        if isinstance(outcome, tuple):
            return refused(*outcome)
        return _answer(outcome, principal.correlation_id)

    @app.put(OF_PERSON)
    def write_other(request: Request, sub: str) -> Response:
        # The path names someone; nobody writes for someone else, the person
        # writes only through /me. The path value is neither used nor recorded.
        try:
            principal = service.check(request, "write_other", Effect.WRITE)
        except AuthzDenied as error:
            return _problem(error.envelope)
        service.record_alone(principal, operation="write_other", error_code=_ACCESS)
        return _refuse(_ACCESS, 403, principal.correlation_id, lang)

    @app.get(OF_PERSON)
    def read_notifications(request: Request, sub: str) -> Response:
        # Declared after /me, so a service account never reaches the full record.
        try:
            principal = service.check(
                request,
                "read_notifications",
                Effect.READ,
                kind=IdentityKind.SERVICE,
                role=READ_ROLE,
            )
        except AuthzDenied as error:
            return _problem(error.envelope)

        def refused(code: str, status: int) -> JSONResponse:
            # The path value is neither recorded nor echoed.
            service.record_alone(
                principal, operation="read_notifications", error_code=code, effect=Effect.READ
            )
            return _refuse(code, status, principal.correlation_id, lang)

        if principal.azp not in NOTIFY_READERS:
            return refused(_ACCESS, 403)
        query = request.query_params
        only_fields = set(query) <= {"fields"} and len(query.getlist("fields")) <= 1
        if not (_SUBJECT.fullmatch(sub) and only_fields):
            return refused(_INPUT, 400)
        try:
            fields = model.notification_selection(query.get("fields"))
        except model.FieldNotReadableError:
            return refused(_ACCESS, 403)
        except model.InvalidPreferencesError:
            return refused(_INPUT, 400)
        return JSONResponse(
            service.read_notifications(sub, fields),
            headers={"Cache-Control": READER_CACHE, CORRELATION_HEADER: principal.correlation_id},
        )

    @app.exception_handler(Exception)
    async def on_error(request: Request, error: Exception) -> JSONResponse:
        log.error("unexpected error: %s", type(error).__name__)
        cid = normalize_correlation_id(request.headers.get(CORRELATION_HEADER))
        return _refuse("PK-INTERNAL-001", 500, cid, lang)


def _channel_routes(app: FastAPI, service: Service) -> None:
    lang = service.settings.lang

    @app.get(CHANNELS)
    def read_channels(request: Request) -> Response:
        # A person reads the states and their effective channel; of the service
        # accounts only the notify readers with `prefs-read` (D-02 route table).
        try:
            principal = service.check(
                request,
                "read_channels",
                Effect.READ,
                kind=IdentityKind.PERSON,
                also=IdentityKind.SERVICE,
            )
        except AuthzDenied as error:
            return _problem(error.envelope)

        def refused(code: str, status: int) -> JSONResponse:
            service.record_alone(
                principal, operation="read_channels", error_code=code, effect=Effect.READ
            )
            return _refuse(code, status, principal.correlation_id, lang)

        is_service = principal.identity_kind is IdentityKind.SERVICE
        if is_service and (principal.azp not in NOTIFY_READERS or READ_ROLE not in principal.roles):
            return refused(_ACCESS, 403)
        if request.query_params:
            return refused(_INPUT, 400)
        return JSONResponse(
            service.channels(principal),
            headers={
                "Cache-Control": READER_CACHE if is_service else "no-store",
                CORRELATION_HEADER: principal.correlation_id,
            },
        )


def _claims(request: Request) -> dict[str, Any]:
    """The claims of the token the check chain has just verified, for its address.

    The chain checked signature, issuer, audience and lifetime of exactly this
    string; the claims are read from it again only because the kit's principal
    carries no address.
    """
    token = bearer_token(request.headers.get("authorization")) or ""
    return jwt.decode(token, options={"verify_signature": False})


def _empty_body(raw: bytes | None) -> bool:
    """No body, or an empty JSON object: the route takes no field at all."""
    if raw is None:
        return False
    if not raw.strip():
        return True
    try:
        return _parse_body(raw) == {}
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False


def _test_routes(app: FastAPI, service: Service) -> None:
    lang = service.settings.lang
    settings = service.settings

    @app.post(MAIL_TEST)
    async def mail_test(request: Request) -> Response:
        raw = await _bounded_body(request)
        return await run_in_threadpool(_mail_test, request, raw)

    def _mail_test(request: Request, raw: bytes | None) -> Response:  # noqa: PLR0911
        # A person only: a service account, also one with `prefs-read`, is refused.
        try:
            principal = service.check(request, "channel_test", Effect.WRITE)
        except AuthzDenied as error:
            return _problem(error.envelope)
        cid = principal.correlation_id

        def refused(
            outcome: str, code: str, status: int, contract_code: str | None = None
        ) -> JSONResponse:
            service.record_test(principal, "mail", outcome)
            return _refuse(code, status, cid, lang, contract_code)

        # Counted before anything is checked or sent: a refused or failed call counts too.
        wait = service.count_test(principal, "mail")
        if wait is not None:
            service.record_test(principal, "mail", "rate_limited")
            return _problem(build_envelope(_RATE, correlation_id=cid, lang=lang, retry_after=wait))
        if not _empty_body(raw):
            return refused("refused", _INPUT, 422)
        if not settings.smtp_host:
            return refused("unavailable", _UPSTREAM, 503)
        if "mail" in settings.off_channels:
            return refused("refused", _CONFLICT, 409, CHANNEL_DISABLED)
        recipient = mail.verified_address(_claims(request))
        if recipient is None:
            return refused("refused", _CONFLICT, 409, EMAIL_NOT_VERIFIED)
        message = mail.compose(settings, recipient, service.mail_language(principal.sub))
        try:
            mail.send(settings, recipient, message)
        except mail.MailError as error:
            log.warning("test mail not taken by the relay: %s", error)
            return refused("failed", _UPSTREAM, 502)
        service.record_test(principal, "mail", "sent")
        return JSONResponse(
            {"channel": "mail", "status": "sent"},
            status_code=202,
            headers={"Cache-Control": "no-store", CORRELATION_HEADER: cid},
        )


def _relay_routes(app: FastAPI, service: Service, verifier: Verifier | None) -> None:
    lang = service.settings.lang

    @app.post(RELAY_PATH, include_in_schema=False)
    async def take_rows(request: Request) -> Response:
        raw = await _bounded_body(request, MAX_RELAY_BYTES)
        return await run_in_threadpool(_take_rows, request, raw)

    def _take_rows(request: Request, raw: bytes | None) -> Response:
        cid = normalize_correlation_id(request.headers.get(CORRELATION_HEADER))

        def refused(reason: str, code: str, status: int) -> JSONResponse:
            # The reason code only: never a row, a signature or a header value.
            log.warning("audit rows of me-web refused: %s", reason)
            return _refuse(code, status, cid, lang)

        if verifier is None:
            return refused("relay.off", _ACCESS, 403)
        if raw is None:
            return refused("relay.too_large", _INPUT, 413)
        # The signature first: an unauthenticated caller learns nothing of the checks.
        try:
            signed = verifier.verify(raw, request.headers.get(SIGNATURE_HEADER))
        except RelayError as error:
            return refused(error.reason, _AUTH, 401)
        if not signed:
            return refused("relay.signature", _AUTH, 401)
        content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return refused("relay.content_type", _INPUT, 400)
        try:
            relay = decode(raw, now=service.clock())
            accepted = service.take_relay(relay)
        except RelayError as error:
            if error.reason == "relay.stale":
                return refused(error.reason, _AUTH, 401)
            status = 422 if error.reason in ("relay.writer", "relay.schema") else 400
            return refused(error.reason, _INPUT, status)
        body = {"accepted": accepted or 0, "repeat": accepted is None}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> Response:
        # The outbox of the source papaia-me: rows waiting for papaia-audit.
        try:
            status = service.writer.status()
        except Exception as error:  # noqa: BLE001 - any database failure means not ready
            log.warning("outbox not readable: %s", type(error).__name__)
            return JSONResponse({"status": "degraded", "audit_outbox": "unavailable"}, 503)
        age: int | None = None
        if status.oldest_time is not None:
            try:
                oldest = datetime.fromisoformat(status.oldest_time.replace("Z", "+00:00"))
                age = max(0, int(service.clock() - oldest.timestamp()))
            except ValueError:
                age = None
        outbox = {"depth": status.depth, "oldest_age_seconds": age}
        return JSONResponse({"status": "ok", "audit_outbox": outbox})


def create_app(
    settings: PrefsSettings | None = None,
    *,
    jwks: Callable[[], object] | None = None,
    transport: IngestTransport | None = None,
    database: Database | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """The `prefs` service; arguments left out are built from the settings."""
    settings = settings or PrefsSettings.from_env()
    database = database or Database(settings.database)
    # Before anything answers: a database this release cannot use stops the start.
    migrate(database)
    if transport is None:
        if settings.audit is None:
            raise ValueError("prefs needs the audit client certificate (PREFS_AUDIT_*)")
        transport = HttpsIngestTransport(
            cert_file=settings.audit.cert_file,
            key_file=settings.audit.key_file,
            ca_file=settings.audit.ca_file,
            url=settings.audit.url,
        )
    writer = AuditWriter(database.connector(), transport, dialect=database.dialect)
    service = Service(settings, database, writer, jwks or _fetch_jwks(settings.jwks), clock)
    # me-web's rows are taken only with a signature of the source certificate's key.
    verifier = Verifier(settings.audit.cert_file) if settings.audit is not None else None

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # One delivery loop per source (kit audit writer).
        stop = threading.Event()
        delivery = threading.Thread(target=writer.run, args=(stop,), daemon=True)
        delivery.start()
        try:
            yield
        finally:
            stop.set()
            delivery.join(timeout=5)

    app = FastAPI(
        title="papaia prefs", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    _routes(app, service)
    _channel_routes(app, service)
    _test_routes(app, service)
    _relay_routes(app, service, verifier)
    return app
