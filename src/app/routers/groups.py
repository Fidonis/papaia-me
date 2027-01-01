"""Settings pages by owner: `/groups/platform` (MF-13) and `/groups/{module_id}` (MF-11).

`/groups/platform` holds the person's language, appearance and time zone. They
live in the core service `prefs`, read and written with the person's token, so
the same values reach every surface: after a save the area sets the frame
cookie `pk_ui = <appearance>.<locale>.<etag>`, and another surface takes the
new values over on its next page without a new sign-in (PLT-28, UXB-P01).
A save sends the etag the form was built from; a change in between is a
conflict (ME-02-A2). Values outside the closed sets of `prefs` are refused
before any call and named by their field (ME-02-A3). "Auf Standard zurück" and
"Rückgängig" work as on every group page (ME-02-A4, MF-21). Each write attempt
leaves one `papaia.audit/1` row with the correlation id, never a value.

`/groups/{module_id}` shows the groups a module declared for this page below one
another, with their forms and entries; groups with a role have their own pages
(MF-11).
"""

from __future__ import annotations

import datetime as dt
import re
import zoneinfo
from functools import cache
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.correlation import new_correlation_id

from app.audit import AuditLog, Result
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.config import Settings
from app.core import states
from app.core.modules import GroupView
from app.core.own_surface import is_grant
from app.core.prefs import (
    ETAG,
    FIELDS,
    NO_ACCESS_CODE,
    Answer,
    Platform,
    PrefsClient,
    valid_value,
)
from app.core.states import Notice
from app.core.text import pick
from app.routers.pages import (
    MODULE_PAGE,
    chosen_again,
    client_of,
    form_of,
    group_context,
    outcome_of,
    registry_of,
    remember,
)
from app.web import (
    contact_name,
    error_page,
    keep_from,
    lang_of,
    not_found_page,
    render,
    require_session,
    set_ui_frame_cookie,
    time_zone_of,
    translator,
)

router = APIRouter()

PAGE = "/groups/platform"
# Key of the page in the session's undo, flash and draft stores; module groups
# are keyed `<module>/<group>`, so no group can take it.
KEY = "platform"
CATALOG_ID = "prefs"
ACTIONS = frozenset({"save", "reset", "undo"})
FORM_FIELDS = frozenset({"csrf_token", "_etag", "_action", *FIELDS})
LOCALE_CHOICES = ("browser", "de", "en")
APPEARANCE_CHOICES = ("light", "dark", "system")
# What a cookie value carries unquoted; an etag outside it leaves the cookie as it is.
_COOKIE_SAFE = re.compile(r"[A-Za-z0-9._~-]+")


def _prefs(request: Request) -> PrefsClient:
    client: PrefsClient = request.app.state.platform_prefs
    return client


def defaults(settings: Settings) -> dict[str, str]:
    """The declared defaults: the browser's language, the system's appearance and the
    installation's time zone (modul-me MF-12 table)."""
    return {"locale": "browser", "appearance": "system", "time_zone": settings.default_time_zone}


@cache
def time_zones() -> tuple[str, ...]:
    """The IANA zones offered: regions and UTC, without the legacy aliases."""
    regions = (
        "Africa/",
        "America/",
        "Antarctica/",
        "Asia/",
        "Atlantic/",
        "Australia/",
        "Europe/",
        "Indian/",
        "Pacific/",
    )
    return ("UTC", *sorted(z for z in zoneinfo.available_timezones() if z.startswith(regions)))


def set_ui_cookie(request: Request, response: Response, platform: Platform) -> None:
    """The frame cookie other surfaces compare on their next page (kit theme-sync).

    A session cookie that scripts may read: it carries the two display values and
    the etag of the record, nothing else of the person."""
    if not _COOKIE_SAFE.fullmatch(platform.etag):
        return
    set_ui_frame_cookie(request, response, platform.cookie)


def record(
    request: Request,
    session: Session,
    correlation_id: str,
    *,
    operation: str,
    result: Result,
    error_code: str | None = None,
) -> None:
    """One audit row for one write attempt in `prefs`; names no value."""
    audit: AuditLog = request.app.state.audit
    audit.operation(
        operation=operation,
        effect="write",
        result=result,
        sub=session.sub,
        role="server",
        correlation_id=correlation_id,
        error_code=error_code,
        catalog_id=CATALOG_ID,
    )


