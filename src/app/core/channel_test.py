""" "Testnachricht senden" per channel on the page "Benachrichtigungen" (ME-07-A8, MF-12).

The area sends nothing itself (D-02, E-ME-08). It asks the service that owns
the channel, with the signed-in person's token and never a service identity:

- mail: `POST /api/v1/channels/mail/test` of the core service `prefs`, with the
  person's token of the audience `papaia-prefs` (the existing `prefs` client);
  A refused exchange for `papaia-prefs` is `no_access` (the contact point
  can set the access up), not a mail exit that does not answer;
- chat window: `POST /api/v1/channels/chat_window/test` of the assistant, at
  the service and port of the catalog entry `assist.me`, with a module token of
  that entry's audience from the token keeper.

A channel is offered when `prefs` reports it enabled; the chat window also
needs a usable, running catalog entry `assist.me`. Each use leaves one
`papaia.audit/1` row of the caller with channel and outcome, never content.
Answers are mapped to the outcome only; nothing of an answer's text is shown.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from papaia_kit.catalog import Catalog, State
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id

from app.audit import AuditLog, Result
from app.auth.oidc import OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings
from app.core.notifications import NoAccessError, PrefsClient
from app.core.prefs import NO_ACCESS_CODE
from app.core.registry import AUDIENCE as AUDIENCE_NAME
from app.core.registry import HOST

log = logging.getLogger(__name__)

MAIL = "mail"
CHAT = "chat_window"
CHANNELS = (MAIL, CHAT)
ASSIST_ENTRY = "assist.me"
# The assistant's module name: the file name of its CA in the module CA folder.
ASSIST_MODULE = "papaia-assist"
CHAT_PATH = "/api/v1/channels/chat_window/test"
PREFS_CATALOG = "prefs"
# Contract code of `prefs` for a token without a verified address.
EMAIL_NOT_VERIFIED = "email_not_verified"
RETRY_MAX = 24 * 60 * 60


@dataclass(frozen=True)
class Outcome:
    # sent | rate_limited | no_address | refused | no_access | down
    status: str
    correlation_id: str
    retry_after: int | None = None


@dataclass(frozen=True)
class ChatEndpoint:
    base: str
    audience: str


def chat_endpoint(catalog: Catalog | None) -> ChatEndpoint | None:
    """Scheme, service and port of the running catalog entry `assist.me`, or None.

    Only the address's origin is taken; the path is the chat test route of the
    assistant (route F-ASS-15 of its specification). An entry without an internal host,
    without a valid port or audience, or with credentials in it is not used.
    """
    entry = catalog.entry(ASSIST_ENTRY) if catalog is not None else None
    if entry is None or entry.kind != "me" or entry.state is State.STOPPED:
        return None
    address, audience = entry.data.get("address"), entry.data.get("audience")
    if not isinstance(address, str) or not isinstance(audience, str):
        return None
    if not AUDIENCE_NAME.match(audience):
        return None
    parts = urlsplit(address)
    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not HOST.match(host):
        return None
    if parts.username is not None or parts.password is not None:
        return None
    origin = f"{parts.scheme}://{host}" + (f":{port}" if port is not None else "")
    return ChatEndpoint(base=origin, audience=audience)


def _retry_after(raw: bytes, header: str | None) -> int | None:
    """`retry_after` of an error envelope, else the `Retry-After` header, in seconds."""
    value: object = None
    try:
        body = json.loads(raw)
        value = body.get("retry_after") if isinstance(body, dict) else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        value = None
    if not isinstance(value, int) or isinstance(value, bool):
        value = int(header) if header and header.isdigit() else None
    if value is None or value < 0:
        return None
    return min(value, RETRY_MAX)


def _contract_code(raw: bytes) -> str | None:
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    code = body.get("contract_code") if isinstance(body, dict) else None
    return code if isinstance(code, str) else None


def outcome_of(status: int, raw: bytes, header: str | None, cid: str) -> Outcome:
    """The outcome of a test call by its status; the answer's text is never shown."""
    if 200 <= status < 300:  # noqa: PLR2004
        return Outcome("sent", cid)
    if status == 429:  # noqa: PLR2004
        return Outcome("rate_limited", cid, _retry_after(raw, header))
    if status == 409 and _contract_code(raw) == EMAIL_NOT_VERIFIED:  # noqa: PLR2004
        return Outcome("no_address", cid)
    if status in (400, 401, 403, 404, 409, 422):
        return Outcome("refused", cid)
    return Outcome("down", cid)


