"""'Gedächtnis': see, correct and delete what the assistant keeps (MF-14; ME-03, ME-04, ME-05).

`/memory` lists the entries of the collection with role `memory` in pages of 50,
with the module's search; `/memory/{entry_id}` puts one entry first with the
focus on it and, with `?edit=1`, as a form. Every entry is plain text: the
templates escape it, nothing is rendered as markup.

A correction is sent with the version the form was built from (`If-Match`) and
the form's `Idempotency-Key`; a change in between is a conflict, a refusal of
the module is shown with its reason and the old wording stays. Deleting one
entry asks first (pattern 5) and names it; deleting everything needs a sign-in
at most five minutes old (MF-20), the number of entries typed in and the
collection's version. The module checks every call itself with the person's
token; the area only offers what the module allows on each entry. Every write
leaves one `papaia.audit/1` row with the correlation id, never the text.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.auth import fresh
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core import memory, memory_place, states
from app.core.memory import MemoryEntry
from app.core.modules import (
    ETAG,
    ITEM_ID,
    PAGE_TOKEN,
    CollectionHead,
    Item,
    ItemsPage,
    ModuleClient,
    WriteResult,
)
from app.core.registry import Group, Module, Registry
from app.core.text import pick
from app.i18n import ngettext_for
from app.routers.pages import WRITE_STATUS, offer_undo
from app.routers.platform_memory_page import open_memory, tabs
from app.web import (
    error_page,
    lang_of,
    not_found_page,
    render,
    require_session,
    time_zone_of,
    translator,
)

router = APIRouter()

PAGE = "/memory"
DELETE_ALL = "/memory/delete-all"
NO_STORE = {"Cache-Control": "no-store"}
EDIT_FIELDS = frozenset({"csrf_token", "text", "_etag", "_idempotency"})
DELETE_FIELDS = frozenset({"csrf_token", "_confirmed", "_etag"})
DELETE_ALL_FIELDS = frozenset(
    {"csrf_token", "_confirmed", "count", "confirm_count", "_etag", "_idempotency"}
)
FIELD_MAX = 300
COUNT = re.compile(r"^[0-9]{1,9}$")
BLOCKED_TOPIC = "ASSIST-MEMORY-BLOCKED-TOPIC"
# Final operations of this page and their dialog (MF-10, ui/write-actions.yaml).
CONFIRM = {"delete": "muster_5", "delete_all": "muster_5"}


def _client(request: Request) -> ModuleClient:
    client: ModuleClient = request.app.state.modules
    return client


def _source(request: Request, session: Session) -> tuple[Module, Group] | None:
    registry: Registry = request.app.state.registry.get()
    return memory.source(registry, session.hidden_modules)


def _page(request: Request, session: Session) -> str:
    """The address of this list: `/memory`, or its part of that page."""
    registry: Registry = request.app.state.registry.get()
    return memory_place.addon_page(registry, session.hidden_modules)


def _parts(request: Request, session: Session) -> list[dict[str, Any]]:
    """The parts of the page around this list, while the platform keeps a memory too."""
    page = _page(request, session)
    if page == PAGE:
        return []
    ctx = open_memory(request)
    return tabs(ctx, page) if ctx is not None else []


def _no_store(response: Response) -> Response:
    # The entries are content of the person (contract `content: true`).
    response.headers.update(NO_STORE)
    return response


def _key(module: Module, group: Group) -> str:
    return f"{module.module}/{group.id}"


async def read_form(
    request: Request, session: Session, fields: frozenset[str], limit: int
) -> dict[str, str] | Response:
    """The form's fields, each once and within its bound; 403 without the form token,
    400 for any field the form does not have."""
    _ = translator(request)
    form = await request.form(max_files=0, max_fields=len(fields) + 4)
    items = form.multi_items()
    values = {k: v for k, v in items if isinstance(v, str)}
    if not csrf_ok(request, session, values.get("csrf_token", "")):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if (
        set(form.keys()) - fields
        or len(values) != len(items)
        or any(len(v) > limit for v in values.values())
    ):
        return error_page(request, 400, _("Error"), _("The request failed."))
    return values


def _idempotency(module: Module, raw: str) -> str | None:
    """The form's own key where it is a canonical UUID; else the client makes one."""
    try:
        return raw if str(uuid.UUID(raw)) == raw and module.api >= 2 else None  # noqa: PLR2004
    except ValueError:
        return None


