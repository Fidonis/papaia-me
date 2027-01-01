"""Language, appearance and time zone of the person in the core service `prefs` (MF-13).

`prefs` (architecture D-02) is the one source of these settings for every
surface. The area reads and writes `/api/v1/preferences/me` with the person's
token for the audience `papaia-prefs` (W-17), never with a token of its own, so
`prefs` checks the person on every request. A write carries the etag the form
was built from as `If-Match`; a stale one is a conflict (412). Every answer is
bounded in time and size and checked against the closed sets of `prefs` before
anything of it is shown. The values are never logged.

Before every page of a signed-in person the area compares the etag of the frame
cookie `pk_ui` with the etag of the record its session took language, appearance
and time zone from (`follow`, as the kit's `current_preferences` does); another
etag means another module changed them, and `prefs` is read again before the
page renders, so its first byte is in the new language and appearance. A
matching etag costs no call; a failed read keeps the session's values and is
not tried again for RETRY_AFTER seconds. When the cookie names an older record
than `prefs` holds (a change without the frame's menu, such as the welcome or
the notifications, gives the record a new etag too), the answer carries the
current `pk_ui`, so no module reads `prefs` again on every page.

A refused exchange for `papaia-prefs` (the provider does not release the
audience to the area, for example while the pairing waits for approval) is
`no_access`, not `unreachable`: trying again later does not help.

The welcome of the overview (MF-06, UXA-P13) is recorded in the same record, in
`welcome_seen` under the area's own key `me` (RE-44): the change comes from the
kit (`papaia_kit.ui.prefs.welcome_change`), and the area keeps nothing of it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

import httpx
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id
from papaia_kit.errors import ErrorClass
from papaia_kit.ui.prefs import PreferencesError, parse_ui_cookie, welcome_change

from app.auth.oidc import ModuleTokenError, OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings
from prefs.model import APPEARANCES, LOCALES, valid_time_zone

log = logging.getLogger(__name__)

AUDIENCE = "papaia-prefs"
PATH = "/api/v1/preferences/me"
FIELDS = ("locale", "appearance", "time_zone")
MAX_ANSWER = 16 * 1024
# The etag as the frame's cookie `pk_ui` carries it (kit theme-sync).
ETAG = re.compile(r"[A-Za-z0-9._~+/=-]{1,128}")
# The area's key in `welcome_seen` (its client is `papaia-me`).
WELCOME_KEY = "me"
WELCOME_KEYS_MAX = 32
_SURFACE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_SEEN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
# How long `prefs` is left alone for one session after a reload failed (as the manager).
RETRY_AFTER = 30.0
# The audit code of a write refused because the area gets no token for `prefs`.
NO_ACCESS_CODE = "exchange_refused"

Status = Literal["ok", "stale", "invalid", "refused", "unreachable", "no_access"]


@dataclass(frozen=True)
class Platform:
    locale: str
    appearance: str
    time_zone: str
    etag: str
    # Surfaces whose welcome the person has seen; only the keys, never the times.
    welcome_seen: frozenset[str] = field(default_factory=frozenset)

    def values(self) -> dict[str, str]:
        return {"locale": self.locale, "appearance": self.appearance, "time_zone": self.time_zone}

    @property
    def cookie(self) -> str:
        """`pk_ui = <appearance>.<locale>.<etag>`: other surfaces compare the etag (UXB-P01)."""
        return f"{self.appearance}.{self.locale}.{self.etag}"

    def apply(self, session: Session) -> None:
        """The area's own pages follow the stored values from the next answer on."""
        session.lang = None if self.locale == "browser" else self.locale
        session.appearance = None if self.appearance == "system" else self.appearance
        session.time_zone = self.time_zone
        session.prefs_etag = self.etag


@dataclass(frozen=True)
class Answer:
    status: Status
    platform: Platform | None = None
    correlation_id: str = ""


def valid_value(name: str, value: object) -> bool:
    """A value `prefs` accepts for one of the three fields (its own closed sets)."""
    if name == "locale":
        return value in LOCALES
    if name == "appearance":
        return value in APPEARANCES
    if name == "time_zone":
        return valid_time_zone(value)
    return False


def _welcome_keys(value: object) -> frozenset[str] | None:
    """The keys of `welcome_seen` when it has the shape of `prefs`, else None."""
    if not isinstance(value, Mapping) or len(value) > WELCOME_KEYS_MAX:
        return None
    for key, seen in value.items():
        if not (isinstance(key, str) and _SURFACE.fullmatch(key)):
            return None
        if not (isinstance(seen, str) and _SEEN.fullmatch(seen)):
            return None
    return frozenset(value)


def _platform(raw: bytes, header_etag: str | None) -> Platform | None:
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    etag = body.get("etag")
    if header_etag is not None and header_etag.strip('"') != etag:
        return None
    if not (isinstance(etag, str) and ETAG.fullmatch(etag)):
        return None
    if not all(valid_value(name, body.get(name)) for name in FIELDS):
        return None
    welcome = _welcome_keys(body.get("welcome_seen", {}))
    if welcome is None:
        return None
    return Platform(body["locale"], body["appearance"], body["time_zone"], etag, welcome)


class PrefsClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient, keeper: TokenKeeper) -> None:
        self.s = settings
        self.http = http
        self.keeper = keeper

    async def read(self, session: Session, correlation_id: str) -> Answer:
        return await self._call(session, "GET", None, None, correlation_id)

    async def write(
        self, session: Session, change: dict[str, Any], etag: str, correlation_id: str
    ) -> Answer:
        """Change some of the three fields; anything else is refused before any call."""
        if not change or any(not valid_value(k, v) for k, v in change.items()):
            return Answer("invalid", correlation_id=correlation_id)
        if not ETAG.fullmatch(etag):
            return Answer("stale", correlation_id=correlation_id)
        return await self._call(session, "PUT", change, etag, correlation_id)

    async def write_welcome_seen(
        self, session: Session, moment: datetime, etag: str, correlation_id: str
    ) -> Answer:
        """Mark the area's welcome as seen at `moment`; the change is the kit's."""
        try:
            change = welcome_change(WELCOME_KEY, moment)
        except PreferencesError:
            return Answer("invalid", correlation_id=correlation_id)
        if not ETAG.fullmatch(etag):
            return Answer("stale", correlation_id=correlation_id)
        return await self._call(session, "PUT", change, etag, correlation_id)

    async def _call(
        self,
        session: Session,
        method: str,
        change: dict[str, Any] | None,
        etag: str | None,
        correlation_id: str,
    ) -> Answer:
        if self.s.security_profile == "kritis" and not self.s.prefs_url.startswith("https://"):
            # As for every module: never plain http under kritis.
            log.warning("prefs: plain http refused under kritis")
            return Answer("unreachable", correlation_id=correlation_id)
        try:
            token = await self.keeper.module_token(session, AUDIENCE)
        except SessionEnded:
            raise
        except ModuleTokenError as exc:
            if exc.error_class == ErrorClass.FORBIDDEN_OR_NOT_FOUND:
                # Not a fault that passes: the provider does not release `prefs` to the area.
                log.warning("no token for prefs: exchange refused (%s)", exc.code)
                return Answer("no_access", correlation_id=correlation_id)
            log.warning("no token for prefs: %s", exc.__class__.__name__)
            return Answer("unreachable", correlation_id=correlation_id)
        except OIDCError as exc:
            log.warning("no token for prefs: %s", exc.__class__.__name__)
            return Answer("unreachable", correlation_id=correlation_id)
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: correlation_id,
        }
        content = None
        if change is not None:
            content = json.dumps(change).encode()
            headers["Content-Type"] = "application/json"
            headers["If-Match"] = f'"{etag}"'
        request = self.http.build_request(
            method, self.s.prefs_url + PATH, headers=headers, content=content
        )

        async def send() -> tuple[int, bytes, str | None]:
            response = await self.http.send(request, stream=True)
            try:
                body = b""
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_ANSWER:
                        raise ValueError("answer too large")
                return response.status_code, body, response.headers.get("etag")
            finally:
                await response.aclose()

        try:
            status, raw, header_etag = await asyncio.wait_for(send(), self.s.module_timeout)
        except (TimeoutError, httpx.HTTPError, ValueError) as exc:
            log.info("prefs op=%s result=unreachable reason=%s", method, exc.__class__.__name__)
            return Answer("unreachable", correlation_id=correlation_id)
        # Who and what came back; never a value (concept 3.6).
        log.info("prefs sub=%s op=%s status=%s", session.sub, method, status)
        if status == 200:  # noqa: PLR2004
            platform = _platform(raw, header_etag)
            if platform is None:
                return Answer("unreachable", correlation_id=correlation_id)
            return Answer("ok", platform, correlation_id)
        outcome: Status = {412: "stale", 400: "invalid", 422: "invalid"}.get(  # type: ignore[assignment]
            status, "refused" if status in (401, 403) else "unreachable"
        )
        return Answer(outcome, correlation_id=correlation_id)


def reload_needed(session: Session, cookie_header: str | None) -> bool:
    """Whether `pk_ui` names another record than the session's (kit `current_preferences`).

    The session holds no etag yet, or the cookie carries another one. Without a
    readable cookie the session's values stand."""
    if session.prefs_etag is None:
        return True
    cookie = parse_ui_cookie(cookie_header)
    return cookie is not None and cookie.etag != session.prefs_etag


async def follow(
    client: PrefsClient, session: Session, cookie_header: str | None
) -> Platform | None:
    """Take a change made in another module over before the page renders.

    Reads `prefs` only when `reload_needed`; a failure leaves the session's values
    and holds further reads back for RETRY_AFTER seconds, so neither a stopped
    `prefs` nor a missing pairing slows every page down.

    Returns the record just read when `pk_ui` names an older one; the answer then
    sets the cookie to it, else every further page would read `prefs` again."""
    if not reload_needed(session, cookie_header) or time.monotonic() < session.prefs_retry_at:
        return None
    answer = await client.read(session, new_correlation_id())
    if answer.platform is None:
        log.info("prefs not followed: %s", answer.status)
        session.prefs_retry_at = time.monotonic() + RETRY_AFTER
        return None
    session.prefs_retry_at = 0.0
    answer.platform.apply(session)
    cookie = parse_ui_cookie(cookie_header)
    stale = cookie is not None and cookie.etag != answer.platform.etag
    return answer.platform if stale else None
