"""Notification preferences of the person in the core service `prefs` (MF-12, MF-40, D-02).

The page "Benachrichtigungen" shows and writes the five notification fields of
`prefs`: preferred channel, fallback channel, fallback delay, quiet hours and
time zone. The area keeps none of them: it reads them with the person's token
of the audience `papaia-prefs` when the page is asked for and writes them with
`PUT /api/v1/preferences/me` and `If-Match`. The form is checked here with the
store's own rules first (`prefs.model`); the store checks again and decides.
Calls are bounded in time and size like the module calls (concept 3.6, 3.7).
Each write leaves one `papaia.audit/1` row of the caller with the correlation
id it sent, never a value. The states of the channels come from
`GET /api/v1/channels` of `prefs`: a channel the operator switched off is shown
but cannot be chosen (ME-07-A7).

A token exchange for `papaia-prefs` the provider refuses (it does not release
the audience to the area, for example while the pairing waits for approval) is
`no_access`, not `unreachable`: trying again later does not help. Reads show
it with the contact point; a write is refused and audited as denied with
`exchange_refused`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import zoneinfo
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

import httpx
from babel.dates import get_timezone_location, get_timezone_name
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id
from papaia_kit.errors import ErrorClass

from app.audit import AuditLog, Result
from app.auth.oidc import ModuleTokenError, OIDCError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings, module_tls
from app.core.modules import ETAG, WriteResult
from app.core.prefs import NO_ACCESS_CODE
from prefs import model

log = logging.getLogger(__name__)

AUDIENCE = "papaia-prefs"
CATALOG_ID = "prefs"
PATH = "/api/v1/preferences/me"
CHANNELS_PATH = "/api/v1/channels"
MAIL_TEST_PATH = "/api/v1/channels/mail/test"
# Contract code of `prefs` for a write that chooses a switched-off channel.
CHANNEL_DISABLED = "channel_disabled"
# The key of this page in the session's flash and undo entries.
KEY = "prefs/reachability"
FIELDS = model.NOTIFICATION_FIELDS
DAYS = model.DAYS
CHANNELS = model.CHANNELS
NONE = model.FALLBACK_NONE
FALLBACK_AFTER = model.FALLBACK_AFTER
ETAG_MAX = 256
TEXT_MAX = 64
# Every name the form may send; anything else is refused before it is read.
FORM_NAMES = frozenset(
    {
        "csrf_token",
        "_etag",
        "_action",
        "preferred_channel",
        "fallback_channel",
        "fallback_after",
        "quiet_hours.enabled",
        "quiet_hours.start",
        "quiet_hours.end",
        "quiet_hours.days",
        "time_zone",
    }
)
_SINGLE = FORM_NAMES - {"quiet_hours.days"}
# Zones offered in the selection: the IANA names of places, plus UTC.
_ZONE_PREFIXES = (
    "Africa/",
    "America/",
    "Antarctica/",
    "Arctic/",
    "Asia/",
    "Atlantic/",
    "Australia/",
    "Europe/",
    "Indian/",
    "Pacific/",
)


class NoAccessError(ConnectionError):
    """The provider refuses the exchange for `papaia-prefs`: the area gets no token."""


class FormRefusedError(ValueError):
    """The form carries a name it does not have, or one name twice."""


def check_names(form: Mapping[str, Sequence[str]]) -> None:
    """Unknown fields and repeated single fields are refused (security condition)."""
    for name, values in form.items():
        if name not in FORM_NAMES:
            raise FormRefusedError("unknown field")
        if name in _SINGLE and len(values) != 1:
            raise FormRefusedError("repeated field")
        if name == "quiet_hours.days" and len(values) > len(DAYS):
            raise FormRefusedError("too many days")
        if any(len(v) > ETAG_MAX for v in values):
            raise FormRefusedError("value too long")


def _one(form: Mapping[str, Sequence[str]], name: str) -> str:
    values = form.get(name) or [""]
    return values[-1].strip()[:TEXT_MAX]


def submitted(form: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """What the person typed, for showing the form again; nothing is checked here."""
    after = _one(form, "fallback_after")
    return {
        "preferred_channel": _one(form, "preferred_channel"),
        "fallback_channel": _one(form, "fallback_channel"),
        "fallback_after": int(after) if after.isdigit() and len(after) <= 2 else after,  # noqa: PLR2004
        "quiet_hours": {
            "enabled": _one(form, "quiet_hours.enabled") == "on",
            "start": _one(form, "quiet_hours.start"),
            "end": _one(form, "quiet_hours.end"),
            "days": [d for d in form.get("quiet_hours.days", []) if d in DAYS],
        },
        "time_zone": _one(form, "time_zone"),
    }


def parse_form(form: Mapping[str, Sequence[str]]) -> tuple[dict[str, Any], dict[str, str]]:
    """The five fields from the form and the errors per field (MF-12 "Prüfungen").

    Error keys: `preferred_channel`, `fallback_channel`, `fallback_after`,
    `quiet_hours.start`, `quiet_hours.end`, `quiet_hours.days`, `time_zone`;
    codes `required`, `invalid_choice`, `fallback_same`, `invalid_time`,
    `same_times`, `no_days`, `duplicate`."""
    errors: dict[str, str] = {}
    preferred = _one(form, "preferred_channel")
    if preferred not in CHANNELS:
        errors["preferred_channel"] = "required" if not preferred else "invalid_choice"
    fallback = _one(form, "fallback_channel")
    if fallback not in (*CHANNELS, NONE):
        errors["fallback_channel"] = "required" if not fallback else "invalid_choice"
    elif fallback == preferred:
        errors["fallback_channel"] = "fallback_same"
    raw_after = _one(form, "fallback_after")
    after = int(raw_after) if raw_after.isdigit() and len(raw_after) <= 2 else None  # noqa: PLR2004
    if after not in FALLBACK_AFTER:
        errors["fallback_after"] = "required" if not raw_after else "invalid_choice"
    enabled = _one(form, "quiet_hours.enabled") == "on"
    start, end = _one(form, "quiet_hours.start"), _one(form, "quiet_hours.end")
    for key, value in (("quiet_hours.start", start), ("quiet_hours.end", end)):
        if not model.valid_time(value):
            errors[key] = "invalid_time"
    if "quiet_hours.start" not in errors and "quiet_hours.end" not in errors and start == end:
        errors["quiet_hours.end"] = "same_times"
    days = [d.strip() for d in form.get("quiet_hours.days", [])]
    if any(d not in DAYS for d in days):
        errors["quiet_hours.days"] = "invalid_choice"
    elif len(set(days)) != len(days):
        errors["quiet_hours.days"] = "duplicate"
    elif enabled and not days:
        errors["quiet_hours.days"] = "no_days"
    time_zone = _one(form, "time_zone")
    if not model.valid_time_zone(time_zone):
        errors["time_zone"] = "required" if not time_zone else "invalid_choice"
    if errors:
        return {}, errors
    values = {
        "preferred_channel": preferred,
        "fallback_channel": fallback,
        "fallback_after": after,
        "quiet_hours": {
            "enabled": enabled,
            "start": start,
            "end": end,
            # In the order of the week, whatever order the browser sent.
            "days": [d for d in DAYS if d in days],
        },
        "time_zone": time_zone,
    }
    # The store's own rules decide in the end; a form that passes here passes there.
    try:
        model.parse_change(values, azp="papaia-me")
    except (ValueError, PermissionError):
        return {}, {"": "invalid"}
    return values, {}


def switched_off(
    before: Mapping[str, Any], values: Mapping[str, Any], disabled: frozenset[str]
) -> dict[str, str]:
    """Errors for channel fields the form newly sets to a switched-off channel (ME-07-A7).

    A choice already stored is kept; `prefs` decides the same way."""
    return {name: CHANNEL_DISABLED for name in model.newly_disabled(before, values, disabled)}


def keep_switched_off(
    form: Mapping[str, Sequence[str]], stored: Mapping[str, Any], disabled: frozenset[str]
) -> dict[str, list[str]]:
    """The form with a stored, switched-off channel put back where the browser left it out.

    A browser does not send a disabled option, so a channel field whose stored
    value the operator switched off arrives empty. That choice is kept as it is
    (ME-07-A7); every other missing field stays missing and `parse_form` names it."""
    out = {key: list(values) for key, values in form.items()}
    for name in ("preferred_channel", "fallback_channel"):
        value = stored.get(name)
        if not out.get(name) and isinstance(value, str) and value in disabled:
            out[name] = [value]
    return out


def disabled_channels(body: object) -> frozenset[str] | None:
    """The switched-off channels of a channels answer; None when it breaks the rules."""
    if not isinstance(body, dict) or not isinstance(body.get("channels"), list):
        return None
    disabled = set()
    for row in body["channels"]:
        if not isinstance(row, dict) or row.get("channel") not in CHANNELS:
            return None
        if row.get("state") == "disabled":
            disabled.add(row["channel"])
        elif row.get("state") != "enabled":
            return None
    return frozenset(disabled)


def move(values: dict[str, Any], channel: str, direction: str) -> dict[str, Any]:
    """The order "Reihenfolge" (ME-42-A5): moving a channel up or down swaps the
    preferred and the fallback channel; without a fallback there is nothing to swap."""
    out = dict(values)
    preferred, fallback = out.get("preferred_channel"), out.get("fallback_channel")
    if fallback in CHANNELS and preferred in CHANNELS and fallback != preferred:
        up = direction == "up" and channel == fallback
        down = direction == "down" and channel == preferred
        if up or down:
            out["preferred_channel"], out["fallback_channel"] = fallback, preferred
    return out


@cache
def time_zones(lang: str) -> tuple[tuple[str, str], ...]:
    """(IANA name, "Ort (Name)") of every offered zone, sorted by the shown text."""
    names = sorted(
        z for z in zoneinfo.available_timezones() if z.startswith(_ZONE_PREFIXES) or z == "UTC"
    )
    out = []
    for name in names:
        try:
            city = get_timezone_location(name, locale=lang, return_city=True)
            long = get_timezone_name(name, width="long", locale=lang)
        except (LookupError, ValueError):
            city, long = name, ""
        out.append((name, f"{city} ({long})" if long and long != city else city))
    return tuple(sorted(out, key=lambda row: (row[1].casefold(), row[0])))


# -- calls to prefs ---------------------------------------------------------------------


@dataclass
class Preferences:
    state: str  # ok | unreachable | forbidden | no_access
    values: dict[str, Any] | None = None
    etag: str | None = None


def _etag(raw: str | None) -> str | None:
    if raw and ETAG.fullmatch(raw):
        return raw
    return None


def notification_values(body: object) -> dict[str, Any] | None:
    """The five fields of a stored record; None when the answer breaks the rules."""
    if not isinstance(body, dict) or any(name not in body for name in FIELDS):
        return None
    values = {name: body[name] for name in FIELDS}
    try:
        model.parse_change(values, azp="papaia-me")
    except (ValueError, PermissionError):
        return None
    return values


class PrefsClient:
    def __init__(
        self,
        settings: Settings,
        keeper: TokenKeeper,
        audit: AuditLog,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.s = settings
        self.keeper = keeper
        self.audit = audit
        self.http = httpx.AsyncClient(
            transport=transport, follow_redirects=False, verify=module_tls(settings, "prefs")
        )

    async def aclose(self) -> None:
        await self.http.aclose()

    async def _send(
        self,
        session: Session,
        method: str,
        *,
        body: Any = None,
        if_match: str | None = None,
        correlation_id: str,
        path: str = PATH,
    ) -> tuple[int, bytes, str | None]:
        url = self.s.prefs_url.rstrip("/") + path
        if not url.startswith("https://") and self.s.security_profile == "kritis":
            log.warning("prefs: plain http refused under kritis")
            raise ConnectionError("plain http")
        try:
            token = await self.keeper.module_token(session, AUDIENCE)
        except SessionEnded:
            raise
        except ModuleTokenError as exc:
            if exc.error_class == ErrorClass.FORBIDDEN_OR_NOT_FOUND:
                # Not a fault that passes: the provider does not release `prefs` to the area.
                log.warning("no token for prefs: exchange refused (%s)", exc.code)
                raise NoAccessError("exchange refused") from None
            log.warning("no token for prefs: %s", exc)
            raise ConnectionError("token") from exc
        except OIDCError as exc:
            log.warning("no token for prefs: %s", exc)
            raise ConnectionError("token") from exc
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            CORRELATION_HEADER: correlation_id,
        }
        content = None
        if if_match is not None:
            headers["If-Match"] = if_match
        if body is not None:
            content = json.dumps(body, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        limit = self.s.max_response_bytes

        async def call() -> tuple[int, bytes, str | None]:
            request = self.http.build_request(method, url, headers=headers, content=content)
            response = await self.http.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit:
                        raise ConnectionError("answer too large")
                    chunks.append(chunk)
                return response.status_code, b"".join(chunks), response.headers.get("etag")
            finally:
                await response.aclose()

        try:
            return await asyncio.wait_for(call(), self.s.module_timeout)
        except (TimeoutError, httpx.HTTPError) as exc:
            raise ConnectionError(exc.__class__.__name__) from exc

    async def read(self, session: Session) -> Preferences:
        try:
            status, raw, tag = await self._send(session, "GET", correlation_id=new_correlation_id())
        except NoAccessError:
            return Preferences("no_access")
        except ConnectionError:
            return Preferences("unreachable")
        if status in (401, 403, 404):
            return Preferences("forbidden")
        if status != 200:  # noqa: PLR2004
            return Preferences("unreachable")
        try:
            body = json.loads(raw)
        except (UnicodeDecodeError, ValueError, RecursionError):
            return Preferences("unreachable")
        values = notification_values(body)
        etag = _etag(tag)
        if values is None or etag is None:
            return Preferences("unreachable")
        return Preferences("ok", values, etag)

    async def channel_states(self, session: Session) -> frozenset[str] | None:
        """Channels the operator switched off; None when `prefs` cannot tell."""
        try:
            status, raw, _ = await self._send(
                session, "GET", correlation_id=new_correlation_id(), path=CHANNELS_PATH
            )
        except ConnectionError:
            return None
        if status != 200:  # noqa: PLR2004
            return None
        try:
            return disabled_channels(json.loads(raw))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None

    async def disabled(self, session: Session) -> frozenset[str]:
        """Channels the operator switched off; none when `prefs` cannot tell.

        Without an answer every option stays open: `prefs` refuses a switched-off
        channel on save anyway."""
        return await self.channel_states(session) or frozenset()

    async def mail_test(self, session: Session, correlation_id: str) -> tuple[int, bytes]:
        """`POST /api/v1/channels/mail/test` with the person's token and no body (ME-07-A8)."""
        status, raw, _ = await self._send(
            session, "POST", correlation_id=correlation_id, path=MAIL_TEST_PATH
        )
        return status, raw

    async def write(self, session: Session, values: dict[str, Any], etag: str) -> WriteResult:
        """`PUT /api/v1/preferences/me` with the five fields and `If-Match`."""
        correlation_id = new_correlation_id()
        try:
            status, raw, tag = await self._send(
                session, "PUT", body=values, if_match=etag, correlation_id=correlation_id
            )
            result = _result(status, raw, tag)
        except NoAccessError:
            result = WriteResult("no_access")
        except ConnectionError:
            result = WriteResult("unreachable")
        result.correlation_id = correlation_id
        outcome: Result = "denied"
        if result.status == "ok":
            outcome = "allowed"
            # The time zone is in the record every page takes over (app.core.prefs.follow):
            # the next one reads it again.
            session.prefs_etag = None
        elif result.status == "unreachable":
            outcome = "error"
        code = NO_ACCESS_CODE if result.status == "no_access" else result.status
        self._record(session, correlation_id, outcome, None if outcome == "allowed" else code)
        return result

    def refuse_write(self, session: Session, correlation_id: str) -> None:
        """The audit row of a save refused before sending: the area gets no token."""
        self._record(session, correlation_id, "denied", NO_ACCESS_CODE)

    def _record(
        self, session: Session, correlation_id: str, outcome: Result, error_code: str | None
    ) -> None:
        self.audit.operation(
            operation="me.write",
            effect="write",
            result=outcome,
            sub=session.sub,
            role="caller",
            correlation_id=correlation_id,
            error_code=error_code,
            catalog_id=CATALOG_ID,
        )


def _result(status: int, raw: bytes, tag: str | None) -> WriteResult:
    if 200 <= status < 300:  # noqa: PLR2004
        try:
            values = notification_values(json.loads(raw))
        except (UnicodeDecodeError, ValueError, RecursionError):
            values = None
        return WriteResult("ok", values=values, etag=_etag(tag))
    if status in (412, 428):
        return WriteResult("stale")
    if status in (401, 403, 404):
        return WriteResult("forbidden")
    if status == 429:  # noqa: PLR2004
        return WriteResult("rate_limited")
    if status == 422 and _contract_code(raw) == CHANNEL_DISABLED:  # noqa: PLR2004
        # Switched off between reading the page and saving it.
        return WriteResult("invalid", errors={"": CHANNEL_DISABLED})
    if status in (400, 422):
        # The store refused what the area had already checked: a rule of a newer store.
        return WriteResult("invalid", errors={"": "invalid"})
    return WriteResult("unreachable")


def _contract_code(raw: bytes) -> str | None:
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    code = body.get("contract_code") if isinstance(body, dict) else None
    return code if isinstance(code, str) else None