# -- reading --------------------------------------------------------------------------


async def _find(
    request: Request, session: Session, module: Module, group: Group, entry_id: str
) -> MemoryEntry | ItemsPage:
    """The person's entry with this id, read page by page from the module; the page
    answer when the module did not answer or the entry is not there."""
    token: str | None = None
    page = ItemsPage("ok")
    for _ in range(memory.LOOKUP_PAGES):
        page = await _client(request).items_page(
            session, module, group, limit=memory.LOOKUP_SIZE, page_token=token
        )
        if page.status != "ok":
            return page
        for entry in memory.parse_entries(page.items, group):
            if entry.id == entry_id:
                return entry
        token = page.next_page_token
        if token is None:
            break
    return ItemsPage("missing")


def _card(entry: MemoryEntry, lang: str, _: Callable[[str], str], time_zone: str) -> dict[str, Any]:
    return {
        "entry": entry,
        "label": memory.label_sentence(entry, _),
        "origin": memory.origin_sentences(entry, lang, _, time_zone=time_zone),
        "expires": memory.day(entry.expires, lang) if entry.expires else "",
    }


def _outcome(request: Request, session: Session, lang: str) -> dict[str, Any] | None:
    """What the last write of this page left: changed with undo, or a receipt."""
    _ = translator(request)
    flash = session.flash.pop(PAGE, None)
    if not isinstance(flash, Mapping):
        return None
    kind = flash.get("kind")
    if kind == "changed":
        token = flash.get("undo_token")
        offered = session.undo_tokens.get(token) if isinstance(token, str) else None
        undo = None
        if offered is not None and states.within_window(offered[2]):
            undo = {"token": token, "module": offered[0], "label": states.pattern(lang, "undo")}
        return {"text": _("Changed."), "undo": undo, "receipt": None}
    if kind == "deleted":
        text = _("Deleted. Reference: %(id)s") % {"id": flash.get("cid", "")}
        return {"text": text, "undo": None, "receipt": None}
    if kind == "deleted_all":
        zone = time_zone_of(request, session)
        receipt = states.receipt(
            lang, str(flash.get("receipt", "")), flash.get("at"), time_zone=zone
        )
        deleted = flash.get("deleted", 0)
        n = deleted if isinstance(deleted, int) else 0
        text = ngettext_for(lang)("%(count)s entry deleted.", "%(count)s entries deleted.", n) % {
            "count": deleted
        }
        return {"text": text, "undo": None, "receipt": receipt}
    return None


