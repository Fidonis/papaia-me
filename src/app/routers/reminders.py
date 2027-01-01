"""'Erinnerungen': list, change, cancel and create reminders (MF-15; ME-06, ME-48, ASS-47).

`/reminders` shows the reminders of the collection with role `reminders` in the
three groups of the display table of states (d&a 2.7); `/reminders/{id}` puts
one first with the focus on it and, with `?edit=1`, as a form; `/reminders/new`
creates one from a plain form without any language model. A foreign or deleted
reminder answers alike: "Diese Erinnerung gibt es nicht mehr." with 404 (ME-32).

Every write is sent with the version the page was built from (`If-Match`) and
an `Idempotency-Key`; the module checks every call itself with the person's
token, the page only offers what the table and the module allow on each
reminder. Cancelling asks first (pattern 4) and names every future date of a
repeating reminder. Every write leaves one `papaia.audit/1` row with the
correlation id, never the text.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.config import Settings
from app.core import reminder_states, reminders, states
from app.core.clock import wall_clock
from app.core.modules import ETAG, ITEM_ID, Item, ItemsPage, ModuleClient, WriteResult
from app.core.registry import Group, Module, Registry
from app.core.reminders import Draft, Reminder
from app.core.text import pick
from app.routers.pages import WRITE_STATUS, offer_undo
from app.web import error_page, lang_of, not_found_page, render, require_session, translator

log = logging.getLogger(__name__)
router = APIRouter()

PAGE = "/reminders"
NEW = "/reminders/new"
NO_STORE = {"Cache-Control": "no-store"}
FORM_FIELDS = frozenset(
    {
        "csrf_token",
        "text",
        "when",
        "date",
        "time",
        "repeat",
        "weekdays",
        "month_day",
        "_idempotency",
    }
)
NEW_FIELDS = FORM_FIELDS | {"_step"}
EDIT_FIELDS = FORM_FIELDS | {"_etag"}
CANCEL_FIELDS = frozenset({"csrf_token", "_confirmed", "_etag"})
ACT_FIELDS = frozenset({"csrf_token", "_etag"})
FIELD_MAX = 300
# Final operations of this page and their dialog (MF-10, ui/write-actions.yaml).
CONFIRM = {"end": "muster_4"}
# The direct card actions after delivery or cancellation (d&a 2.7).
DIRECT = ("done", "snooze", "restore")


def _client(request: Request) -> ModuleClient:
    client: ModuleClient = request.app.state.modules
    return client


def _source(request: Request, session: Session) -> tuple[Module, Group] | None:
    registry: Registry = request.app.state.registry.get()
    return reminders.source(registry, session.hidden_modules)


def _no_store(response: Response) -> Response:
    # The reminders are content of the person (contract `content: true`).
    response.headers.update(NO_STORE)
    return response


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def _form(
    request: Request, session: Session, fields: frozenset[str]
) -> dict[str, list[str]] | Response:
    """The form's fields within their bounds, only `weekdays` more than once; 403
    without the form token, 400 for anything the form does not have."""
    _ = translator(request)
    form = await request.form(max_files=0, max_fields=len(fields) + 12)
    values: dict[str, list[str]] = {}
    for k, v in form.multi_items():
        if not isinstance(v, str):
            return error_page(request, 400, _("Error"), _("The request failed."))
        values.setdefault(k, []).append(v)
    token = values.get("csrf_token", [""])
    if len(token) != 1 or not csrf_ok(request, session, token[0]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    days = values.get("weekdays", [])
    if (
        set(values) - fields
        or any(len(v) > 1 for k, v in values.items() if k != "weekdays")
        or any(len(x) > reminders.TEXT_MAX * 2 for v in values.values() for x in v)
        or values.get("when", ["custom"])[0] not in reminders.QUICK
        or values.get("repeat", ["none"])[0] not in reminders.FORMS
        or len(set(days)) != len(days)
        or not set(days) <= set(reminders.DAYS)
    ):
        return error_page(request, 400, _("Error"), _("The request failed."))
    return values


def _idempotency(module: Module, raw: list[str] | None) -> str | None:
    """The form's own key where it is a canonical UUID; else the client makes one."""
    value = raw[0] if raw else ""
    try:
        return value if str(uuid.UUID(value)) == value and module.api >= 2 else None  # noqa: PLR2004
    except ValueError:
        return None


