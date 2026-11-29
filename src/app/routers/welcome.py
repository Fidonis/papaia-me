"""The welcome of the overview: "Weiter", "Überspringen" and "erneut zeigen" (MF-06, MF-07).

The kit's block `pk-welcome` sends plain forms (`pk_csrf`), so the welcome works
without a script. "Weiter" leads to the next step through `/?welcome=<n>`;
the last "Weiter" and "Überspringen" record in `prefs` that the person has seen
it, in `welcome_seen` under the area's key `me` (RE-44), with the person's token
and one `papaia.audit/1` row naming no value. The area keeps nothing: whether
the welcome is shown is read from `prefs` on each overview. The help page
starts it again through `/?welcome=1` without changing the record.
"""

from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.correlation import new_correlation_id

from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core.prefs import PrefsClient
from app.routers.groups import record
from app.routers.pages import WELCOME_PARAM, WELCOME_STEPS
from app.web import error_page, require_session, translator

router = APIRouter()

OPERATION = "welcome"
CSRF_FIELD = "pk_csrf"
STEP = "step"
FIELD_MAX = 256


async def _form(
    request: Request, names: frozenset[str]
) -> tuple[Session, dict[str, str]] | Response:
    """The session and the form when it holds exactly `names`, each once, and a valid token."""
    session = require_session(request)
    _ = translator(request)
    form = await request.form()
    values: dict[str, str] = {}
    for key, value in form.multi_items():
        if key in values or not isinstance(value, str) or len(value) > FIELD_MAX:
            return error_page(request, 400, _("Error"), _("The request failed."))
        values[key] = value
    if not csrf_ok(request, session, values.get(CSRF_FIELD)):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if set(values) != names:
        return error_page(request, 400, _("Error"), _("The request failed."))
    return session, values


async def _seen(request: Request, session: Session) -> Response:
    """Record the welcome as seen in `prefs`, then back to the overview."""
    client: PrefsClient = request.app.state.platform_prefs
    cid = new_correlation_id()
    answer = await client.read(session, cid)
    if answer.platform is not None:
        answer = await client.write_welcome_seen(
            session, dt.datetime.now(dt.UTC), answer.platform.etag, cid
        )
    if answer.platform is None:
        record(request, session, cid, operation=OPERATION, result="error", error_code=answer.status)
        _ = translator(request)
        return error_page(
            request,
            503,
            _("Not saved"),
            _("The setting could not be saved. Please try again later."),
        )
    record(request, session, cid, operation=OPERATION, result="allowed")
    return RedirectResponse("/", 303)


@router.post("/welcome/next", include_in_schema=False)
async def welcome_next(request: Request) -> Response:
    checked = await _form(request, frozenset({CSRF_FIELD, STEP}))
    if isinstance(checked, Response):
        return checked
    session, values = checked
    steps = [str(n) for n in range(1, len(WELCOME_STEPS) + 1)]
    if values[STEP] not in steps:
        _ = translator(request)
        return error_page(request, 400, _("Error"), _("The request failed."))
    step = int(values[STEP])
    if step < len(WELCOME_STEPS):
        return RedirectResponse(f"/?{WELCOME_PARAM}={step + 1}", 303)
    return await _seen(request, session)


@router.post("/welcome/skip", include_in_schema=False)
async def welcome_skip(request: Request) -> Response:
    checked = await _form(request, frozenset({CSRF_FIELD}))
    if isinstance(checked, Response):
        return checked
    return await _seen(request, checked[0])


@router.post("/help/welcome", include_in_schema=False)
async def welcome_again(request: Request) -> Response:
    checked = await _form(request, frozenset({CSRF_FIELD}))
    if isinstance(checked, Response):
        return checked
    return RedirectResponse(f"/?{WELCOME_PARAM}=1", 303)
