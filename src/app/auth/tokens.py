"""Token custody per session: the area's own token and one token per module.

The area's access token is renewed from the refresh token when it runs out,
like the manager's `user_token.py`, but kept in the server-side session
instead of a process cache keyed by a cookie value. Module tokens are
exchanged on demand through the platform's exchange client (`papaia_kit.exchange`,
V-13, MF-42): one request per module with exactly one audience. The kit checks
the answer against the exchange contract (one audience, `azp`, `sub`, `sid`,
`auth_time`, no refresh token); the area then checks the signature and its own
rules (`check_module_token`) before the token is used. Tokens are cached per
session and audience until shortly before they expire; a token of one session
is never used for another.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping

import httpx
from papaia_kit.errors import ErrorClass, normalize_correlation_id
from papaia_kit.exchange import ClientSecret, ExchangeClient, ExchangedToken, ExchangeError

from app.audit import AuditLog
from app.auth.oidc import (
    ModuleTokenError,
    OIDCClient,
    OIDCError,
    ProviderUnavailableError,
    check_module_token,
)
from app.auth.separation import taken_over
from app.auth.session import ModuleToken, Session
from app.shell import roles_of

SKEW = 30.0
MAX_LOCKS = 4096
# Seconds after which a renewal without an answer counts as waited for in vain.
HANGS = 1.0
# What the exchange client reads of a token response at most (as its own transport).
MAX_TOKEN_RESPONSE = 64 * 1024
# The kit's word for an exchanged token with another sign-in time than the area's own.
SIGNED_IN_SINCE = "auth_time_not_preserved"


class SessionEnded(Exception):  # noqa: N818 - a state of the session, not a failure
    """The provider no longer accepts the session; the person signs in again."""


class LoopTransport:
    """The exchange client's transport over the area's own HTTP client.

    The kit's client is synchronous and runs in a worker thread; each request is
    handed back to the event loop that owns the area's HTTP client, so the
    exchange uses the same connection settings (no redirects, no proxies from
    the environment) as every other call to the provider.
    """

    def __init__(self, http: httpx.AsyncClient, loop: asyncio.AbstractEventLoop) -> None:
        self.http = http
        self.loop = loop

    async def _post(
        self, url: str, form: Mapping[str, str], headers: Mapping[str, str], seconds: float
    ) -> tuple[int, bytes]:
        try:
            async with self.http.stream(
                "POST", url, data=dict(form), headers=dict(headers), timeout=seconds
            ) as r:
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_TOKEN_RESPONSE:
                        raise OSError("token response too large")
                return r.status_code, body
        except httpx.HTTPError as exc:
            raise OSError(f"token request failed: {exc.__class__.__name__}") from None

    def post_form(
        self, url: str, form: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]:
        future = asyncio.run_coroutine_threadsafe(
            self._post(url, form, headers, timeout), self.loop
        )
        return future.result(timeout + 1)


class TokenKeeper:
    def __init__(
        self,
        oidc: OIDCClient,
        exchange_client: ExchangeClient,
        audit: AuditLog,
    ) -> None:
        self.oidc = oidc
        self.exchange_client = exchange_client
        self.audit = audit
        self._locks: dict[str, asyncio.Lock] = {}
        # Monotonic time until which a provider that kept a renewal waiting is not asked again.
        self._hangs_until = 0.0

    @classmethod
    def create(cls, oidc: OIDCClient, http: httpx.AsyncClient, audit: AuditLog) -> TokenKeeper:
        """The keeper of the running area: the kit's client over the area's HTTP client."""
        s = oidc.s
        client = ExchangeClient(
            token_endpoint=oidc.token_endpoint,
            client_id=s.client_id,
            # The realm declares `papaia-me` as a confidential client with a secret;
            # private_key_jwt follows once the realm offers it for this client.
            auth=ClientSecret(s.client_secret),
            transport=LoopTransport(http, asyncio.get_running_loop()),
            timeout=s.idp_timeout,
        )
        return cls(oidc, client, audit)

    def _lock(self, session: Session) -> asyncio.Lock:
        if len(self._locks) > MAX_LOCKS:
            self._locks.clear()
        return self._locks.setdefault(session.id, asyncio.Lock())

    def forget(self, sub: str) -> None:
        """Drop every exchanged token of a person (sign-out, back-channel sign-out)."""
        self.exchange_client.forget(sub)

    async def area_token(self, session: Session, *, instead_of: str | None = None) -> str:
        """The area's own token, renewed when it runs out. `instead_of` names a token that is
        no longer of use although it has not run out: of several requests that found it so,
        the first renews it and the others take the new one. A provider that cannot be
        reached (`ProviderUnavailableError`) refused nothing, so the session is kept; without a
        token no module answers. A refusal ends it, also one that follows from an answer that
        was lost on the way: a refresh token counts once."""

        def usable() -> bool:
            return (
                session.access_expires_at - time.time() > SKEW
                and session.access_token != instead_of
            )

        if usable():
            return session.access_token
        async with self._lock(session):
            if usable():
                return session.access_token
            started = time.monotonic()
            if started < self._hangs_until:
                raise ProviderUnavailableError("the provider did not answer a moment ago")
            try:
                tokens = await self.oidc.refresh(session.refresh_token)
            except ProviderUnavailableError:
                # A page asks several times. Where the answer was waited for in vain, it waits once:
                # the provider is left alone for as long. After a quick failure it is asked again.
                now = time.monotonic()
                if now - started > HANGS:
                    self._hangs_until = now + (now - started)
                raise
            except OIDCError as exc:
                raise SessionEnded(str(exc)) from exc
            if tokens.claims.get("sub") != session.sub:
                raise SessionEnded("the provider answered for another person")
            sid = session.provider_sid
            if sid is not None and tokens.claims.get("sid", sid) != sid:
                raise SessionEnded("the provider answered for another session")
            if taken_over(tokens.claims) is not None:
                # Another identity acts in this session now (ME-34-A2).
                raise SessionEnded("the session was taken over")
            session.access_token = tokens.access_token
            session.refresh_token = tokens.refresh_token
            session.access_expires_at = tokens.access_expires_at
            # A role given or taken shows from the next refresh on (display only).
            session.roles = roles_of(tokens.claims, tokens.access_claims)
            session.module_tokens.clear()
            return session.access_token

    async def _exchange(self, session: Session, audience: str, cid: str) -> ExchangedToken:
        """Exchange the area's own token.

        The provider keeps the time of the last password entry per browser session. When
        the person confirms herself to another module, an exchanged token carries that new
        time while the area's own token still has the old one, and the exchange client
        refuses it. A renewed token has the new time as well, so this is done once, with
        every check of a renewal: the same person, and nobody who took the session over.
        """
        subject = await self.area_token(session)
        try:
            return await asyncio.to_thread(
                self.exchange_client.exchange, subject, audience, correlation_id=cid
            )
        except ExchangeError as refused:
            if refused.reason != SIGNED_IN_SINCE:
                raise
            try:
                subject = await self.area_token(session, instead_of=subject)
            except ProviderUnavailableError:
                raise refused from None
        return await asyncio.to_thread(
            self.exchange_client.exchange, subject, audience, correlation_id=cid
        )

    async def module_token(self, session: Session, audience: str) -> str:
        # Only a single name can be a cache key; anything else goes to the
        # exchange client, which refuses it before any request.
        raw: object = audience
        cached = session.module_tokens.get(audience) if isinstance(raw, str) else None
        if cached is not None and cached.expires_at - time.time() > SKEW:
            return cached.raw
        cid = normalize_correlation_id(None)
        try:
            issued = await self._exchange(session, audience, cid)
        except ExchangeError as exc:
            self.audit.exchange_rejected(
                sub=session.sub, audience=exc.audience, reason=exc.reason, correlation_id=cid
            )
            if exc.error_class == ErrorClass.IDENTITY_REVOKED:
                raise SessionEnded("the provider no longer accepts the session") from None
            raise ModuleTokenError("exchange refused", exc.reason, exc.error_class) from None
        try:
            claims = await self.oidc.verify(issued.access_token, audience=audience)
            check_module_token(
                claims,
                issuer=self.oidc.s.issuer,
                audience=audience,
                client_id=self.oidc.s.client_id,
                sub=session.sub,
                now=time.time(),
            )
        except OIDCError as exc:
            reason = getattr(exc, "code", "token_invalid")
            self.audit.exchange_rejected(
                sub=session.sub, audience=audience, reason=reason, correlation_id=cid
            )
            self.exchange_client.forget(session.sub)
            raise ModuleTokenError("issued token refused", reason) from None
        expires_at = min(float(claims["exp"]), issued.expires_at)
        session.module_tokens[audience] = ModuleToken(audience, expires_at, issued.access_token)
        return issued.access_token