_RESULT: dict[str, Result] = {
    "sent": "allowed",
    "rate_limited": "denied",
    "no_address": "denied",
    "refused": "denied",
    "no_access": "denied",
    "down": "error",
}


class ChannelTester:
    """Asks `prefs` or the assistant for a test message; one instance per running area."""

    def __init__(
        self,
        settings: Settings,
        keeper: TokenKeeper,
        audit: AuditLog,
        *,
        catalog: Callable[[], Catalog | None],
        prefs: PrefsClient,
        chat_http: httpx.AsyncClient,
    ) -> None:
        self.s = settings
        self.keeper = keeper
        self.audit = audit
        self.catalog = catalog
        self.prefs = prefs
        self.chat_http = chat_http

    def chat(self) -> ChatEndpoint | None:
        return chat_endpoint(self.catalog())

    def offered(self, disabled: frozenset[str] | None) -> tuple[str, ...]:
        """The channels with a button: enabled in `prefs`, the chat with its entry."""
        if disabled is None:
            return ()
        out = [MAIL] if MAIL not in disabled else []
        if CHAT not in disabled and self.chat() is not None:
            out.append(CHAT)
        return tuple(out)

    def refuse(
        self, session: Session, channel: str, *, down: bool = False, no_access: bool = False
    ) -> Outcome:
        """A button use for a channel that is not offered: nothing is called, one row.

        `down`: `prefs` could not say which channels are on; `no_access`: the area
        gets no token for `prefs`."""
        status = "no_access" if no_access else "down" if down else "refused"
        outcome = Outcome(status, new_correlation_id())
        self._record(session, channel, outcome)
        return outcome

    async def send(self, session: Session, channel: str) -> Outcome:
        cid = new_correlation_id()
        if channel == MAIL:
            outcome = await self._mail(session, cid)
        else:
            outcome = await self._chat(session, cid)
        self._record(session, channel, outcome)
        return outcome

    def _record(self, session: Session, channel: str, outcome: Outcome) -> None:
        """One row per button use: channel and outcome, never an address or a text."""
        catalog_id = PREFS_CATALOG if channel == MAIL else ASSIST_ENTRY
        cid = outcome.correlation_id
        result = _RESULT[outcome.status]
        code: str | None = NO_ACCESS_CODE if outcome.status == "no_access" else outcome.status
        if outcome.status == "sent":
            code = None
        self.audit.operation(
            operation="channel.test",
            effect="send",
            result=result,
            sub=session.sub,
            role="caller",
            correlation_id=cid,
            error_code=code,
            catalog_id=catalog_id,
            object_ref={"type": "channel", "id": channel},
        )

    async def _mail(self, session: Session, cid: str) -> Outcome:
        try:
            status, raw = await self.prefs.mail_test(session, cid)
        except NoAccessError:
            return Outcome("no_access", cid)
        except ConnectionError:
            return Outcome("down", cid)
        return outcome_of(status, raw, None, cid)

    async def _chat(self, session: Session, cid: str) -> Outcome:
        endpoint = self.chat()
        if endpoint is None:
            return Outcome("down", cid)
        if not endpoint.base.startswith("https://") and self.s.security_profile == "kritis":
            log.warning("assistant: plain http refused under kritis")
            return Outcome("down", cid)
        try:
            token = await self.keeper.module_token(session, endpoint.audience)
        except SessionEnded:
            raise
        except OIDCError as exc:
            log.warning("no token for the assistant: %s", type(exc).__name__)
            return Outcome("refused", cid)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: cid,
        }
        limit = self.s.max_response_bytes

        async def call() -> tuple[int, bytes, str | None]:
            request = self.chat_http.build_request(
                "POST", endpoint.base + CHAT_PATH, headers=headers
            )
            response = await self.chat_http.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ConnectionError("answer too large")
                    chunks.append(chunk)
                return response.status_code, b"".join(chunks), response.headers.get("retry-after")
            finally:
                await response.aclose()

        try:
            status, raw, header = await asyncio.wait_for(call(), self.s.module_timeout)
        except (TimeoutError, httpx.HTTPError, ConnectionError):
            return Outcome("down", cid)
        return outcome_of(status, raw, header, cid)
