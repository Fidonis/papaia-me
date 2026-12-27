"""'Gedächtnis' while the platform keeps it (core service `papaia-memory`).

`/memory` shows what a model reads about the person, line by line in its order;
`/memory/mine` her own entries, `/memory/proposals` what was noticed in her
conversations and waits for her, `/memory/settings` her switches. The entries of
the company and of teams are in `platform_memory_shared`, the memory of an
add-on at `/memory/assistant` (`routers/memory.py`).

These routes exist only while the core renders the service (`OwnMemoryRoute`);
without it `/memory` is the page of `routers/memory.py` and nothing else.

Every form carries its own `Idempotency-Key` and keeps it when it is shown again,
so a second submission of the same form never writes twice, and `If-Match` is the
version the person saw. A refused form keeps what she typed. The service checks
every call itself; the area only offers what fits.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.auth import fresh
from app.core import memory, states
from app.core import platform_memory as pm
from app.core.modules import PAGE_TOKEN
from app.core.registry import Registry
from app.i18n import ngettext_for
from app.routers import memory as addon
from app.routers.memory import read_form
from app.routers.platform_memory_page import (
    ADDON,
    DECIDE_FIELDS,
    DELETE_ALL,
    FIELD_MAX,
    GONE,
    HOME,
    MINE,
    NEW,
    PROPOSALS,
    SETTINGS,
    UNDO,
    Ctx,
    OwnMemoryRoute,
    Refusal,
    bad_request,
    day,
    deletion_dialog,
    done,
    down,
    draft_of,
    forget_waiting,
    form_key,
    kind_label,
    open_memory,
    plain_notice,
    refusal,
    show,
    step_up,
    tabs,
    typed_errors,
    unsent,
)
from app.web import (
    not_found_page,
)

ENTRY_FIELDS = frozenset({"csrf_token", "text", "kind", "scope", "_etag", "_idempotency"})
CONFIRM_FIELDS = DECIDE_FIELDS | {"_confirmed"}
DELETE_ALL_FIELDS = CONFIRM_FIELDS | {"count", "confirm_count"}
SWITCHES = ("enabled", *(f"on_{v}" for v in pm.VIEWS))
SETTINGS_FIELDS = DECIDE_FIELDS | {"learning", "contribute", "contribute_asked", *SWITCHES}
UNDO_FIELDS = frozenset({"csrf_token", "undo_token"})
COUNT = re.compile(r"^[0-9]{1,9}\Z")
# Final operations of these pages and their dialog (MF-10, ui/write-actions.yaml).
CONFIRM = {
    "own_delete": "muster_5",
    "own_delete_all": "muster_5",
    "own_remove": "muster_5",
}


router = APIRouter(route_class=OwnMemoryRoute)


# -- /memory: what the model knows ------------------------------------------------------


def view_label(view: str, _: Callable[[str], str]) -> str:
    return {"chat": _("Chat"), "work": _("Workplace")}[view]


def scope_label(scope: str, _: Callable[[str], str]) -> str:
    return {
        "all": _("everywhere"),
        "chat": _("only in the chat"),
        "work": _("only at the workplace"),
    }[scope]


def _source_label(line: pm.Line, _: Callable[[str], str]) -> str:
    return {
        "company": _("Company"),
        "team": _("Team %(name)s") % {"name": line.team},
        "person": _("From you"),
        "module": _("From you, only here"),
    }[line.level]


def _lines(rows: tuple[pm.Line, ...], _: Callable[[str], str]) -> list[dict[str, Any]]:
    return [
        {
            "text": r.text,
            "level": r.level,
            "source": _source_label(r, _),
            "kind": kind_label(r.kind, r.level in ("person", "module"), _),
            "binding": r.binding,
        }
        for r in rows
    ]


@router.get(HOME)
async def home(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return await addon.memory_page(request)
    params = request.query_params
    view = params.get("view", pm.VIEWS[0])
    if set(params) - {"view", "from"} or len(params.getlist("view")) > 1 or view not in pm.VIEWS:
        return bad_request(ctx)
    overview, preview = await asyncio.gather(ctx.service.overview(), ctx.service.preview(view))
    if "forbidden" in (overview.status, preview.status):
        ctx.hide()
        return await addon.memory_page(request)
    _ = ctx._
    ok = overview.value is not None and preview.value is not None
    learning = overview.value.learning if overview.value else None
    return show(
        ctx,
        "memory_home.html",
        HOME,
        status_code=200 if ok else 503,
        notice=None if ok else down(ctx),
        tabs=tabs(ctx, HOME, overview.value.proposals if overview.value else None),
        views=[
            {"id": v, "label": view_label(v, _), "href": f"{HOME}?view={v}", "current": v == view}
            for v in pm.VIEWS
        ],
        view=view_label(view, _),
        loaded=ok,
        lines=_lines(preview.value.entries, _) if preview.value else [],
        left_out=_lines(preview.value.left_out, _) if preview.value else [],
        waiting=overview.value.proposals if overview.value else 0,
        own_off=learning is not None and not learning.on(view),
        primary={"label": _("New entry"), "href": NEW} if ok else None,
    )


# -- /memory/mine: her own entries ------------------------------------------------------


def origin_label(ctx: Ctx, item: pm.Item) -> str:
    _, when = ctx._, {"date": day(ctx, item.at)}
    return {
        "me": _("Entered by you on %(date)s"),
        "said": _("Kept on %(date)s because you asked for it"),
        "learned": _("Learned from a conversation on %(date)s"),
    }[item.origin] % when


def _row(ctx: Ctx, item: pm.Item) -> dict[str, Any]:
    return {
        "item": item,
        "kind": kind_label(item.kind, True, ctx._),
        "scope": scope_label(item.scope, ctx._),
        "origin": origin_label(ctx, item),
        "ends": ctx._("Ends on %(date)s unless you keep it")
        % {"date": memory.day(item.expires, ctx.lang)}
        if item.expires is not None
        else "",
        "key": str(uuid.uuid4()),
    }


async def _found(ctx: Ctx, q: str, token: str | None, *, skip: bool) -> pm.Read[pm.ItemPage]:
    if skip:
        # A search the service would refuse: nothing is asked.
        return pm.Read("skipped")
    return await ctx.service.items(pm.ENTRIES, limit=pm.PAGE_SIZE, token=token, q=q)


async def _mine_page(
    ctx: Ctx,
    *,
    q: str = "",
    token: str | None = None,
    status_code: int = 200,
    notice: states.Notice | None = None,
    query_error: bool = False,
) -> Response:
    _ = ctx._
    overview, page = await asyncio.gather(
        ctx.service.overview(),
        _found(ctx, q, token, skip=query_error),
    )
    if "forbidden" in (overview.status, page.status):
        ctx.hide()
        return not_found_page(ctx.request)
    if overview.value is None or (page.value is None and not query_error):
        status_code, notice = 503, notice or down(ctx)
    more = None
    if page.value is not None and page.value.next:
        more = MINE + "?" + urlencode({"page": page.value.next, **({"q": q} if q else {})})
    return show(
        ctx,
        "memory_mine.html",
        MINE,
        status_code=status_code,
        notice=notice,
        title=_("My entries"),
        crumbs=[],
        tabs=tabs(ctx, MINE, overview.value.proposals if overview.value else None),
        rows=[_row(ctx, i) for i in (page.value.items if page.value else ())],
        count=overview.value.count if overview.value else 0,
        loaded=page.value is not None,
        q=q,
        query_error=query_error,
        more=more,
        continued=token is not None,
        primary={"label": _("New entry"), "href": NEW},
    )


@router.get(MINE)
async def mine_page(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    params = request.query_params
    token = params.get("page")
    if (
        set(params) - {"q", "page", "from"}
        or any(len(params.getlist(k)) > 1 for k in params)
        or (token is not None and not PAGE_TOKEN.match(token))
    ):
        return bad_request(ctx)
    q = " ".join((params.get("q") or "").split())
    if q and not memory.QUERY_MIN <= len(q) <= memory.QUERY_MAX:
        return await _mine_page(ctx, q=q[: memory.QUERY_MAX], status_code=422, query_error=True)
    return await _mine_page(ctx, q=q, token=token)


# -- the form of an entry ---------------------------------------------------------------


def _entry_form(
    ctx: Ctx,
    page: str,
    typed: Mapping[str, str],
    *,
    mode: str,
    key: str = "",
    etag: str = "",
    current: pm.Item | None = None,
    refused: Refusal | None = None,
    removes: str = "",
) -> Response:
    """The form to add (`new`), change (`edit`) or take over a suggestion (`proposal`);
    `removes` names the entry that the suggestion deletes as it is."""
    _ = ctx._
    titles = {
        "new": _("New entry"),
        "edit": _("Change entry"),
        "proposal": _("Change and keep the suggestion"),
    }
    back = PROPOSALS if mode == "proposal" else MINE
    label = _("Suggestions") if mode == "proposal" else _("My entries")
    return show(
        ctx,
        "memory_form.html",
        page,
        status_code=refused.status if refused else 200,
        notice=refused.notice if refused else None,
        title=titles[mode],
        crumbs=[(label, back)],
        lead=_("Only you see your entries. The models read them so that answers fit you."),
        effect="",
        target="",
        action=page,
        back=back,
        text_label=_("What should the models know about you?"),
        text_hint=_(
            "One statement per entry, at most %(max)s characters. For example: Short answers with "
            "an example, please."
        )
        % {"max": pm.TEXT_MAX},
        typed={"text": "", "kind": "fact", "scope": "all", **typed},
        errors=refused.errors if refused else {},
        kinds=[
            {"value": "fact", "label": _("Fact: something about you and your work")},
            {"value": "rule", "label": _("Wish: what answers should be like")},
        ],
        scopes=[
            {"value": "all", "label": _("Everywhere")},
            {"value": "chat", "label": _("Only in the chat")},
            {"value": "work", "label": _("Only at the workplace")},
        ],
        classes=[],
        current=_row(ctx, current) if current is not None else None,
        etag=etag,
        key=form_key(key),
        submit=_("Replace the entry")
        if removes
        else _("Keep")
        if mode == "proposal"
        else _("Save"),
        removes=removes,
        remove_href=f"{page}/remove" if removes else "",
        contested=False,
    )


def _entry_values(values: Mapping[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """What goes to the service, and the errors the area finds itself."""
    text, problem = pm.typed_text(values.get("text", ""))
    out = {"text": text, "kind": values.get("kind", ""), "scope": values.get("scope", "")}
    errors = {"text": problem} if problem else {}
    errors |= {"kind": "not_an_option"} if out["kind"] not in pm.KINDS else {}
    errors |= {"scope": "not_an_option"} if out["scope"] not in pm.SCOPES else {}
    return out, errors


@router.get(NEW)
async def new_page(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    draft = draft_of(ctx, NEW) or {}
    typed = {k: v for k, v in draft.items() if not k.startswith("_")}
    return _entry_form(ctx, NEW, typed, mode="new", key=draft.get("_idempotency", ""))


@router.post(NEW)
async def create(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    values = await read_form(request, ctx.session, ENTRY_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    _ = ctx._
    key = form_key(values.get("_idempotency", ""))
    typed = {k: values.get(k, "") for k in ("text", "kind", "scope")}
    sent, errors = _entry_values(values)
    if errors:
        refused = Refusal(422, typed_errors(errors, _))
        return _entry_form(ctx, NEW, typed, mode="new", key=key, refused=refused)
    result = await ctx.service.create(sent, key)
    if result.status == "step_up":
        return step_up(ctx, NEW, values)
    if result.status != "ok":
        # The key of a form that already arrived once is spent; every other one stays.
        again = "" if result.status == "conflict" else key
        refused = refusal(ctx, result)
        return _entry_form(ctx, NEW, typed, mode="new", key=again, refused=refused)
    item = pm.item_of(result)
    undo = {"do": "delete", "id": item.id, "etag": item.etag} if item is not None else None
    return done(ctx, MINE, states.pattern(ctx.lang, "saved"), undo=undo)


async def _edit_page(ctx: Ctx, item_id: str, group: str, page: str, mode: str) -> Response:
    found = await ctx.service.find(group, item_id)
    if found.value is None:
        if found.status in ("missing", "forbidden"):
            return not_found_page(ctx.request)
        if mode == "proposal":
            return await _proposals_page(ctx, status_code=503, notice=down(ctx))
        return await _mine_page(ctx, status_code=503, notice=down(ctx))
    draft = draft_of(ctx, page) or {}
    typed = {k: v for k, v in draft.items() if not k.startswith("_")}
    return _entry_form(
        ctx,
        page,
        {**found.value.fields, **typed},
        mode=mode,
        key=draft.get("_idempotency", ""),
        etag=draft.get("_etag", found.value.etag),
        removes=found.value.removes,
    )


async def _save(ctx: Ctx, item_id: str, group: str, page: str, mode: str) -> Response:  # noqa: PLR0911
    """Save a changed entry, or a changed suggestion, which confirms it."""
    values = await read_form(ctx.request, ctx.session, ENTRY_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    _ = ctx._
    etag, key = values.get("_etag", ""), form_key(values.get("_idempotency", ""))
    if not pm.valid_id(item_id):
        return not_found_page(ctx.request)
    if not memory.ETAG.match(etag):
        return bad_request(ctx)
    typed = {k: values.get(k, "") for k in ("text", "kind", "scope")}
    sent, errors = _entry_values(values)
    before, removes = None, ""
    if mode == "proposal":
        # Saved unchanged, a suggestion may delete an entry: that is asked in its dialog.
        before = await ctx.service.find(group, item_id)
        if before.status not in ("ok", "missing"):
            refused = Refusal(503, {}, unsent(ctx))
            return _entry_form(ctx, page, typed, mode=mode, key=key, etag=etag, refused=refused)
        if before.value is not None and before.value.removes:
            removes = before.value.removes
            if not errors and pm.same_text(sent["text"], before.value.text):
                errors = {"text": "unchanged"}
    if errors:
        refused = Refusal(422, typed_errors(errors, _))
        return _entry_form(
            ctx, page, typed, mode=mode, key=key, etag=etag, refused=refused, removes=removes
        )
    before = before or await ctx.service.find(group, item_id)
    result = await ctx.service.update(group, item_id, sent, etag, key)
    if result.status == "step_up":
        return step_up(ctx, page, values)
    if result.status == "ok":
        if removes:
            text = _(
                "Kept instead of the earlier entry. The models read your sentence from the next "
                "message on."
            )
            return done(ctx, PROPOSALS, text)
        if mode == "proposal":
            return done(ctx, PROPOSALS, _("Kept. The models read it from the next message on."))
        item, undo = pm.item_of(result), None
        if item is not None and before.value is not None:
            undo = {
                "do": "update",
                "id": item.id,
                "etag": item.etag,
                "values": before.value.fields,
            }
        return done(ctx, MINE, _("Changed."), undo=undo)
    refused = refusal(ctx, result)
    if result.code in GONE:
        # Deleted meanwhile: the text is not lost, it can become an entry of its own.
        notice = states.Notice(
            "warning",
            _("This entry was deleted in the meantime."),
            _("Your text is still here."),
            _("Save it as a new entry if you still want it."),
            result.correlation_id,
        )
        return _entry_form(ctx, NEW, typed, mode="new", refused=Refusal(404, {}, notice))
    current = None
    if result.status == "stale":
        now = await ctx.service.find(group, item_id)
        current = now.value
        etag = current.etag if current is not None else (result.etag or etag)
    again = "" if result.status == "conflict" else key
    return _entry_form(
        ctx,
        page,
        typed,
        mode=mode,
        key=again,
        etag=etag,
        current=current,
        refused=refused,
        removes=removes,
    )


# -- delete all her entries (registered before the entry routes) ------------------------


def _delete_all_page(
    ctx: Ctx,
    overview: pm.Overview,
    *,
    status_code: int = 200,
    key: str = "",
    error: str = "",
    notice: states.Notice | None = None,
) -> Response:
    count = overview.count
    title = ngettext_for(ctx.lang)(
        "Delete %(count)s entry?", "Delete all %(count)s entries?", count
    )
    sentence = ngettext_for(ctx.lang)(
        "%(count)s entry of yours will be deleted for good, with its earlier versions and any "
        "suggestion to delete it. Other open suggestions and your settings stay.",
        "All %(count)s entries of yours will be deleted for good, with their earlier versions "
        "and the suggestions to delete them. Other open suggestions and your settings stay.",
        count,
    )
    return show(
        ctx,
        "memory_delete_own.html",
        DELETE_ALL,
        status_code=status_code,
        notice=notice,
        title=title % {"count": count},
        crumbs=[(ctx._("My entries"), MINE)],
        sentence=sentence % {"count": count},
        count=str(count),
        action=DELETE_ALL,
        back=MINE,
        etag=overview.etag,
        key=form_key(key),
        error=error,
    )


@router.get(DELETE_ALL)
async def delete_all_page(request: Request, ticket: str = "") -> Response:
    """A fresh sign-in first (MF-20), then the number to type (ME-05-A2)."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    action = fresh.ACTIONS["delete_own_memory"]
    if not fresh.is_fresh(ctx.session):
        started = fresh.begin(ctx.session, action.id)
        return fresh.interstitial(request, ctx.session, action, started)
    if ticket and fresh.waiting(ctx.session, action.id, ticket[:128]):
        ctx.session.fresh_tickets.pop(ticket, None)
    overview = await ctx.service.overview()
    if overview.value is None:
        return await _mine_page(ctx, status_code=503, notice=down(ctx))
    if not overview.value.count:
        return RedirectResponse(MINE, 303)
    return _delete_all_page(ctx, overview.value)