# -- reading --------------------------------------------------------------------------


async def _all(
    request: Request, session: Session, module: Module, group: Group
) -> tuple[list[Reminder], ItemsPage]:
    """Every reminder of the person, page by page; the last page answer with them."""
    token: str | None = None
    found: list[Reminder] = []
    page = ItemsPage("ok")
    for _ in range(reminders.MAX_PAGES):
        page = await _client(request).items_page(
            session, module, group, limit=reminders.PAGE_SIZE, page_token=token
        )
        if page.status != "ok":
            return [], page
        found += reminders.parse_all(page.items, group)
        token = page.next_page_token
        if token is None:
            break
    return found, page


def _moment_line(sentence: str, at: object, tz: object, lang: str) -> reminders.Line | None:
    if not isinstance(at, str) or not isinstance(tz, str):
        return None
    try:
        when = dt.datetime.fromisoformat(at)
    except ValueError:
        return None
    m = reminders.moment(when, tz, lang)
    before, _, after = (sentence % {"when": "\x00"}).partition("\x00")
    return reminders.Line(before, m, after)


def _outcome(request: Request, session: Session, lang: str) -> dict[str, Any] | None:
    """What the last write of this page left: the new time with undo, or a sentence."""
    _ = translator(request)
    flash = session.flash.pop(PAGE, None)
    if not isinstance(flash, Mapping):
        return None
    kind = flash.get("kind")
    sentences = {
        "created": _("Created. It comes on %(when)s."),
        "changed": _("Changed. It now comes on %(when)s."),
        "snoozed": _("It comes again on %(when)s."),
    }
    texts = {
        "cancelled": _("Cancelled."),
        "done": _("Marked as done."),
        "restored": _("Restored. It is planned again."),
    }
    line = None
    if kind in sentences:
        line = _moment_line(sentences[str(kind)], flash.get("at"), flash.get("tz"), lang)
    elif kind in texts:
        line = reminders.Line(texts[str(kind)])
    if line is None:
        return None
    token = flash.get("undo_token")
    offered = session.undo_tokens.get(token) if isinstance(token, str) else None
    undo = None
    if offered is not None and states.within_window(offered[2]):
        undo = {"token": token, "module": offered[0], "label": states.pattern(lang, "undo")}
    return {"line": line, "undo": undo}


def _card(
    r: Reminder, group: Group, module_title: str, lang: str, _: Callable[[str], str]
) -> dict[str, Any]:
    if not r.known:
        # A state outside the table: shown as planned, logged without content (MF-15).
        log.info("me.unknown_state module=%s", module_title)
    actions = [a for a in ("change", "cancel", *DIRECT) if r.offers(a)]
    return {
        "r": r,
        "lines": reminders.card_lines(r, group, module_title, lang, _),
        "warning": r.row.warning,
        "actions": actions,
        "renew_delegation": "renew_delegation" in r.row.actions,
    }


def _page(  # noqa: PLR0913
    request: Request,
    session: Session,
    *,
    status_code: int = 200,
    source: tuple[Module, Group] | None,
    listed: list[Reminder] | None = None,
    first: str = "",
    edit: Draft | None = None,
    form_etag: str = "",
    notice: states.Notice | None = None,
    gone: bool = False,
) -> Response:
    lang = lang_of(request, session)
    _ = translator(request)
    module, group = source if source else (None, None)
    module_title = pick(module.title, lang) if module else ""
    by_group: dict[str, list[dict[str, Any]]] = {g: [] for g in reminder_states.GROUPS}
    for r in listed or []:
        if group is not None:
            by_group[r.row.group].append(_card(r, group, module_title, lang, _))
    if first:
        for cards in by_group.values():
            cards.sort(key=lambda c: c["r"].id != first)
    focus_group = next(
        (g for g, cards in by_group.items() if any(c["r"].id == first for c in cards)), ""
    )
    response = render(
        request,
        "reminders.html",
        session,
        status_code,
        source=source is not None,
        gone=gone,
        module_title=module_title,
        hint=pick(group.empty_hint, lang) if group else "",
        groups=by_group,
        loaded=listed is not None,
        empty=listed is not None and not listed,
        can_create=bool(group and "create" in group.operations),
        first=first,
        focus_group=focus_group,
        edit=edit,
        errors=_error_texts(edit, group, _) if edit else {},
        form_etag=form_etag,
        idempotency_key=str(uuid.uuid4()),
        text_max=reminders.text_max(group) if group else reminders.TEXT_MAX,
        days=_day_names(_),
        quick=_quick(_),
        notice=notice,
        outcome=_outcome(request, session, lang) if notice is None and not gone else None,
        cancel_label=states.pattern(lang, "cancel"),
        undo_ms=states.UNDO_WINDOW_MS,
    )
    return _no_store(response)