def _attempt(
    request: Request,
    session: Session,
    correlation_id: str,
    result: Result,
    error_code: str | None = None,
) -> None:
    """One audit row for one save, reset or undo on `/groups/platform`."""
    record(
        request,
        session,
        correlation_id,
        operation="platform_settings",
        result=result,
        error_code=error_code,
    )


def record_failure(request: Request, session: Session, answer: Answer, *, operation: str) -> None:
    """The audit row of a write `prefs` did not take: refused when the area gets no
    token for it (`exchange_refused`), else an error named by the answer."""
    if answer.status == "no_access":
        record(
            request,
            session,
            answer.correlation_id,
            operation=operation,
            result="denied",
            error_code=NO_ACCESS_CODE,
        )
        return
    record(
        request,
        session,
        answer.correlation_id,
        operation=operation,
        result="error",
        error_code=answer.status,
    )


def not_saved_page(request: Request, session: Session, answer: Answer) -> Response:
    """The page of a frame or welcome form whose value `prefs` did not take."""
    _ = translator(request)
    if answer.status == "no_access":
        lang = lang_of(request, session)
        notice = states.no_access(
            lang,
            _,
            contact_name(request, lang),
            writing=True,
            correlation_id=answer.correlation_id,
        )
        return render(request, "error.html", session, 403, heading=_("Not saved"), notice=notice)
    return error_page(
        request, 503, _("Not saved"), _("The setting could not be saved. Please try again later.")
    )


async def write_one(
    request: Request, session: Session, *, operation: str, name: str, value: str
) -> Answer:
    """One field from the frame's menu (`/_kit/language`, `/_kit/appearance`) into `prefs`.

    Returns the answer; without a stored record the caller shows that nothing
    was saved (`not_saved_page`)."""
    cid = new_correlation_id()
    client = _prefs(request)
    current = await client.read(session, cid)
    answer = current
    if current.platform is not None:
        answer = await client.write(session, {name: value}, current.platform.etag, cid)
    if answer.platform is None:
        record_failure(request, session, answer, operation=operation)
        return answer
    record(request, session, cid, operation=operation, result="allowed")
    answer.platform.apply(session)
    return answer


# -- /groups/platform ---------------------------------------------------------------------


def _fields(
    request: Request,
    shown: dict[str, str],
    errors: dict[str, str],
) -> list[dict[str, Any]]:
    _ = translator(request)
    settings: Settings = request.app.state.settings
    titles = {"locale": _("Language"), "appearance": _("Appearance"), "time_zone": _("Time zone")}
    labels = {
        "locale": {"browser": _("Automatic (language of the browser)"), "de": "Deutsch"}
        | {"en": "English"},
        "appearance": {"light": _("Light"), "dark": _("Dark"), "system": _("As system")},
    }
    choices = {"locale": LOCALE_CHOICES, "appearance": APPEARANCE_CHOICES}
    out = []
    for name in FIELDS:
        default = defaults(settings)[name]
        named = labels.get(name, {})
        rows = [
            {"value": v, "label": named.get(v, v), "checked": shown.get(name) == v}
            for v in choices.get(name, time_zones())
        ]
        out.append(
            {
                "name": name,
                "id": f"platform--{name}",
                "title": titles[name],
                "radios": name in choices,
                "rows": rows,
                "hint": _("Applies to all times in all modules.") if name == "time_zone" else "",
                "default_text": _("Default: %(value)s") % {"value": named.get(default, default)},
                "error": errors.get(name, ""),
            }
        )
    return out


def _page(
    request: Request,
    session: Session,
    answer: Answer,
    *,
    status_code: int = 200,
    typed: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    notice: Notice | None = None,
    outcome: dict[str, Any] | None = None,
) -> Response:
    platform = answer.platform
    if notice is None and platform is None:
        notice = _missing(request, session, answer, writing=False)
    shown = typed if typed is not None else (platform.values() if platform else {})
    fields = _fields(request, shown, errors or {})
    summary = [
        {"href": f"#{f['id']}", "text": f"{f['title']}: {f['error']}"} for f in fields if f["error"]
    ]
    return render(
        request,
        "platform.html",
        session,
        status_code,
        fields=fields,
        writable=platform is not None,
        form_etag=platform.etag if platform else "",
        message=notice,
        outcome=outcome,
        error_summary=summary,
    )