@router.post(DELETE_ALL)
async def delete_all(request: Request) -> Response:  # noqa: PLR0911
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    values = await read_form(request, ctx.session, DELETE_ALL_FIELDS, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(DELETE_ALL, 303)
    stand_in = fresh.gate(request, ctx.session, "delete_own_memory", "")
    if stand_in is not None:
        return stand_in
    _, count, etag = ctx._, values.get("count", ""), values.get("_etag", "")
    key = form_key(values.get("_idempotency", ""))
    if not COUNT.match(count) or not memory.ETAG.match(etag):
        return bad_request(ctx)
    if values.get("confirm_count", "").strip() != count:
        # The dialog the person saw, with its number and version.
        seen = pm.Overview(pm.Learning("", True, "ask", ()), int(count), etag, 0)
        error = _("Please type the number %(count)s.") % {"count": count}
        return _delete_all_page(ctx, seen, status_code=422, key=key, error=error)
    result = await ctx.service.delete_all(etag, key)
    if result.status != "step_up":
        forget_waiting(request, ctx.session)
    if result.status == "ok":
        # The number she confirmed: the service also counts earlier versions.
        n = int(count)
        text = ngettext_for(ctx.lang)(
            "%(count)s entry deleted, with its earlier versions.",
            "%(count)s entries deleted, with their earlier versions.",
            n,
        )
        ctx.session.flash[MINE] = {
            "text": text % {"count": n},
            "receipt": result.receipt_id or result.correlation_id,
            "at": states.now(),
        }
        return RedirectResponse(MINE, 303)
    if result.status == "step_up":
        # The service's check of the sign-in is the control (ME-33-A2).
        return fresh.refused_by_module(request, ctx.session, "delete_own_memory")
    overview = await ctx.service.overview()
    refused = refusal(ctx, result)
    notice = refused.notice
    if result.status == "stale":
        notice = states.Notice(
            "warning",
            _("The number of entries has changed in the meantime."),
            _("Nothing was deleted."),
            _("Check the number and confirm again."),
            result.correlation_id,
        )
    if overview.value is None or not overview.value.count:
        return await _mine_page(ctx, status_code=refused.status, notice=notice)
    return _delete_all_page(ctx, overview.value, status_code=refused.status, notice=notice)


# -- one entry --------------------------------------------------------------------------


@router.get("/memory/mine/{item_id}")
async def edit_page(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    return await _edit_page(ctx, item_id, pm.ENTRIES, f"{MINE}/{item_id}", "edit")


@router.post("/memory/mine/{item_id}")
async def update(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    return await _save(ctx, item_id, pm.ENTRIES, f"{MINE}/{item_id}", "edit")


@router.post("/memory/mine/{item_id}/keep")
async def keep(request: Request, item_id: str) -> Response:
    """Confirm a learned entry as it is, so that it no longer ends by itself."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    result = await ctx.service.update(pm.ENTRIES, item_id, {}, etag, key)
    if result.status == "step_up":
        return step_up(ctx, MINE)
    if result.status == "ok":
        return done(ctx, MINE, ctx._("Kept. The entry stays until you delete it."))
    refused = refusal(ctx, result)
    return await _mine_page(ctx, status_code=refused.status, notice=plain_notice(ctx, refused))


@router.get("/memory/mine/{item_id}/delete")
async def delete_page(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    found = await ctx.service.find(pm.ENTRIES, item_id)
    if found.value is None:
        if found.status in ("missing", "forbidden"):
            return not_found_page(request)
        return await _mine_page(ctx, status_code=503, notice=down(ctx))
    _ = ctx._
    sentence = _("“%(entry)s” will be deleted for good. No model reads it from then on.")
    return deletion_dialog(
        ctx,
        f"{MINE}/{item_id}/delete",
        title=_("Delete entry?"),
        sentence=sentence % {"entry": found.value.text},
        back=(_("My entries"), MINE),
        submit=_("Delete for good"),
        etag=found.value.etag,
    )


async def _decide(
    ctx: Ctx, item_id: str, fields: frozenset[str] = DECIDE_FIELDS
) -> tuple[str, str] | Response:
    """Version and key of a one-click form, or the answer that refuses it."""
    values = await read_form(ctx.request, ctx.session, fields, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    if not pm.valid_id(item_id):
        return not_found_page(ctx.request)
    etag = values.get("_etag", "")
    if not memory.ETAG.match(etag):
        return bad_request(ctx)
    if "_confirmed" in fields and values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(ctx.request.url.path, 303)
    return etag, form_key(values.get("_idempotency", ""))


@router.post("/memory/mine/{item_id}/delete")
async def delete(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id, CONFIRM_FIELDS)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    result = await ctx.service.delete(pm.ENTRIES, item_id, etag, key)
    if result.status == "step_up":
        return step_up(ctx, MINE)
    forget_waiting(request, ctx.session)
    if result.status == "ok":
        reference = result.receipt_id or result.correlation_id
        return done(ctx, MINE, ctx._("Deleted. Reference: %(id)s") % {"id": reference})
    refused = refusal(ctx, result)
    return await _mine_page(ctx, status_code=refused.status, notice=plain_notice(ctx, refused))


# -- /memory/proposals: what was noticed ------------------------------------------------


async def _proposals_page(
    ctx: Ctx, *, status_code: int = 200, notice: states.Notice | None = None
) -> Response:
    overview, page, installed = await asyncio.gather(
        ctx.service.overview(), ctx.service.items(pm.PROPOSALS), ctx.service.installation()
    )
    if "forbidden" in (overview.status, page.status):
        ctx.hide()
        return not_found_page(ctx.request)
    if overview.value is None or page.value is None:
        status_code, notice = 503, notice or down(ctx)
    items = page.value.items if page.value else ()
    return show(
        ctx,
        "memory_proposals.html",
        PROPOSALS,
        status_code=status_code,
        notice=notice,
        title=ctx._("Suggestions"),
        crumbs=[],
        tabs=tabs(ctx, PROPOSALS, overview.value.proposals if overview.value else None),
        loaded=page.value is not None,
        rows=[_row(ctx, i) for i in items],
        mode=overview.value.learning.mode if overview.value else "",
        enabled=overview.value.learning.enabled if overview.value else True,
        learns=installed.learning is not False and installed.personal is not False,
    )


@router.get(PROPOSALS)
async def proposals_page(request: Request) -> Response:
    ctx = open_memory(request)
    return not_found_page(request) if ctx is None else await _proposals_page(ctx)


@router.get("/memory/proposals/{item_id}")
async def proposal_page(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    return await _edit_page(ctx, item_id, pm.PROPOSALS, f"{PROPOSALS}/{item_id}", "proposal")


@router.post("/memory/proposals/{item_id}")
async def proposal_save(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    return await _save(ctx, item_id, pm.PROPOSALS, f"{PROPOSALS}/{item_id}", "proposal")


@router.post("/memory/proposals/{item_id}/confirm")
async def proposal_confirm(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    before = await ctx.service.find(pm.PROPOSALS, item_id)
    if before.status not in ("ok", "missing"):
        # What agreeing would do cannot be told: nothing is sent.
        return await _proposals_page(ctx, status_code=503, notice=unsent(ctx))
    if before.value is not None and before.value.removes:
        return RedirectResponse(_remove_page(item_id), 303)
    result = await ctx.service.update(pm.PROPOSALS, item_id, {}, etag, key)
    if result.status == "step_up":
        return step_up(ctx, PROPOSALS)
    if result.status == "ok":
        return done(ctx, PROPOSALS, ctx._("Kept. The models read it from the next message on."))
    refused = refusal(ctx, result)
    notice = plain_notice(ctx, refused)
    return await _proposals_page(ctx, status_code=refused.status, notice=notice)


def _remove_page(item_id: str) -> str:
    return f"{PROPOSALS}/{item_id}/remove"


@router.get("/memory/proposals/{item_id}/remove")
async def proposal_remove_page(request: Request, item_id: str) -> Response:
    """What agreeing to a suggestion deletes, before it does (PLT-59-A1)."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    found = await ctx.service.find(pm.PROPOSALS, item_id)
    if found.value is None:
        if found.status in ("missing", "forbidden"):
            return not_found_page(request)
        return await _proposals_page(ctx, status_code=503, notice=down(ctx))
    if not found.value.removes:
        return RedirectResponse(PROPOSALS, 303)
    _ = ctx._
    sentence = _(
        "“%(entry)s” will be deleted for good, with its earlier versions. No model reads it "
        "from then on."
    )
    return deletion_dialog(
        ctx,
        _remove_page(item_id),
        title=_("Delete entry?"),
        sentence=sentence % {"entry": found.value.removes},
        back=(_("Suggestions"), PROPOSALS),
        submit=_("Delete for good"),
        etag=found.value.etag,
    )


@router.post("/memory/proposals/{item_id}/remove")
async def proposal_remove(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id, CONFIRM_FIELDS)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    before = await ctx.service.find(pm.PROPOSALS, item_id)
    if before.status not in ("ok", "missing"):
        return await _proposals_page(ctx, status_code=503, notice=unsent(ctx))
    if before.value is not None and not before.value.removes:
        # This one deletes nothing; it is decided with its own buttons.
        return RedirectResponse(PROPOSALS, 303)
    result = await ctx.service.update(pm.PROPOSALS, item_id, {}, etag, key, deletes=True)
    if result.status == "step_up":
        return step_up(ctx, PROPOSALS)
    forget_waiting(request, ctx.session)
    _ = ctx._
    if result.status == "ok":
        text = _("Deleted, with its earlier versions. Reference: %(id)s")
        return done(ctx, PROPOSALS, text % {"id": result.correlation_id})
    if result.status == "conflict":
        # The same dialog arrived before, and the suggestion is gone since.
        text = _("This suggestion was already decided. “My entries” shows what counts.")
        return done(ctx, PROPOSALS, text)
    refused = refusal(ctx, result)
    notice = plain_notice(ctx, refused)
    return await _proposals_page(ctx, status_code=refused.status, notice=notice)


@router.post("/memory/proposals/{item_id}/reject")
async def proposal_reject(request: Request, item_id: str) -> Response:
    """One click: the suggestion is gone. For a moment she can still keep it after all."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    before = await ctx.service.find(pm.PROPOSALS, item_id)
    result = await ctx.service.delete(pm.PROPOSALS, item_id, etag, key)
    if result.status == "step_up":
        return step_up(ctx, PROPOSALS)
    if result.status == "ok":
        # Adding the sentence anew would not undo this where it was about an entry: that
        # entry would then count beside it.
        found, undo = before.value, None
        if found is not None and not (found.instead_of or found.removes):
            undo = {"do": "create", "values": found.fields}
        label = ctx._("Keep it after all")
        return done(ctx, PROPOSALS, ctx._("Rejected."), undo=undo, undo_label=label)
    refused = refusal(ctx, result)
    notice = plain_notice(ctx, refused)
    return await _proposals_page(ctx, status_code=refused.status, notice=notice)


# -- /memory/settings -------------------------------------------------------------------


def _switches(learning: pm.Learning) -> dict[str, Any]:
    """The settings as the form shows them: where the memory counts, not where it is off."""
    contribute = {} if learning.contribute is None else {"contribute": learning.contribute}
    on = {f"on_{v}": v not in learning.modules_off for v in pm.VIEWS}
    return {
        "enabled": learning.enabled,
        "learning": learning.mode,
        **contribute,
        **on,
    }


async def _settings_page(
    ctx: Ctx,
    *,
    status_code: int = 200,
    notice: states.Notice | None = None,
    typed: Mapping[str, Any] | None = None,
    key: str = "",
    error: str = "",
) -> Response:
    overview, shared = await asyncio.gather(ctx.service.overview(), ctx.service.mine())
    # Unreadable is not "nothing is gathered here": the way out stays in sight then.
    installed = shared.value.installation if shared.value is not None else None
    here = installed.gathers if installed is not None else True
    installed = installed or pm.Installation()
    learning = overview.value.learning if overview.value else None
    gathers = here and learning is not None and learning.contribute is not None
    waiting = await ctx.service.contributions() if gathers else None
    if overview.status == "forbidden":
        ctx.hide()
        return not_found_page(ctx.request)
    if overview.value is None:
        status_code, notice = 503, notice or down(ctx)
    _ = ctx._
    values = dict(typed) if typed is not None else _switches(learning) if learning else {}
    return show(
        ctx,
        "memory_settings.html",
        SETTINGS,
        status_code=status_code,
        notice=notice,
        title=_("Settings"),
        crumbs=[],
        tabs=tabs(ctx, SETTINGS, overview.value.proposals if overview.value else None),
        loaded=overview.value is not None,
        values=values,
        etag=learning.etag if learning else "",
        key=form_key(key),
        error=error,
        modes=[
            {
                "value": "ask",
                "label": _("Ask me: suggestions wait until I decide."),
            },
            {
                "value": "silent",
                "label": _(
                    "Keep it without asking: it counts at once and ends after 30 days unless I "
                    "confirm it."
                ),
            },
            {"value": "off", "label": _("Learn nothing: only what I enter myself counts.")},
        ],
        personal_off=installed.personal is False,
        learning_off=installed.learning is False,
        gathers=gathers,
        installation_unread=shared.value is None,
        at_once="auto" in (installed.gather_company, installed.gather_team),
        contributions=[
            {"item": c, "until": memory.day(c.expires, ctx.lang), "key": str(uuid.uuid4())}
            for c in (waiting.value or () if waiting is not None else ())
        ],
        contributions_unread=waiting is not None and waiting.value is None,
        erase_href=f"/data/{ctx.service.module.module}/memory/erase",
    )


@router.get(SETTINGS)
async def settings_page(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    draft = draft_of(ctx, SETTINGS)
    typed = _typed_switches(draft) if draft else None
    return await _settings_page(ctx, typed=typed)


def _typed_switches(values: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {name: values.get(name) == "on" for name in SWITCHES}
    # Sent only when the page asked: a box that was not there is no "no".
    if values.get("contribute_asked"):
        out["contribute"] = values.get("contribute") == "on"
    return {**out, "learning": values.get("learning", "")}


@router.post(SETTINGS)
async def settings_save(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    values = await read_form(request, ctx.session, SETTINGS_FIELDS, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    etag, key = values.get("_etag", ""), form_key(values.get("_idempotency", ""))
    if not memory.ETAG.match(etag):
        return bad_request(ctx)
    _, typed = ctx._, _typed_switches(values)
    if typed["learning"] not in pm.MODES:
        error = _("Please choose one of the options.")
        return await _settings_page(ctx, status_code=422, typed=typed, key=key, error=error)
    before = await ctx.service.overview()
    held = before.value.learning.contribute if before.value is not None else None
    contribute = typed.get("contribute", held)
    sent = {
        **({} if contribute is None else {"contribute": contribute}),
        "enabled": typed["enabled"],
        "learning": typed["learning"],
        "modules_off": [v for v in pm.VIEWS if not typed[f"on_{v}"]],
    }
    result = await ctx.service.settings(sent, etag, key)
    if result.status == "step_up":
        return step_up(ctx, SETTINGS, values)
    if result.status == "ok":
        undo = None
        if before.value is not None and result.etag is not None:
            undo = {
                "do": "settings",
                "etag": result.etag,
                "values": before.value.learning.values,
            }
        return done(ctx, SETTINGS, states.pattern(ctx.lang, "saved"), undo=undo)
    refused = refusal(ctx, result)
    notice = plain_notice(ctx, refused)
    if result.status == "stale":
        # The form shows what is stored now; her choice was a few clicks.
        return await _settings_page(ctx, status_code=refused.status, notice=notice)
    return await _settings_page(
        ctx, status_code=refused.status, notice=notice, typed=typed, key=key
    )


@router.post("/memory/contributions/{item_id}/delete")
async def contribution_delete(request: Request, item_id: str) -> Response:
    """One click: what she said about the company or a team no longer waits for others."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    decided = await _decide(ctx, item_id)
    if isinstance(decided, Response):
        return decided
    etag, key = decided
    result = await ctx.service.delete(pm.CONTRIBUTIONS, item_id, etag, key)
    if result.status == "step_up":
        return step_up(ctx, SETTINGS)
    if result.status == "ok":
        return done(ctx, SETTINGS, ctx._("Taken back. Nobody else saw it."))
    refused = refusal(ctx, result)
    return await _settings_page(ctx, status_code=refused.status, notice=plain_notice(ctx, refused))


# -- take back --------------------------------------------------------------------------


@router.post(UNDO)
async def undo(request: Request) -> Response:
    """Take back the last write within its window (MF-21); each token works once."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    values = await read_form(request, ctx.session, UNDO_FIELDS, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    _ = ctx._
    kept = ctx.session.memory_undo.pop(values.get("undo_token", ""), None)
    if kept is None or not states.within_window(kept[1]):
        notice = states.undo_expired(ctx.lang, _)
        page = kept[0]["page"] if kept is not None else MINE
        return await _undo_page(ctx, page, 409, notice)
    what, _at = kept
    key, service = str(uuid.uuid4()), ctx.service
    if what["do"] == "delete":
        result = await service.delete(pm.ENTRIES, what["id"], what["etag"], key)
    elif what["do"] == "update":
        result = await service.update(pm.ENTRIES, what["id"], what["values"], what["etag"], key)
    elif what["do"] == "create":
        result = await service.create(what["values"], key)
    else:
        result = await service.settings(what["values"], what["etag"], key)
    if result.status == "ok":
        text = states.pattern(ctx.lang, "undone")
        if what["do"] == "create":
            text = _("Kept. The models read it from the next message on.")
        return done(ctx, what["page"], text)
    refused = refusal(ctx, result)
    return await _undo_page(ctx, what["page"], refused.status, plain_notice(ctx, refused))


async def _undo_page(
    ctx: Ctx, page: str, status_code: int, notice: states.Notice | None
) -> Response:
    if page == PROPOSALS:
        return await _proposals_page(ctx, status_code=status_code, notice=notice)
    if page == SETTINGS:
        return await _settings_page(ctx, status_code=status_code, notice=notice)
    return await _mine_page(ctx, status_code=status_code, notice=notice)


# -- the memory of an add-on ------------------------------------------------------------


@router.get(ADDON)
async def addon_page(request: Request) -> Response:
    """The entries an add-on (the assistant) keeps for itself, as its own part."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    registry: Registry = request.app.state.registry.get()
    if memory.source(registry, ctx.session.hidden_modules) is None:
        return not_found_page(request)
    return await addon.memory_page(request)
