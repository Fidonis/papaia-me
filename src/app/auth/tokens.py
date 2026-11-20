"""Token custody per session: the area's own token and one token per module.

The area's access token is renewed from the refresh token when it runs out,
like the manager's `user_token.py`, but kept in the server-side session
instead of a process cache keyed by a cookie value. Module tokens are
exchanged on demand, checked, and cached per session and audience until
shortly before they expire; a token of one session is never used for another.
"""

from __future__ import annotations

import asyncio
import time

from app.auth.oidc import OIDCClient, OIDCError
from app.auth.session import ModuleToken, Session

SKEW = 30.0
MAX_LOCKS = 4096


class SessionEnded(Exception):  # noqa: N818 - a state of the session, not a failure
    """The provider no longer accepts the session; the person signs in again."""


class TokenKeeper:
    def __init__(self, oidc: OIDCClient) -> None:
        self.oidc = oidc
        self._locks: dict[str, asyncio.Lock] = {}

    def _lock(self, session: Session) -> asyncio.Lock:
        if len(self._locks) > MAX_LOCKS:
            self._locks.clear()
        return self._locks.setdefault(session.id, asyncio.Lock())

    async def area_token(self, session: Session) -> str:
        if session.access_expires_at - time.time() > SKEW:
            return session.access_token
        async with self._lock(session):
            if session.access_expires_at - time.time() > SKEW:
                return session.access_token
            try:
                tokens = await self.oidc.refresh(session.refresh_token)
            except OIDCError as exc:
                raise SessionEnded(str(exc)) from exc
            if tokens.claims.get("sub") != session.sub:
                raise SessionEnded("the provider answered for another person")
            session.access_token = tokens.access_token
            session.refresh_token = tokens.refresh_token
            session.access_expires_at = tokens.access_expires_at
            session.module_tokens.clear()
            return session.access_token

    async def module_token(self, session: Session, audience: str) -> str:
        cached = session.module_tokens.get(audience)
        if cached is not None and cached.expires_at - time.time() > SKEW:
            return cached.raw
        subject = await self.area_token(session)
        raw, expires_at = await self.oidc.exchange(subject, audience, session.sub)
        session.module_tokens[audience] = ModuleToken(audience, expires_at, raw)
        return raw
