"""Sign-in, callback, step-up and sign-out (concept 3.3, 3.6).

The code flow runs with PKCE (S256), `state` and `nonce`. What the callback needs
(verifier, nonce, where to return) travels in a sealed cookie of the browser that
started the sign-in (`PendingSeal`), so a callback carried into another browser is
refused and the area keeps no state of sign-ins in progress. After the callback the
browser holds only an opaque session id; the tokens stay on the server.

A step-up counts only with a sign-in made after it was asked for (`auth_time` not
before the start of the step-up) by the same person.

The provider ends sessions here through `/auth/backchannel-logout` (OpenID Connect
Back-Channel Logout 1.0, MF-42); a sign-out here also drops the person's
exchanged module tokens.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from papaia_kit.errors import load_catalog

from app.audit import AuditLog
from app.auth.csrf import csrf_ok
from app.auth.fresh import CANCELLED
from app.auth.oidc import (
    SIGNED_OUT_STATE,
    LogoutTokenError,
    OIDCClient,
    OIDCError,
    TokenSet,
    pkce_pair,
)
from app.auth.profile import profile_claims
from app.auth.separation import taken_over
from app.auth.session import (
    COOKIE,
    LOGIN_PER_BROWSER,
    LOGIN_TTL,
    PendingLogin,
    PendingSeal,
    Session,
    SessionStore,
    expire_cookie,
    login_cookie,
)
from app.config import Settings
from app.core import states
from app.shell import roles_of
from app.web import (
    current_session,
    error_page,
    lang_of,
    login_redirect,
    render,
    safe_next,
    translator,
)

log = logging.getLogger(__name__)
SIGNED_OUT = "/_kit/signed-out"
# The same page when only the area's own session is known to have ended.
SIGNED_OUT_HERE = f"{SIGNED_OUT}?only=here"
router = APIRouter(prefix="/auth")
BACKCHANNEL_PATH = "/auth/backchannel-logout"
# A form with one logout token of at most 16 KiB, URL-encoded.
MAX_BACKCHANNEL_BODY = 32 * 1024
# When one person leaves this browser or the next one arrives, the browser drops
# what it kept of this origin, so "Back" shows no page of the one before (ME-32-A4).
CLEAR_ON_SIGN_OUT = '"cache", "cookies", "storage"'
CLEAR_ON_SIGN_IN = '"cache", "storage"'


def _start(
    request: Request,
    next_path: str,
    *,
    step_up_session: str | None,
    previous: int,
    cancel: str = "/",
    again: bool = False,
) -> Response:
    settings: Settings = request.app.state.settings
    oidc: OIDCClient = request.app.state.oidc
    seal: PendingSeal = request.app.state.pending
    verifier, challenge = pkce_pair()
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    sealed = seal.seal(
        PendingLogin(
            state=state,
            verifier=verifier,
            nonce=nonce,
            next=safe_next(next_path),
            created=time.time(),
            step_up_session=step_up_session,
            previous_auth_time=previous,
            cancel=safe_next(cancel),
            again=again,
        )
    )
    url = oidc.authorize_url(state, challenge, nonce, step_up=step_up_session is not None)
    response = RedirectResponse(url, 302)
    # A browser keeps a few sign-ins in progress (several tabs); older ones go.
    started = seal.started(request.cookies)
    for _created, name in started[: max(0, len(started) - LOGIN_PER_BROWSER + 1)]:
        expire_cookie(response, name, "/auth", secure=request.app.state.settings.secure_cookies)
    response.set_cookie(
        login_cookie(state),
        sealed,
        max_age=LOGIN_TTL,
        path="/auth",
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.get("/login")
async def login(request: Request, next: str = "/", again: str = "") -> Response:  # noqa: A002
    oidc: OIDCClient = request.app.state.oidc
    if not await oidc.ready():
        # MF-08 last row (ME-43-A3): a page that says so, not a redirect to a service
        # that does not answer and back again.
        return _sign_in_down(request)
    return _start(request, next, step_up_session=None, previous=0, again=again == "1")


def _sign_in_down(request: Request) -> Response:
    _ = translator(request)
    lang = lang_of(request, None)
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    contact = ((catalog.branding if catalog is not None else None) or {}).get("contact") or {}
    name = contact.get("name") if isinstance(contact, dict) else None
    notice = states.sign_in_down(_, name or load_catalog().contact_default[lang])
    return render(request, "error.html", None, 503, heading=_("Sign-in unavailable"), notice=notice)


@router.get("/step-up")
async def step_up(
    request: Request,
    next: str = "/",  # noqa: A002
    cancel: str = "/",
    again: str = "",
) -> Response:
    """A fresh sign-in, asked for when a module answers `step_up_required` or a
    sensitive operation finds the session's sign-in too old (MF-20)."""
    session = current_session(request)
    if session is None:
        return login_redirect(safe_next(next), again=again == "1")
    return _start(
        request,
        next,
        step_up_session=session.id,
        previous=session.auth_time,
        cancel=cancel,
        again=again == "1",
    )