def _quick(_: Callable[[str], str]) -> list[tuple[str, str]]:
    labels = (
        _("At the date and time below"),
        _("In 1 hour"),
        _("Tomorrow 9:00"),
        _("Next Monday 9:00"),
    )
    return list(zip(reminders.QUICK, labels, strict=True))


def _day_names(_: Callable[[str], str]) -> list[tuple[str, str]]:
    names = (
        _("Monday"),
        _("Tuesday"),
        _("Wednesday"),
        _("Thursday"),
        _("Friday"),
        _("Saturday"),
        _("Sunday"),
    )
    return list(zip(reminders.DAYS, names, strict=True))


def _error_texts(d: Draft, group: Group | None, _: Callable[[str], str]) -> dict[str, str]:
    limit = reminders.text_max(group) if group else reminders.TEXT_MAX
    days = reminders.max_days(group) if group else reminders.MAX_DAYS
    texts = {
        ("text", "required"): _("Please enter what the assistant should remind you of."),
        ("text", "too_long"): _("At most %(max)s characters.") % {"max": limit},
        ("text", "control"): _("Please use plain text without control characters."),
        ("due", "required"): _("Please choose a time."),
        ("due", "invalid"): _("Please choose a time."),
        ("due", "past"): _("Please choose a time in the future."),
        ("due", "too_far"): _("Please choose a time within the next %(days)s days.")
        % {"days": days},
        ("repeat", "weekdays"): _("Please choose at least one weekday."),
        ("repeat", "month_day"): _("Please choose a day from 1 to 31."),
        ("", "refused"): _("The assistant refused this reminder. Nothing was saved."),
    }
    return {k: texts.get((k, v), texts[("", "refused")]) for k, v in d.errors.items()}


def _gone(request: Request, session: Session, source: tuple[Module, Group] | None) -> Response:
    """The same answer for a foreign, a deleted and a malformed address (ME-32)."""
    return _page(request, session, status_code=404, source=source, gone=True)


