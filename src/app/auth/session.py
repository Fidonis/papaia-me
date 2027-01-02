"""Server-side sessions: the browser holds an opaque id, never a token.

The concept (3.3) asks that no token reaches the browser. The cookie therefore
carries 32 random bytes and their HMAC-SHA-256 under `ME_SESSION_SECRET` (MF-42,
ISB-B20) and nothing else; an id without a valid signature is no session.
Refresh token, access token and the exchanged module tokens stay in this process.
The store is in memory: the image runs one worker, and a restart only means
signing in again. Sessions end after an idle time and after a hard maximum.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from starlette.responses import Response

COOKIE = "papaia_me_session"


def expire_cookie(response: Response, name: str, path: str, *, secure: bool) -> None:
    """Remove a cookie of the area with the attributes it was set with: the removal
    carries HttpOnly, Secure and SameSite like every other cookie (ME-27-A3)."""
    response.delete_cookie(name, path=path, secure=secure, httponly=True, samesite="lax")


# One cookie per sign-in in progress: `<LOGIN_COOKIE>_<digest of the state>`.
LOGIN_COOKIE = "papaia_me_login"
LOGIN_TTL = 600
# Sign-ins one browser may have in progress at once; older ones are dropped.
LOGIN_PER_BROWSER = 4
MAX_SESSIONS = 10_000
# Bounds of a cookie value: 43 characters of id, a dot, 43 of signature.
MAX_COOKIE = 128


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
    # The provider's session (`sid` of the ID token); the back-channel sign-out names it.
    provider_sid: str | None = field(default=None, repr=False)
    token_locale: str | None = None
    lang: str | None = None
    # Appearance chosen with the frame's switch (light | dark); none follows the system.
    appearance: str | None = None
    # The person's time zone from the same record; none follows the installation's.
    time_zone: str | None = None
    # Etag of the `prefs` record these three were taken from; a `pk_ui`
    # with another etag (a change in another module) reloads them before the page.
    prefs_etag: str | None = None
    # Monotonic time before which `prefs` is not asked again after a failed reload.
    prefs_retry_at: float = 0.0
    # Roles of the ID token, for display only (switcher, tiles); they grant nothing.
    roles: tuple[str, ...] = ()
    # Profile claims of the ID token (closed set, page "Konto"); display only.
    profile: dict[str, str] = field(default_factory=dict, repr=False)
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    module_tokens: dict[str, ModuleToken] = field(default_factory=dict, repr=False)
    # Short-lived page state; values only, never written anywhere else.
    flash: dict[str, Any] = field(default_factory=dict, repr=False)
    # Previous values of a version 1 group with the time of the save (MF-21).
    undo: dict[str, tuple[dict[str, Any], float]] = field(default_factory=dict, repr=False)
    # Version 2 undo tokens handed to this session: token -> (module, page, time).
    undo_tokens: dict[str, tuple[str, str, float]] = field(default_factory=dict, repr=False)
    # How to take back a write to the platform's memory: one-time token -> (what to
    # write, time). Dropped after the undo window (MF-21).
    memory_undo: dict[str, tuple[dict[str, Any], float]] = field(default_factory=dict, repr=False)
    drafts: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    # A step that was sent away for a sign-in and not carried out: the page the person comes back
    # to, which says so once, and whether she was asked to sign in. The provider may have answered
    # from its own session instead, without asking her.
    again: tuple[str, bool] | None = None
    # Modules that answered 403 to this person: not shown anywhere (concept 3.3).
    hidden_modules: set[str] = field(default_factory=set)
    # Groups a module left out of its answer for this person: `<module>/<group>`.
    hidden_groups: set[str] = field(default_factory=set)
    # Sensitive operations waiting for a fresh sign-in: ticket -> (operation, start).
    fresh_tickets: dict[str, tuple[str, float]] = field(default_factory=dict, repr=False)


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
    # Where a cancelled step-up returns to: the page the operation started from.
    cancel: str = "/"
    # The sign-in interrupted a step of the person: the page she comes back to says so.
    again: bool = False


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
    def __init__(self, idle: int, maximum: int, secret: str) -> None:
        self.idle = idle
        self.maximum = maximum
        self._key = hashlib.sha256(b"papaia-me session cookie\0" + secret.encode()).digest()
        self._sessions: dict[str, Session] = {}

    # -- cookie ----------------------------------------------------------------------
    def _mac(self, sid: str) -> str:
        digest = hmac.new(self._key, sid.encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    def sign(self, sid: str) -> str:
        """The cookie value of a session: its id and the id's signature."""
        return f"{sid}.{self._mac(sid)}"

    def from_cookie(self, value: str | None) -> Session | None:
        """The session a cookie names, or None when its signature does not match."""
        if not value or len(value) > MAX_COOKIE:
            return None
        sid, dot, mac = value.partition(".")
        if not dot or not hmac.compare_digest(mac.encode(), self._mac(sid).encode()):
            return None
        return self.get(sid)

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

    def end(self, *, sub: str | None, provider_sid: str | None) -> list[Session]:
        """End the sessions of a provider session, or of a person when only `sub` is named.

        With both named, a session must match both (Back-Channel Logout 1.0, 2.6)."""
        ended = []
        for session in list(self._sessions.values()):
            if sub is not None and session.sub != sub:
                continue
            if provider_sid is not None and session.provider_sid != provider_sid:
                continue
            if sub is None and provider_sid is None:
                continue
            self._sessions.pop(session.id, None)
            ended.append(session)
        return ended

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