def _step_up_cancelled(request: Request, seal: PendingSeal, state: str) -> Response | None:
    """The person cancelled a fresh sign-in at the provider (ME-33-A3).

    Nothing changes: the session stays as it was, the sign-in in progress is
    dropped and the page the operation started from is shown again.
    """
    cookie = login_cookie(state)
    sealed = request.cookies.get(cookie, "")
    pending = seal.open(state, sealed) if sealed else None
    if pending is None or pending.step_up_session is None:
        return None
    session = current_session(request)
    if session is None or session.id != pending.step_up_session:
        return None
    session.flash[pending.cancel] = CANCELLED
    response = RedirectResponse(pending.cancel, 303)
    expire_cookie(response, cookie, "/auth", secure=request.app.state.settings.secure_cookies)
    return response


def _interrupted(pending: PendingLogin, auth_time: int) -> tuple[str, bool] | None:
    """The page that says a step was not carried out, and whether this sign-in asked the person.
    An open session at the provider answers without asking; the time is then an earlier one."""
    if not pending.again:
        return None
    return urlsplit(pending.next).path, auth_time >= int(pending.created)


def _confirmed_again(
    session: Session, tokens: TokenSet, auth_time: int, again: tuple[str, bool] | None
) -> None:
    session.refresh_token = tokens.refresh_token
    session.access_token = tokens.access_token
    session.access_expires_at = tokens.access_expires_at
    session.auth_time = auth_time
    # A fresh sign-in may open a new session at the provider; its sign-out names that one.
    sid = tokens.claims.get("sid")
    session.provider_sid = sid if isinstance(sid, str) else None
    session.again = again
    session.module_tokens.clear()