def _missing(request: Request, session: Session, answer: Answer, *, writing: bool) -> Notice:
    """Why the page has no record of `prefs`: no access for the area, or not reached."""
    lang = lang_of(request, session)
    _ = translator(request)
    cid = answer.correlation_id if writing else ""
    if answer.status == "no_access":
        contact = contact_name(request, lang)
        return states.no_access(lang, _, contact, writing=writing, correlation_id=cid)
    return states.stopped(lang, _("Settings service"), writing=writing, correlation_id=cid)


def _failed(request: Request, session: Session, current: Answer, answer: Answer) -> Response:
    """The page after a save `prefs` did not take, with its one audit row."""
    if answer.status == "no_access":
        _attempt(request, session, answer.correlation_id, "denied", NO_ACCESS_CODE)
        notice = _missing(request, session, answer, writing=True)
        return _page(request, session, current, status_code=403, notice=notice)
    result: Result = "denied" if answer.status in ("invalid", "refused") else "error"
    _attempt(request, session, answer.correlation_id, result, answer.status)
    notice = _missing(request, session, answer, writing=True)
    return _page(request, session, current, status_code=503, notice=notice)


def _outcome(request: Request, session: Session, flash: object) -> dict[str, Any] | None:
    if not isinstance(flash, dict):
        return None
    lang = lang_of(request, session)
    kind = flash.get("kind")
    undo = None
    previous = session.undo.get(KEY)
    if kind == "saved" and previous is not None and states.within_window(previous[1]):
        undo = {"action": PAGE, "label": states.pattern(lang, "undo")}
    text = states.pattern(lang, "undone" if kind == "undone" else "saved")
    return {"text": text, "undo": undo, "receipt": None}


@router.get(PAGE)
async def platform_page(request: Request) -> Response:
    session = require_session(request)
    answer = await _prefs(request).read(session, new_correlation_id())
    if answer.platform is not None:
        # A change made in another module shows here from this page on.
        answer.platform.apply(session)
    outcome = _outcome(request, session, session.flash.pop(KEY, None))
    response = _page(request, session, answer, outcome=outcome)
    if answer.platform is not None:
        set_ui_cookie(request, response, answer.platform)
    return response


def _single(form: dict[str, list[str]]) -> dict[str, str] | None:
    """The form as one value per known field; None for anything else."""
    if set(form) - FORM_FIELDS or any(len(values) != 1 for values in form.values()):
        return None
    return {name: values[0] for name, values in form.items()}


def _change(
    request: Request,
    session: Session,
    current: Answer,
    *,
    action: str,
    fields: dict[str, str],
    cid: str,
) -> dict[str, str] | Response:
    """The values an action writes, or the page that says why nothing is written."""
    _ = translator(request)
    lang = lang_of(request, session)
    if action == "undo":
        previous = session.undo.get(KEY)
        if previous is None:
            _attempt(request, session, cid, "denied", "nothing_to_undo")
            notice = Notice("info", _("There is nothing to undo."))
            return _page(request, session, current, status_code=409, notice=notice)
        if not states.within_window(previous[1]):
            # MF-21: past the window the server writes nothing, whatever the page shows.
            session.undo.pop(KEY, None)
            _attempt(request, session, cid, "denied", "undo_expired")
            notice = states.undo_expired(lang, _, cid)
            return _page(request, session, current, status_code=409, notice=notice)
        return dict(previous[0])
    if action == "reset":
        settings: Settings = request.app.state.settings
        return defaults(settings)
    change = {name: fields.get(name, "") for name in FIELDS}
    message = _("Choose one of the offered values.")
    errors = {name: message for name, value in change.items() if not valid_value(name, value)}
    if errors:
        _attempt(request, session, cid, "denied", "invalid_input")
        return _page(request, session, current, status_code=422, typed=change, errors=errors)
    return change


