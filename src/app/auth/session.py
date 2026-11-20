"""Server-side sessions: the browser holds an opaque id, never a token.

The concept (3.3) asks that no token reaches the browser. The cookie therefore
carries 32 random bytes and nothing else; refresh token, access token and the
exchanged module tokens stay in this process. The store is in memory: the
image runs one worker, and a restart only means signing in again. Sessions
end after an idle time and after a hard maximum.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

COOKIE = "papaia_me_session"
# One cookie per sign-in in progress: `<LOGIN_COOKIE>_<digest of the state>`.
LOGIN_COOKIE = "papaia_me_login"
LOGIN_TTL = 600
# Sign-ins one browser may have in progress at once; older ones are dropped.
LOGIN_PER_BROWSER = 4
MAX_SESSIONS = 10_000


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
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    nonce: str = field(repr=False)
    next: str
    created: float
    # Set for a step-up: whose session asked, and its previous sign-in time.
    step_up_session: str | None = field(default=None, repr=False)
    previous_auth_time: int = 0


def login_cookie(state: str) -> str:
    """The name of the cookie that carries the sign-in of `state` (not the state)."""
    return f"{LOGIN_COOKIE}_{hashlib.sha256(state.encode()).hexdigest()[:16]}"


class PendingSeal:
    """Sign-ins in progress live in the browser that started them, sealed.

    The area keeps nothing between the start of a sign-in and its callback, so no
    number of started sign-ins can push out the one of another person. The cookie
    is encrypted and authenticated with a key that exists only in this process
    (a restart means starting the sign-in again, as before), expires after
    LOGIN_TTL, and names its state, so it fits one callback only.
    """

    def __init__(self) -> None:
        self._fernet = Fernet(Fernet.generate_key())

    def seal(self, pending: PendingLogin) -> str:
        return self._fernet.encrypt(json.dumps(asdict(pending)).encode()).decode()

    def open(self, state: str, sealed: str) -> PendingLogin | None:
        try:
            raw = json.loads(self._fernet.decrypt(sealed.encode(), ttl=LOGIN_TTL))
            pending = PendingLogin(**raw)
        except (InvalidToken, ValueError, TypeError):
            return None
        if not secrets.compare_digest(pending.state.encode(), state.encode()):
            return None
        if time.time() - pending.created > LOGIN_TTL:
            return None
        return pending

    def started(self, cookies: Mapping[str, str]) -> list[tuple[float, str]]:
        """(start time, cookie name) of the sign-ins a browser has in progress,
        oldest first; a cookie that does not open counts as the oldest."""
        found = []
        for name, value in cookies.items():
            if not name.startswith(LOGIN_COOKIE + "_"):
                continue
            try:
                created = float(json.loads(self._fernet.decrypt(value.encode()))["created"])
            except (InvalidToken, ValueError, TypeError, KeyError):
                created = 0.0
            found.append((created, name))
        return sorted(found)


class SessionStore:
    def __init__(self, idle: int, maximum: int) -> None:
        self.idle = idle
        self.maximum = maximum
        self._sessions: dict[str, Session] = {}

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

    def _prune(self) -> None:
        now = time.time()
        for sid, s in list(self._sessions.items()):
            if now - s.seen > self.idle or now - s.created > self.maximum:
                self._sessions.pop(sid, None)
        # Bounded memory: the oldest go first.
        while len(self._sessions) >= MAX_SESSIONS:
            oldest = min(self._sessions.values(), key=lambda s: s.seen)
            self._sessions.pop(oldest.id, None)

