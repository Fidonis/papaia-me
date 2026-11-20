"""Server-side sessions: the browser holds an opaque id, never a token.

The concept (3.3) asks that no token reaches the browser. The cookie therefore
carries 32 random bytes and nothing else; refresh token, access token and the
exchanged module tokens stay in this process. The store is in memory: the
image runs one worker, and a restart only means signing in again. Sessions
end after an idle time and after a hard maximum.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

COOKIE = "papaia_me_session"
LOGIN_COOKIE = "papaia_me_login"
LOGIN_TTL = 600
MAX_SESSIONS = 10_000
MAX_PENDING = 10_000


@dataclass
class ModuleToken:
    audience: str
    expires_at: float
    raw: str = field(repr=False)


@dataclass
class Session:
    id: str = field(repr=False)
    sub: str
    name: str
    created: float
    seen: float
    auth_time: int
    refresh_token: str = field(repr=False)
    access_token: str = field(repr=False)
    access_expires_at: float
    token_locale: str | None = None
    lang: str | None = None
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    module_tokens: dict[str, ModuleToken] = field(default_factory=dict, repr=False)
    # Short-lived page state; values only, never written anywhere else.
    flash: dict[str, Any] = field(default_factory=dict, repr=False)
    undo: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    # Modules that answered 403 to this person: not shown anywhere (concept 3.3).
    hidden_modules: set[str] = field(default_factory=set)


@dataclass
class PendingLogin:
    browser: str = field(repr=False)
    verifier: str = field(repr=False)
    nonce: str = field(repr=False)
    next: str
    created: float
    # Set for a step-up: whose session asked, and its previous sign-in time.
    step_up_session: str | None = field(default=None, repr=False)
    previous_auth_time: int = 0


class SessionStore:
    def __init__(self, idle: int, maximum: int) -> None:
        self.idle = idle
        self.maximum = maximum
        self._sessions: dict[str, Session] = {}
        self._pending: dict[str, PendingLogin] = {}

    # -- sessions --------------------------------------------------------------------
    def create(self, **values: Any) -> Session:
        self._prune()
        now = time.time()
        session = Session(id=secrets.token_urlsafe(32), created=now, seen=now, **values)
        self._sessions[session.id] = session
        return session

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        session = self._sessions.get(sid)
        if session is None:
            return None
        now = time.time()
        if now - session.seen > self.idle or now - session.created > self.maximum:
            self._sessions.pop(sid, None)
            return None
        session.seen = now
        return session

    def drop(self, sid: str) -> Session | None:
        return self._sessions.pop(sid, None)

    def all(self) -> Iterator[Session]:
        return iter(list(self._sessions.values()))

    # -- sign-in in progress -------------------------------------------------------
    def add_pending(self, state: str, pending: PendingLogin) -> None:
        self._prune()
        self._pending[state] = pending

    def take_pending(self, state: str) -> PendingLogin | None:
        pending = self._pending.pop(state, None)
        if pending is None or time.time() - pending.created > LOGIN_TTL:
            return None
        return pending

    def _prune(self) -> None:
        now = time.time()
        for sid, s in list(self._sessions.items()):
            if now - s.seen > self.idle or now - s.created > self.maximum:
                self._sessions.pop(sid, None)
        for state, p in list(self._pending.items()):
            if now - p.created > LOGIN_TTL:
                self._pending.pop(state, None)
        # Bounded memory: the oldest go first.
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda s: s.seen)
            self._sessions.pop(oldest.id, None)
        while len(self._pending) >= MAX_PENDING:
            self._pending.pop(next(iter(self._pending)))