async def _changed(request: Request, session: Session, cid: str) -> Response:
    """Nothing was saved: the record is not the one the person saw, or nobody can tell."""
    _ = translator(request)
    _attempt(request, session, cid, "denied", "conflict")
    fresh = await _prefs(request).read(session, cid)
    notice = Notice(
        "warning",
        _("These settings were changed elsewhere in the meantime."),
        "",
        _("Check the current version below and change it again."),
        cid,
    )
    return _page(request, session, fresh, status_code=409, notice=notice)


@router.post(PAGE)
async def platform_post(request: Request) -> Response:  # noqa: PLR0911
    session = require_session(request)
    _ = translator(request)
    form = form_of(await request.form())
    if not csrf_ok(request, session, (form.get("csrf_token") or [""])[-1]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    cid = new_correlation_id()
    fields = _single(form)
    action = (fields or {}).get("_action", "save")
    if fields is None or action not in ACTIONS:
        _attempt(request, session, cid, "denied", "invalid_input")
        return error_page(request, 400, _("Error"), _("The request failed."))

    client = _prefs(request)
    current = await client.read(session, cid)
    if current.platform is None:
        return _failed(request, session, current, current)
    etag = fields.get("_etag", "")
    if not ETAG.fullmatch(etag):
        return await _changed(request, session, cid)

    change = _change(request, session, current, action=action, fields=fields, cid=cid)
    if isinstance(change, Response):
        return change
    answer = await client.write(session, change, etag, cid)
    if answer.status == "stale":
        return await _changed(request, session, cid)
    if answer.platform is None:
        return _failed(request, session, current, answer)

    _attempt(request, session, cid, "allowed")
    if action == "undo":
        session.undo.pop(KEY, None)
        session.flash[KEY] = {"kind": "undone"}
    else:
        session.undo[KEY] = (current.platform.values(), states.now())
        session.flash[KEY] = {"kind": "saved"}
    answer.platform.apply(session)
    response = RedirectResponse(keep_from(request, PAGE), 303)
    set_ui_cookie(request, response, answer.platform)
    return response


# -- /groups/{module_id} --------------------------------------------------------------------


@router.get("/groups/{module_id}")
async def module_page(request: Request, module_id: str) -> Response:
    session = require_session(request)
    lang = lang_of(request, session)
    _ = translator(request)
    module = registry_of(request).module(module_id)
    if module is None or module.module in session.hidden_modules:
        return not_found_page(request)
    view = await client_of(request).read(session, module, dt.date.today())
    remember(session, view)
    if view.state == "forbidden":
        return not_found_page(request)
    # Groups with a role have pages of their own (MF-11).
    own = [g for g in view.groups if g.group.role is None]
    parts = (
        [_part(request, session, g) for g in own if not _nothing_to_do(g)]
        if view.state == "ok"
        else []
    )
    notice = None
    if view.state in ("unreachable", "invalid"):
        notice = states.stopped(lang, pick(module.title, lang), writing=False)
    here = keep_from(request, f"/groups/{module.module}")
    return render(
        request,
        "module_groups.html",
        session,
        title=pick(module.title, lang),
        parts=parts,
        groups=[
            {"href": f"/m/{module.module}/{g.group.id}", "title": pick(g.group.title, lang)}
            for g in own
        ]
        if view.state != "ok"
        else [],
        # What the module may do in her name stands on the page for all of these.
        grants=any(is_grant(module, g.group) for g in view.groups),
        # Entries can change without the person, for example when something arrives.
        reload=here if any(p["group"].collection for p in parts) else None,
        state_notice=notice,
    )


def _nothing_to_do(gv: GroupView) -> bool:
    """An empty list nobody can add to says nothing here; its own page still exists."""
    return (
        gv.state == "ok"
        and gv.group.collection
        and not gv.items
        and "create" not in gv.group.operations
    )


def _part(request: Request, session: Session, gv: GroupView) -> dict[str, Any]:
    """One group on the page of its module, with what the last step on it left behind."""
    flash = session.flash.pop(gv.key, None)
    notice = ""
    draft = session.drafts.get(gv.key)
    if draft is not None and "form" not in draft:
        del session.drafts[gv.key]
        notice = chosen_again(session, draft, translator(request))
    lang, zone = lang_of(request, session), time_zone_of(request, session)
    outcome = outcome_of(session, gv, flash, lang, translator(request), time_zone=zone)
    return group_context(request, session, gv, notice=notice, outcome=outcome, origin=MODULE_PAGE)