def _list_page(  # noqa: PLR0913
    request: Request,
    session: Session,
    *,
    status_code: int = 200,
    source: tuple[Module, Group] | None,
    page: ItemsPage | None = None,
    first: MemoryEntry | None = None,
    edit: bool = False,
    typed: str | None = None,
    error: str = "",
    notice: states.Notice | None = None,
    q: str = "",
) -> Response:
    lang = lang_of(request, session)
    _ = translator(request)
    entries = memory.parse_entries(page.items, source[1]) if page and source else []
    if first is not None:
        entries = [first, *[e for e in entries if e.id != first.id]]
    more = None
    if page is not None and page.next_page_token and first is None:
        params = {"page": page.next_page_token, **({"q": q} if q else {})}
        more = _page(request, session) + "?" + urlencode(params)
    if notice is None and source is not None and page is not None and page.status != "ok":
        notice = states.stopped(lang, pick(source[0].title, lang), writing=False)
    module, group = source if source else (None, None)
    parts = _parts(request, session)
    trail = {}
    if parts:
        label = _("Memory of %(module)s") % {"module": pick(module.title, lang) if module else ""}
        trail = {"crumbs": [{"label": _("Memory"), "href": PAGE}, {"label": label}]}
    response = render(
        request,
        "memory_assistant.html" if parts else "memory.html",
        session,
        status_code,
        source=source is not None,
        page=_page(request, session),
        parts=parts,
        **trail,
        module_title=pick(module.title, lang) if module else "",
        hint=pick(group.empty_hint, lang) if group else "",
        cards=[_card(e, lang, _, time_zone_of(request, session)) for e in entries],
        first=first.id if first else "",
        edit=edit and first is not None,
        typed=typed if typed is not None else (first.text if first else ""),
        error=error,
        text_max=memory.text_max(group) if group else memory.TEXT_MAX,
        form_etag=(first.etag or "") if first else "",
        idempotency_key=str(uuid.uuid4()),
        notice=notice,
        outcome=_outcome(request, session, lang) if notice is None else None,
        q=q,
        more=more,
        cancel_label=states.pattern(lang, "cancel"),
        loaded=page is not None and page.status == "ok",
        can_delete_all=bool(
            group and group.delete_all and entries and "delete" in group.operations
        ),
        query_error=status_code == 422 and not error,  # noqa: PLR2004
    )
    return _no_store(response)


def _query(request: Request) -> tuple[str, str | None] | int:
    """The search and the page token of `/memory`, or the status that refuses them."""
    params = request.query_params
    if set(params.keys()) - {"q", "page"} or any(len(params.getlist(k)) > 1 for k in params):
        return 400
    token = params.get("page")
    if token is not None and not PAGE_TOKEN.match(token):
        return 400
    q = " ".join((params.get("q") or "").split())
    if q and not memory.QUERY_MIN <= len(q) <= memory.QUERY_MAX:
        return 422
    return q, token


