"""Sign-in, callback, step-up and sign-out (concept 3.3, 3.6).

The code flow runs with PKCE (S256), `state` and `nonce`. What the callback needs
(verifier, nonce, where to return) travels in a sealed cookie of the browser that
started the sign-in (`PendingSeal`), so a callback carried into another browser is
refused and the area keeps no state of sign-ins in progress. After the callback the
browser holds only an opaque session id; the tokens stay on the server.

A step-up counts only with a sign-in made after it was asked for (`auth_time` not
before the start of the step-up) by the same person.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from app.auth.csrf import csrf_ok
from app.auth.oidc import OIDCClient, OIDCError, pkce_pair
from app.auth.session import (
    COOKIE,
    LOGIN_PER_BROWSER,
    LOGIN_TTL,
    PendingLogin,
    PendingSeal,
    SessionStore,
    login_cookie,
)
from app.config import Settings
from app.web import current_session, error_page, login_redirect, render, safe_next, translator

log = logging.getLogger(__name__)
router = APIRouter(prefix="/auth")


def _start(
    request: Request, next_path: str, *, step_up_session: str | None, previous: int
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
        )
    )
    url = oidc.authorize_url(state, challenge, nonce, step_up=step_up_session is not None)
    response = RedirectResponse(url, 302)
    # A browser keeps a few sign-ins in progress (several tabs); older ones go.
    started = seal.started(request.cookies)
    for _created, name in started[: max(0, len(started) - LOGIN_PER_BROWSER + 1)]:
        response.delete_cookie(name, path="/auth")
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
async def login(request: Request, next: str = "/") -> Response:  # noqa: A002
    return _start(request, next, step_up_session=None, previous=0)


@router.get("/step-up")
async def step_up(request: Request, next: str = "/") -> Response:  # noqa: A002
    """A fresh sign-in, asked for when a module answers `step_up_required`."""
    session = current_session(request)
    if session is None:
        return login_redirect(safe_next(next))
    return _start(request, next, step_up_session=session.id, previous=session.auth_time)


@router.get("/callback")
async def callback(  # noqa: PLR0911 - one answer per way a sign-in can fail
    request: Request, code: str = "", state: str = "", error: str = ""
) -> Response:
    _ = translator(request)
    settings: Settings = request.app.state.settings
    sessions: SessionStore = request.app.state.sessions
    oidc: OIDCClient = request.app.state.oidc
    failed = _("The sign-in could not be completed. Please start again.")
    if error:
        # The provider's text is not shown: it is input from the address bar.
        log.info("sign-in ended by the provider")
        return error_page(request, 400, _("Sign-in failed"), failed)
    seal: PendingSeal = request.app.state.pending
    cookie = login_cookie(state) if state else ""
    sealed = request.cookies.get(cookie, "") if cookie else ""
    pending = seal.open(state, sealed) if sealed else None
    if pending is None or not code:
        refused: Response = error_page(request, 400, _("Sign-in failed"), failed)
        if sealed:
            refused.delete_cookie(cookie, path="/auth")
        return refused
    try:
        tokens = await oidc.exchange_code(code, pending.verifier, pending.nonce)
    except OIDCError as exc:
        log.warning("sign-in refused: %s", exc)
        return error_page(request, 400, _("Sign-in failed"), failed)

    claims = tokens.claims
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
        session.refresh_token = tokens.refresh_token
        session.access_token = tokens.access_token
        session.access_expires_at = tokens.access_expires_at
        session.auth_time = auth_time
        session.module_tokens.clear()
        response = RedirectResponse(pending.next, 302)
        response.delete_cookie(cookie, path="/auth")
        return response

    old = request.cookies.get(COOKIE)
    if old:
        sessions.drop(old)
    locale = claims.get("locale")
    session = sessions.create(
        sub=str(claims["sub"]),
        name=str(claims.get("name") or claims.get("preferred_username") or ""),
        auth_time=auth_time,
        refresh_token=tokens.refresh_token,
        access_token=tokens.access_token,
        access_expires_at=tokens.access_expires_at,
        token_locale=locale if isinstance(locale, str) else None,
    )
    response = RedirectResponse(pending.next, 302)
    response.delete_cookie(cookie, path="/auth")
    response.set_cookie(
        COOKIE,
        session.id,
        max_age=settings.session_max_seconds,
        path="/",
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.post("/logout")
async def logout(request: Request, csrf_token: Annotated[str, Form()] = "") -> Response:
    """End the provider's session too, so the next visit asks for the password again."""
    _ = translator(request)
    session = current_session(request)
    if session is None:
        return RedirectResponse("/auth/signed-out", 303)
    if not csrf_ok(request, session, csrf_token):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    oidc: OIDCClient = request.app.state.oidc
    try:
        await oidc.end_session(session.refresh_token)
    except OIDCError as exc:
        # An unreachable provider must not keep the person signed in here.
        log.warning("could not end the provider session: %s", exc)
    request.app.state.sessions.drop(session.id)
    response = RedirectResponse("/auth/signed-out", 303)
    response.delete_cookie(COOKIE, path="/")
    return response


@router.get("/signed-out")
async def signed_out(request: Request) -> Response:
    return render(request, "signed_out.html", None)