@router.get("/callback")
async def callback(  # noqa: PLR0911 - one answer per way a sign-in can fail
    request: Request, code: str = "", state: str = "", error: str = ""
) -> Response:
    _ = translator(request)
    settings: Settings = request.app.state.settings
    sessions: SessionStore = request.app.state.sessions
    oidc: OIDCClient = request.app.state.oidc
    failed = _("The sign-in could not be completed. Please start again.")
    seal: PendingSeal = request.app.state.pending
    if state == SIGNED_OUT_STATE and not code and not error:
        # Whoever still has a session here is not told otherwise, for example by a foreign link.
        return RedirectResponse(SIGNED_OUT if current_session(request) is None else "/", 303)
    if error:
        # The provider's text is not shown: it is input from the address bar.
        log.info("sign-in ended by the provider")
        cancelled = _step_up_cancelled(request, seal, state) if state else None
        return cancelled or error_page(request, 400, _("Sign-in failed"), failed)
    cookie = login_cookie(state) if state else ""
    sealed = request.cookies.get(cookie, "") if cookie else ""
    pending = seal.open(state, sealed) if sealed else None
    if pending is None or not code:
        refused: Response = error_page(request, 400, _("Sign-in failed"), failed)
        if sealed:
            expire_cookie(
                refused, cookie, "/auth", secure=request.app.state.settings.secure_cookies
            )
        return refused
    try:
        tokens = await oidc.exchange_code(code, pending.verifier, pending.nonce)
    except OIDCError as exc:
        log.warning("sign-in refused: %s", exc)
        return error_page(request, 400, _("Sign-in failed"), failed)

    claims = tokens.claims
    acting = taken_over(claims)
    if acting is not None:
        # The administration took this session over at the provider: the area is
        # the person's own only (ME-34-A2). Nothing of the tokens is kept.
        log.warning("sign-in refused: the session was taken over")
        audit: AuditLog = request.app.state.audit
        audit.session_taken_over(actor=acting.actor, person=str(claims["sub"]))
        taken: Response = error_page(
            request,
            403,
            _("Access refused"),
            _(
                "My area is open only to the signed-in person. A session taken over by "
                "someone else is not accepted; the attempt has been recorded."
            ),
        )
        expire_cookie(taken, cookie, "/auth", secure=request.app.state.settings.secure_cookies)
        return taken
    auth_time = int(claims.get("auth_time") or 0)
    if pending.step_up_session is not None:
        session = sessions.get(pending.step_up_session)
        # A provider that ignored `prompt=login` keeps an earlier auth_time (also one
        # of a sign-in elsewhere after this session began); another account is not
        # this person confirming anything. Only a sign-in made after the step-up was
        # asked for counts.
        if (
            session is None
            or claims["sub"] != session.sub
            or auth_time <= pending.previous_auth_time
            or auth_time < int(pending.created)
        ):
            log.warning("step-up refused")
            return error_page(
                request,
                403,
                _("Sign-in not confirmed"),
                _("The fresh sign-in could not be confirmed. Nothing was changed."),
            )
        _confirmed_again(session, tokens, auth_time, _interrupted(pending, auth_time))
        response = RedirectResponse(pending.next, 302)
        expire_cookie(response, cookie, "/auth", secure=request.app.state.settings.secure_cookies)
        return response

    old = sessions.from_cookie(request.cookies.get(COOKIE))
    if old is not None:
        sessions.drop(old.id)
    locale = claims.get("locale")
    provider_sid = claims.get("sid")
    session = sessions.create(
        sub=str(claims["sub"]),
        name=str(claims.get("name") or claims.get("preferred_username") or ""),
        auth_time=auth_time,
        provider_sid=provider_sid if isinstance(provider_sid, str) else None,
        refresh_token=tokens.refresh_token,
        access_token=tokens.access_token,
        access_expires_at=tokens.access_expires_at,
        token_locale=locale if isinstance(locale, str) else None,
        roles=roles_of(claims, tokens.access_claims),
        profile=profile_claims(claims),
        again=_interrupted(pending, auth_time),
    )
    response = RedirectResponse(pending.next, 302)
    response.headers["Clear-Site-Data"] = CLEAR_ON_SIGN_IN
    expire_cookie(response, cookie, "/auth", secure=request.app.state.settings.secure_cookies)
    response.set_cookie(
        COOKIE,
        sessions.sign(session.id),
        max_age=settings.session_max_seconds,
        path="/",
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.post("/logout")
async def logout(
    request: Request,
    csrf_token: Annotated[str, Form()] = "",
    pk_csrf: Annotated[str, Form()] = "",
) -> Response:
    """End the provider's session too, so the next visit asks for the password again. Where that
    did not happen, or cannot be known, the page says so and leads to the provider."""
    _ = translator(request)
    session = current_session(request)
    if session is None:
        return RedirectResponse(SIGNED_OUT_HERE, 303)
    # The frame's account menu sends `pk_csrf`, older forms `csrf_token`.
    if not csrf_ok(request, session, pk_csrf or csrf_token):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    oidc: OIDCClient = request.app.state.oidc
    page, failed = SIGNED_OUT, None
    try:
        await oidc.end_session(session.refresh_token)
    except OIDCError as exc:
        # An unreachable provider must not keep the person signed in here.
        page, failed = SIGNED_OUT_HERE, "provider_sign_out_failed"
        log.warning("could not end the provider session: %s", exc)
    request.app.state.sessions.drop(session.id)
    request.app.state.modules.keeper.forget(session.sub)
    audit: AuditLog = request.app.state.audit
    audit.operation(
        operation="logout",
        effect="delete",
        result="allowed" if failed is None else "error",
        sub=session.sub,
        role="server",
        error_code=failed,
    )
    response = RedirectResponse(page, 303)
    response.headers["Clear-Site-Data"] = CLEAR_ON_SIGN_OUT
    expire_cookie(response, COOKIE, "/", secure=request.app.state.settings.secure_cookies)
    return response


@router.get("/signed-out")
async def signed_out() -> Response:
    # One address for the page after signing out in every module (MF-03).
    return RedirectResponse(SIGNED_OUT, 308)


def _backchannel_refused(audit: AuditLog, error: LogoutTokenError | None) -> Response:
    if error is not None and error.sub is not None:
        audit.operation(
            operation="backchannel_logout",
            effect="delete",
            result="denied",
            sub=error.sub,
            role="server",
            error_code=error.reason,
        )
    else:
        # No verified person to name in an audit row; the reason word only.
        log.warning("back-channel sign-out refused: %s", error.reason if error else "request")
    return JSONResponse({"error": "invalid_request"}, 400)


@router.post("/backchannel-logout", include_in_schema=False)
async def backchannel_logout(request: Request) -> Response:
    """The provider ends a session (OpenID Connect Back-Channel Logout 1.0, 2.5 to 2.8).

    The request carries no cookie and comes from the provider, not a browser; the
    logout token is its only proof. Every session of the named provider session (or,
    with `sub` alone, of the person) ends, and the person's module tokens are dropped.
    """
    audit: AuditLog = request.app.state.audit
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    length = request.headers.get("content-length", "")
    if content_type != "application/x-www-form-urlencoded" or (
        not length.isdigit() or int(length) > MAX_BACKCHANNEL_BODY
    ):
        return _backchannel_refused(audit, None)
    form = await request.form(max_files=0, max_fields=1)
    token = form.get("logout_token")
    if list(form.keys()) != ["logout_token"] or not isinstance(token, str) or not token:
        return _backchannel_refused(audit, None)
    oidc: OIDCClient = request.app.state.oidc
    try:
        ending = await oidc.logout_request(token)
    except LogoutTokenError as exc:
        return _backchannel_refused(audit, exc)
    sessions: SessionStore = request.app.state.sessions
    ended = sessions.end(sub=ending.sub, provider_sid=ending.sid)
    subs = {s.sub for s in ended} | ({ending.sub} if ending.sub else set())
    for sub in sorted(subs):
        request.app.state.modules.keeper.forget(sub)
        audit.operation(
            operation="backchannel_logout",
            effect="delete",
            result="allowed",
            sub=sub,
            role="server",
            count=sum(1 for s in ended if s.sub == sub),
        )
    if not subs:
        log.info("back-channel sign-out for a provider session without a session here")
    return Response(status_code=200)