@router.get(PAGE)
async def memory_page(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    source = _source(request, session)
    if source is None:
        return _list_page(request, session, source=None)
    parsed = _query(request)
    if parsed == 400:  # noqa: PLR2004
        return error_page(request, 400, _("Error"), _("The request failed."))
    if isinstance(parsed, int):
        q = " ".join((request.query_params.get("q") or "").split())[: memory.QUERY_MAX]
        return _list_page(request, session, status_code=422, source=source, q=q)
    q, token = parsed
    module, group = source
    page = await _client(request).items_page(
        session, module, group, limit=memory.PAGE_SIZE, page_token=token, q=q or None
    )
    if page.status == "forbidden":
        session.hidden_modules.add(module.module)
        return not_found_page(request)
    status = 200 if page.status == "ok" else 503
    return _list_page(request, session, status_code=status, source=source, page=page, q=q)


# -- deleting everything (registered before the entry routes) -----------------------


def _delete_all_page(  # noqa: PLR0913
    request: Request,
    session: Session,
    head: CollectionHead,
    *,
    status_code: int = 200,
    error: str = "",
    notice: states.Notice | None = None,
) -> HTMLResponse:
    _ = translator(request)
    lang = lang_of(request, session)
    count = str(head.count or 0)
    response = render(
        request,
        "memory_delete_all.html",
        session,
        status_code,
        title=ngettext_for(lang)(
            "Delete %(count)s entry?", "Delete all %(count)s entries?", int(count)
        )
        % {"count": count},
        count=count,
        etag=head.etag or "",
        idempotency_key=str(uuid.uuid4()),
        error=error,
        notice=notice,
        page=_page(request, session),
        cancel_label=states.pattern(lang, "cancel"),
    )
    response.headers.update(NO_STORE)
    return response


async def _head(
    request: Request, session: Session
) -> tuple[Module, Group, CollectionHead] | Response:
    source = _source(request, session)
    if source is None:
        return not_found_page(request)
    module, group = source
    if not group.delete_all or "delete" not in group.operations:
        return not_found_page(request)
    head = await _client(request).collection_head(session, module, group)
    if head.status == "forbidden":
        session.hidden_modules.add(module.module)
        return not_found_page(request)
    if head.status != "ok":
        lang = lang_of(request, session)
        notice = states.stopped(lang, pick(module.title, lang), writing=False)
        return _list_page(request, session, status_code=503, source=source, notice=notice)
    return module, group, head


@router.get(DELETE_ALL)
async def delete_all_confirm(request: Request, ticket: str = "") -> Response:
    """A fresh sign-in first (MF-20), then pattern 5 with the number to type (ME-05-A2)."""
    session = require_session(request)
    action = fresh.ACTIONS["delete_memory"]
    if not fresh.is_fresh(session):
        return fresh.interstitial(request, session, action, fresh.begin(session, action.id))
    if ticket and fresh.waiting(session, action.id, ticket[:128]):
        session.fresh_tickets.pop(ticket, None)
    found = await _head(request, session)
    if isinstance(found, Response):
        return found
    _module, _group, head = found
    if not head.count:
        return RedirectResponse(_page(request, session), 303)
    return _delete_all_page(request, session, head)


@router.post(DELETE_ALL)
async def delete_all(request: Request) -> Response:  # noqa: PLR0911
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    values = await read_form(request, session, DELETE_ALL_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(DELETE_ALL, 303)
    stand_in = fresh.gate(request, session, "delete_memory", "")
    if stand_in is not None:
        return stand_in
    found = await _head(request, session)
    if isinstance(found, Response):
        return found
    module, group, head = found
    count, typed = values.get("count", ""), values.get("confirm_count", "").strip()
    etag = values.get("_etag", "")
    if not COUNT.match(count) or not ETAG.fullmatch(etag):
        return error_page(request, 400, _("Error"), _("The request failed."))
    if typed != count:
        error = _("Please type the number %(count)s.") % {"count": count}
        return _delete_all_page(request, session, head, status_code=422, error=error)
    result = await _client(request).delete_all(
        session,
        module,
        group,
        etag,
        idempotency_key=_idempotency(module, values.get("_idempotency", "")),
    )
    if result.status == "ok":
        session.flash[PAGE] = {
            "kind": "deleted_all",
            "deleted": result.deleted if result.deleted is not None else int(count),
            "receipt": result.receipt_id or result.correlation_id,
            "at": states.now(),
        }
        return RedirectResponse(_page(request, session), 303)
    if result.status == "step_up":
        # The module's check of the sign-in is the control (ME-33-A2).
        return fresh.refused_by_module(request, session, "delete_memory")
    if result.status == "forbidden":
        return not_found_page(request)
    module_title = pick(module.title, lang)
    if result.status == "stale":
        # An entry came or went in between: ask again with the current number.
        fresh_head = await _client(request).collection_head(session, module, group)
        notice = states.Notice(
            "warning",
            _("The number of entries has changed in the meantime."),
            _("Nothing was deleted."),
            _("Check the number and confirm again."),
            result.correlation_id,
        )
        if fresh_head.status == "ok":
            return _delete_all_page(request, session, fresh_head, status_code=409, notice=notice)
    else:
        notice = states.for_write(result, lang, module_title, _) or states.stopped(
            lang, module_title, writing=True, correlation_id=result.correlation_id
        )
    status = 409 if result.status in ("stale", "not_now") else WRITE_STATUS.get(result.status, 502)
    return _delete_all_page(request, session, head, status_code=status, notice=notice)


async def _entry(
    request: Request, session: Session, entry_id: str
) -> tuple[Module, Group, MemoryEntry] | Response:
    """The person's entry by its address, or "Nicht gefunden" alike for unknown and foreign."""
    source = _source(request, session)
    if source is None or not ITEM_ID.match(entry_id) or entry_id in (".", ".."):
        return not_found_page(request)
    module, group = source
    found = await _find(request, session, module, group, entry_id)
    if isinstance(found, MemoryEntry):
        return module, group, found
    if found.status in ("unreachable", "invalid"):
        return _list_page(request, session, status_code=503, source=source, page=found)
    if found.status == "forbidden":
        session.hidden_modules.add(module.module)
    return not_found_page(request)


@router.get("/memory/{entry_id}")
async def entry_page(request: Request, entry_id: str, edit: str = "") -> Response:
    session = require_session(request)
    found = await _entry(request, session, entry_id)
    if isinstance(found, Response):
        return found
    module, group, entry = found
    if edit and (edit != "1" or not entry.can_update):
        return not_found_page(request)
    page = await _client(request).items_page(session, module, group, limit=memory.PAGE_SIZE)
    return _list_page(
        request, session, source=(module, group), page=page, first=entry, edit=bool(edit)
    )


# -- correcting -----------------------------------------------------------------------


def _reason(result: WriteResult, limit: int, _: Callable[[str], str]) -> str:
    """Why the module refused the wording, in the person's words (ME-04-A2)."""
    kept = _("The previous wording stays stored.")
    if result.codes.get("text") == BLOCKED_TOPIC:
        return _("The assistant does not remember anything on this topic.") + " " + kept
    code = result.errors.get("text") or result.errors.get("", "")
    if code == "too_long":
        return _("At most %(max)s characters.") % {"max": limit} + " " + kept
    if code == "required":
        return _("Please enter what the assistant should remember.") + " " + kept
    return _("The assistant refused this wording.") + " " + kept


def _typed_error(code: str, limit: int, _: Callable[[str], str]) -> str:
    return {
        "required": _("Please enter what the assistant should remember."),
        "too_long": _("At most %(max)s characters.") % {"max": limit},
        "control": _("Please use plain text without control characters."),
    }[code]


@router.post("/memory/{entry_id}")
async def entry_correct(request: Request, entry_id: str) -> Response:  # noqa: PLR0911
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    values = await read_form(request, session, EDIT_FIELDS, memory.TEXT_MAX * 2)
    if isinstance(values, Response):
        return values
    found = await _entry(request, session, entry_id)
    if isinstance(found, Response):
        return found
    module, group, entry = found
    if not entry.can_update:
        return not_found_page(request)
    seen = values.get("_etag", "")
    if not ETAG.fullmatch(seen):
        return error_page(request, 400, _("Error"), _("The request failed."))
    limit = memory.text_max(group)
    text, code = memory.check_text(values.get("text", ""), limit)
    source = (module, group)
    if code is not None:
        page = await _client(request).items_page(session, module, group, limit=memory.PAGE_SIZE)
        return _list_page(
            request,
            session,
            status_code=422,
            source=source,
            page=page,
            first=entry,
            edit=True,
            typed=text,
            error=_typed_error(code, limit, _),
        )
    item = Item(entry.id, "active", {}, seen)
    result = await _client(request).operate_item(
        session,
        module,
        group,
        item,
        operation="update",
        values={"text": text},
        fields=tuple(f for f in group.fields if f.key == "text"),
        idempotency_key=_idempotency(module, values.get("_idempotency", "")),
    )
    if result.status == "ok":
        token = offer_undo(session, module.module, _key(module, group), result.undo_token)
        session.flash[PAGE] = {"kind": "changed", "undo_token": token}
        return RedirectResponse(f"/memory/{entry.id}", 303)
    if result.status == "forbidden":
        return not_found_page(request)
    if result.status == "step_up":
        return error_page(
            request,
            403,
            _("Request refused"),
            _("Please sign in again and change the entry once more."),
        )
    # Show the current version: after a conflict the person sees what is stored now.
    current = await _find(request, session, module, group, entry.id)
    shown = current if isinstance(current, MemoryEntry) else entry
    page = await _client(request).items_page(session, module, group, limit=memory.PAGE_SIZE)
    module_title = pick(module.title, lang)
    if result.status == "invalid":
        status, error, notice = 422, _reason(result, limit, _), None
    elif result.status == "stale":
        status, error = 409, ""
        notice = states.Notice(
            "warning",
            _("This entry was changed elsewhere in the meantime."),
            _("Nothing was saved."),
            _("Check the current wording and change it again."),
            result.correlation_id,
        )
    elif result.status == "not_now":
        status, error = 409, ""
        notice = states.Notice(
            "warning",
            _("This entry can no longer be changed. Nothing was saved."),
            "",
            "",
            result.correlation_id,
        )
    else:
        status, error = WRITE_STATUS.get(result.status, 502), ""
        notice = states.for_write(result, lang, module_title, _) or states.stopped(
            lang, module_title, writing=True, correlation_id=result.correlation_id
        )
    return _list_page(
        request,
        session,
        status_code=status,
        source=source,
        page=page,
        first=shown,
        edit=shown.can_update,
        typed=text,
        error=error,
        notice=notice,
    )


# -- deleting one entry ---------------------------------------------------------------


def _dialog_labels(lang: str) -> dict[str, str]:
    return {
        "integration": states.pattern(lang, "confirm_integration"),
        "function": states.pattern(lang, "confirm_function"),
        "object": states.pattern(lang, "confirm_object"),
        "cancel": states.pattern(lang, "cancel"),
    }


@router.get("/memory/{entry_id}/delete")
async def delete_confirm(request: Request, entry_id: str) -> Response:
    """Pattern 5 as its own page: the entry named by its first 120 characters (MF-14)."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    found = await _entry(request, session, entry_id)
    if isinstance(found, Response):
        return found
    _module, _group, entry = found
    if not entry.can_delete:
        return not_found_page(request)
    sentence = _("“%(entry)s” will be deleted for good. The assistant will not use it again.")
    response = render(
        request,
        "confirm.html",
        session,
        title=_("Delete entry?"),
        final="muster_5",
        integration="",
        function="",
        object=entry.name,
        sentence=sentence % {"entry": entry.name},
        action=f"/memory/{entry.id}/delete",
        back=_page(request, session),
        hidden={"_etag": entry.etag} if entry.etag else {},
        labels={**_dialog_labels(lang), "submit": _("Delete for good")},
    )
    return _no_store(response)


@router.post("/memory/{entry_id}/delete")
async def delete_entry(request: Request, entry_id: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    values = await read_form(request, session, DELETE_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    found = await _entry(request, session, entry_id)
    if isinstance(found, Response):
        return found
    module, group, entry = found
    if not entry.can_delete:
        return not_found_page(request)
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(f"/memory/{entry.id}/delete", 303)
    seen = values.get("_etag", "")
    if entry.etag is not None and not ETAG.fullmatch(seen):
        return error_page(request, 400, _("Error"), _("The request failed."))
    # The version the dialog named, not the one just read: a change in between is a conflict.
    # An entry without a version names none; the module refuses a step without one.
    item = Item(entry.id, "active", {}, seen if entry.etag is not None else None)
    result = await _client(request).operate_item(
        session, module, group, item, operation="delete", values={}
    )
    if result.status == "ok":
        session.flash[PAGE] = {"kind": "deleted", "cid": result.correlation_id}
        return RedirectResponse(_page(request, session), 303)
    if result.status == "forbidden":
        return not_found_page(request)
    module_title = pick(module.title, lang)
    if result.status == "stale":
        notice = states.Notice(
            "warning",
            _("This entry was changed elsewhere in the meantime."),
            _("Nothing was deleted."),
            _("Check the current wording and delete it again if you wish."),
            result.correlation_id,
        )
        status = 409
    else:
        status = WRITE_STATUS.get(result.status, 409 if result.status == "not_now" else 502)
        notice = states.for_write(result, lang, module_title, _) or states.stopped(
            lang, module_title, writing=True, correlation_id=result.correlation_id
        )
    page = await _client(request).items_page(session, module, group, limit=memory.PAGE_SIZE)
    return _list_page(
        request, session, status_code=status, source=(module, group), page=page, notice=notice
    )