@router.get(PAGE)
async def reminders_page(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    if set(request.query_params) - {"from"}:
        return error_page(request, 400, _("Error"), _("The request failed."))
    source = _source(request, session)
    if source is None:
        return _page(request, session, source=None)
    return await _list(request, session, source)


async def _list(  # noqa: PLR0913
    request: Request,
    session: Session,
    source: tuple[Module, Group],
    *,
    status_code: int = 200,
    first: str = "",
    edit: Draft | None = None,
    form_etag: str = "",
    notice: states.Notice | None = None,
) -> Response:
    module, group = source
    listed, page = await _all(request, session, module, group)
    if page.status == "forbidden":
        session.hidden_modules.add(module.module)
        return not_found_page(request)
    if page.status != "ok":
        lang = lang_of(request, session)
        notice = notice or states.stopped(lang, pick(module.title, lang), writing=False)
        return _page(request, session, status_code=503, source=source, notice=notice)
    return _page(
        request,
        session,
        status_code=status_code,
        source=source,
        listed=listed,
        first=first,
        edit=edit,
        form_etag=form_etag,
        notice=notice,
    )


async def _one(
    request: Request, session: Session, reminder_id: str
) -> tuple[Module, Group, Reminder] | Response:
    """The person's reminder by its address, or the 'no longer there' page alike."""
    source = _source(request, session)
    if source is None:
        return not_found_page(request)
    if not ITEM_ID.match(reminder_id) or reminder_id in (".", ".."):
        return _gone(request, session, source)
    module, group = source
    listed, page = await _all(request, session, module, group)
    if page.status == "forbidden":
        session.hidden_modules.add(module.module)
        return not_found_page(request)
    if page.status != "ok":
        lang = lang_of(request, session)
        notice = states.stopped(lang, pick(module.title, lang), writing=False)
        return _page(request, session, status_code=503, source=source, notice=notice)
    found = next((r for r in listed if r.id == reminder_id), None)
    if found is None:
        return _gone(request, session, source)
    return module, group, found


# -- creating (registered before the reminder routes) ----------------------------------


def _new_page(
    request: Request,
    session: Session,
    group: Group,
    draft: Draft,
    *,
    status_code: int = 200,
    sentence: reminders.Line | None = None,
    notice: states.Notice | None = None,
) -> Response:
    _ = translator(request)
    lang = lang_of(request, session)
    response = render(
        request,
        "reminder_new.html",
        session,
        status_code,
        edit=draft,
        errors=_error_texts(draft, group, _),
        sentence=sentence,
        idempotency_key=str(uuid.uuid4()),
        text_max=reminders.text_max(group),
        days=_day_names(_),
        quick=_quick(_),
        notice=notice,
        cancel_label=states.pattern(lang, "cancel"),
    )
    return _no_store(response)


def _creatable(request: Request, session: Session) -> tuple[Module, Group] | None:
    source = _source(request, session)
    if source is None or "create" not in source[1].operations:
        return None
    return source


def _zone(request: Request) -> str:
    settings: Settings = request.app.state.settings
    return settings.default_time_zone


@router.get(NEW)
async def new_page(request: Request) -> Response:
    session = require_session(request)
    source = _creatable(request, session)
    if source is None:
        return not_found_page(request)
    return _new_page(request, session, source[1], Draft(when="custom"))


@router.post(NEW)
async def create(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    values = await _form(request, session, NEW_FIELDS)
    if isinstance(values, Response):
        return values
    step = values.get("_step", ["save"])[0]
    source = _creatable(request, session)
    if source is None or step not in ("check", "save"):
        return (
            not_found_page(request)
            if source is None
            else error_page(request, 400, _("Error"), _("The request failed."))
        )
    module, group = source
    tz = _zone(request)
    draft = reminders.check(
        values, now=_now(), tz=tz, limit=reminders.text_max(group), days=reminders.max_days(group)
    )
    if draft.errors:
        return _new_page(request, session, group, draft, status_code=422)
    sentence = reminders.sentence_line(
        _("That is %(when)s."), reminders.moment(draft.at, tz, lang) if draft.at else None
    )
    if step == "check":
        # Nothing is sent: the person sees the weekday before saving (EW-02).
        return _new_page(request, session, group, draft, sentence=sentence)
    result = await _client(request).create_item(
        session,
        module,
        group,
        {"text": draft.text, "due": draft.due(tz), "repeat": draft.repetition()},
        fields=tuple(f for f in group.fields if f.key in ("text", "due", "repeat")),
        idempotency_key=_idempotency(module, values.get("_idempotency")),
    )
    if result.status == "ok":
        created = _created_id(result)
        token = offer_undo(session, module.module, f"{module.module}/{group.id}", result.undo_token)
        session.flash[PAGE] = {
            "kind": "created",
            "at": draft.at.isoformat() if draft.at else "",
            "tz": tz,
            "undo_token": token,
        }
        return RedirectResponse(f"{PAGE}/{created}" if created else PAGE, 303)
    if result.status == "forbidden":
        return not_found_page(request)
    notice = _write_notice(result, module, lang, _)
    if result.status == "invalid":
        draft.errors = _module_errors(result)
        return _new_page(request, session, group, draft, status_code=422)
    status = WRITE_STATUS.get(result.status, 409 if result.status == "not_now" else 502)
    return _new_page(request, session, group, draft, status_code=status, notice=notice)


def _created_id(result: WriteResult) -> str | None:
    rid = result.item.get("id") if result.item is not None else None
    return rid if isinstance(rid, str) and ITEM_ID.match(rid) else None


def _module_errors(result: WriteResult) -> dict[str, str]:
    """A refusal of the module per field, in the page's codes."""
    out: dict[str, str] = {}
    for key, code in result.errors.items():
        if key == "text" and code in ("required", "too_long"):
            out["text"] = code
        elif key == "due" and code in ("invalid_datetime", "required"):
            out["due"] = "past" if code == "invalid_datetime" else "required"
        else:
            out[""] = "refused"
    return out or {"": "refused"}


def _write_notice(
    result: WriteResult, module: Module, lang: str, _: Callable[[str], str]
) -> states.Notice:
    title = pick(module.title, lang)
    if result.status == "stale":
        return states.Notice(
            "warning",
            _("This reminder was changed elsewhere in the meantime."),
            _("Nothing was saved."),
            _("Check the reminder and try again."),
            result.correlation_id,
        )
    if result.status == "not_now":
        return states.Notice(
            "warning",
            _("This is no longer possible for this reminder. Nothing was saved."),
            "",
            "",
            result.correlation_id,
        )
    return states.for_write(result, lang, title, _) or states.stopped(
        lang, title, writing=True, correlation_id=result.correlation_id
    )


# -- one reminder: view, change ---------------------------------------------------------


@router.get(PAGE + "/{reminder_id}")
async def reminder_page(request: Request, reminder_id: str) -> Response:
    session = require_session(request)
    params = request.query_params
    edit = params.get("edit", "")
    if set(params) - {"edit", "from"} or (edit and edit != "1"):
        return _gone(request, session, _source(request, session))
    found = await _one(request, session, reminder_id)
    if isinstance(found, Response):
        return found
    module, group, r = found
    if edit and not r.offers("change"):
        return _gone(request, session, (module, group))
    return await _list(
        request,
        session,
        (module, group),
        first=r.id,
        edit=reminders.draft_of(r) if edit else None,
        form_etag=r.etag or "",
    )


@router.post(PAGE + "/{reminder_id}")
async def reminder_change(request: Request, reminder_id: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    values = await _form(request, session, EDIT_FIELDS)
    if isinstance(values, Response):
        return values
    found = await _one(request, session, reminder_id)
    if isinstance(found, Response):
        return found
    module, group, r = found
    if not r.offers("change"):
        return _gone(request, session, (module, group))
    seen = values.get("_etag", [""])[0]
    if not ETAG.fullmatch(seen):
        return error_page(request, 400, _("Error"), _("The request failed."))
    draft = reminders.check(
        values, now=_now(), tz=r.tz, limit=reminders.text_max(group), days=reminders.max_days(group)
    )
    source = (module, group)
    if draft.errors:
        return await _list(
            request, session, source, status_code=422, first=r.id, edit=draft, form_etag=seen
        )
    result = await _client(request).operate_item(
        session,
        module,
        group,
        Item(r.id, "active", {}, seen),
        operation="update",
        values={"text": draft.text, "due": draft.due(r.tz), "repeat": draft.repetition()},
        fields=tuple(f for f in group.fields if f.key in ("text", "due", "repeat")),
        idempotency_key=_idempotency(module, values.get("_idempotency")),
    )
    if result.status == "ok":
        token = offer_undo(session, module.module, f"{module.module}/{group.id}", result.undo_token)
        session.flash[PAGE] = {
            "kind": "changed",
            "at": draft.at.isoformat() if draft.at else "",
            "tz": r.tz,
            "undo_token": token,
        }
        return RedirectResponse(f"{PAGE}/{r.id}", 303)
    if result.status == "forbidden":
        return not_found_page(request)
    if result.status == "invalid":
        draft.errors = _module_errors(result)
        return await _list(
            request, session, source, status_code=422, first=r.id, edit=draft, form_etag=seen
        )
    status = 409 if result.status in ("stale", "not_now") else WRITE_STATUS.get(result.status, 502)
    # After a conflict the person sees what is stored now.
    return await _list(
        request,
        session,
        source,
        status_code=status,
        first=r.id,
        notice=_write_notice(result, module, lang, _),
    )


# -- cancelling ------------------------------------------------------------------------


@router.get(PAGE + "/{reminder_id}/cancel")
async def cancel_confirm(request: Request, reminder_id: str) -> Response:
    """Pattern 4 as its own page: the reminder named, every future date for a repeating one."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    found = await _one(request, session, reminder_id)
    if isinstance(found, Response):
        return found
    module, group, r = found
    if not r.offers("cancel"):
        return _gone(request, session, (module, group))
    sentence = _("“%(reminder)s” will be called off.") % {"reminder": r.name}
    if r.repeats:
        sentence += " " + _("All future dates will be called off.")
    else:
        sentence += " " + _("You can restore it afterwards.")
    response = render(
        request,
        "confirm.html",
        session,
        title=_("Call off reminder?"),
        final=CONFIRM["end"],
        integration=pick(module.title, lang),
        function=_("Call off reminder"),
        object=r.name,
        sentence=sentence,
        action=f"{PAGE}/{r.id}/cancel",
        hidden={"_etag": r.etag} if r.etag else {},
        back=f"{PAGE}/{r.id}",
        labels={
            "integration": states.pattern(lang, "confirm_integration"),
            "function": states.pattern(lang, "confirm_function"),
            "object": states.pattern(lang, "confirm_object"),
            "cancel": states.pattern(lang, "cancel"),
            "submit": _("Call off"),
        },
    )
    return _no_store(response)


async def _operate(  # noqa: PLR0913
    request: Request,
    session: Session,
    module: Module,
    group: Group,
    r: Reminder,
    *,
    action: str,
    etag: str | None,
) -> Response:
    _ = translator(request)
    lang = lang_of(request, session)
    result = await _client(request).operate_item(
        session,
        module,
        group,
        Item(r.id, "active", {}, etag),
        operation=reminder_states.OPERATION[action],
        values={},
    )
    if result.status == "ok":
        kind = {"cancel": "cancelled", "done": "done", "snooze": "snoozed", "restore": "restored"}
        flash: dict[str, Any] = {"kind": kind[action]}
        changed = result.item.get("fields") if result.item is not None else None
        if action == "snooze" and isinstance(changed, Mapping):
            due = wall_clock(changed.get("due"))
            if due is not None:
                flash.update(at=due[0].isoformat(), tz=due[1])
        session.flash[PAGE] = flash
        return RedirectResponse(PAGE if action == "cancel" else f"{PAGE}/{r.id}", 303)
    if result.status == "forbidden":
        return not_found_page(request)
    status = 409 if result.status in ("stale", "not_now") else WRITE_STATUS.get(result.status, 502)
    return await _list(
        request,
        session,
        (module, group),
        status_code=status,
        first=r.id,
        notice=_write_notice(result, module, lang, _),
    )


@router.post(PAGE + "/{reminder_id}/cancel")
async def cancel(request: Request, reminder_id: str) -> Response:
    session = require_session(request)
    values = await _form(request, session, CANCEL_FIELDS)
    if isinstance(values, Response):
        return values
    found = await _one(request, session, reminder_id)
    if isinstance(found, Response):
        return found
    module, group, r = found
    if not r.offers("cancel"):
        return _gone(request, session, (module, group))
    if values.get("_confirmed", [""])[0] != "yes":
        # Nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(f"{PAGE}/{r.id}/cancel", 303)
    seen = values.get("_etag", [""])[0]
    if r.etag is not None and not ETAG.fullmatch(seen):
        _ = translator(request)
        return error_page(request, 400, _("Error"), _("The request failed."))
    # The version the dialog named, not the one just read: a change in between is a conflict.
    # A reminder without a version names none; the module refuses a step without one.
    etag = seen if r.etag is not None else None
    return await _operate(request, session, module, group, r, action="cancel", etag=etag)


async def _direct(request: Request, reminder_id: str, action: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    values = await _form(request, session, ACT_FIELDS)
    if isinstance(values, Response):
        return values
    found = await _one(request, session, reminder_id)
    if isinstance(found, Response):
        return found
    module, group, r = found
    if not r.offers(action):
        return _gone(request, session, (module, group))
    seen = values.get("_etag", [""])[0]
    if not ETAG.fullmatch(seen):
        return error_page(request, 400, _("Error"), _("The request failed."))
    return await _operate(request, session, module, group, r, action=action, etag=seen)


@router.post(PAGE + "/{reminder_id}/done")
async def done(request: Request, reminder_id: str) -> Response:
    return await _direct(request, reminder_id, "done")


@router.post(PAGE + "/{reminder_id}/snooze")
async def snooze(request: Request, reminder_id: str) -> Response:
    return await _direct(request, reminder_id, "snooze")


@router.post(PAGE + "/{reminder_id}/restore")
async def restore(request: Request, reminder_id: str) -> Response:
    return await _direct(request, reminder_id, "restore")
