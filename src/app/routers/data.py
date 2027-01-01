"""'Meine Daten': what the platform knows about me (MF-30, MF-31, MF-32).

The overview asks every connected module for its summary (categories with
count, purpose and retention, no content) and shows how each category is
deleted. The export streams one ZIP built per request. A module that does not
answer and every service without an overview are named, so neither the page
nor the archive claims completeness.

Both exports hold content from data class 'personal' on, so each one needs a
sign-in at most five minutes old (ME-33 in the wording of Ä-24, MF-20): they
start from a confirmation form, never from a plain link, and run through
`fresh.gate`.

Per module (`/data/{module_name}`) every category shows its route of deletion
(MF-32): a category the person deletes herself runs through a fresh sign-in and
a pattern 5 confirmation to the module's `erasure_endpoint` and ends with the
module's receipt; a category deleted on request is registered in the module,
and the area shows the prepared text with the installation's contact; where the
module offers no route, the same text guides to the contact and the area sends
nothing. Memory and reminders are deleted on their own pages, never by a second
way. The module checks every call itself; the area only offers what the
declaration names.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse

from app.auth import fresh
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core import memory_place, states
from app.core.export import memory_export, stream_export
from app.core.modules import (
    REQUEST_KINDS,
    Category,
    ModuleClient,
    Summary,
    WriteResult,
    request_note,
)
from app.core.registry import DataCategory, Group, Module, Registry, surface_of
from app.core.text import pick
from app.i18n import gettext_for
from app.routers.platform_memory_page import forget_waiting
from app.web import (
    contact_name,
    contact_of,
    error_page,
    lang_of,
    mailto,
    not_found_page,
    render,
    require_session,
    shown,
    time_zone_of,
    translator,
)

router = APIRouter()
# The confirmation form: its token and, after a fresh sign-in, the ticket.
FORM_FIELDS = frozenset({"csrf_token", "ticket"})
MAX_FIELD = 128
# The pattern 5 form of a deletion and the form of a request (MF-32).
ERASE_FIELDS = frozenset({"csrf_token", "ticket", "_confirmed"})
REQUEST_FIELDS = frozenset({"csrf_token", "kind", "note"})
NOTE_FIELD_MAX = 4000
CATEGORY_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MODULE_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# Categories the person deletes on their own page (ME-11, KE-04): id -> group role.
OWN_PAGE = {"memory": "memory", "memory_entries": "memory", "reminders": "reminders"}


async def _confirmed(request: Request, session: Session) -> str | Response:
    """The ticket of a valid confirmation form (may be empty), else the refusal."""
    _ = translator(request)
    form = await request.form(max_files=0, max_fields=len(FORM_FIELDS))
    values = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    if (
        set(form.keys()) - FORM_FIELDS
        or len(values) != len(form.multi_items())
        or any(len(v) > MAX_FIELD for v in values.values())
        or not csrf_ok(request, session, values.get("csrf_token", ""))
    ):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    return values.get("ticket", "")


def _confirm_page(request: Request, session: Session, action_id: str, ticket: str) -> Response:
    action = fresh.ACTIONS[action_id]
    waiting = bool(ticket) and fresh.waiting(session, action.id, ticket)
    _ = gettext_for(lang_of(request, session))
    return render(
        request,
        "confirm_export.html",
        session,
        # Both exports start on "Meine Daten": the way back leads there.
        crumbs=[{"label": _("My data"), "href": "/data"}, {"label": _(action.label)}],
        action_label=action.label,
        run={"export_all": "/data/export.zip", "export_memory": "/memory/export.json"}[action.id],
        cancel=action.origin,
        ticket=ticket if waiting else "",
        memory=action.id == "export_memory",
    )


def _branding(request: Request) -> tuple[str, str | None]:
    """The installation's name and its data protection contact, from the catalog."""
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    branding = (catalog.branding if catalog is not None else None) or {}
    contact = branding.get("contact")
    name = contact.get("name") if isinstance(contact, Mapping) else None
    installation = branding.get("name")
    return (
        installation
        if isinstance(installation, str) and installation
        else request.app.state.settings.installation_name,
        name if isinstance(name, str) and name else None,
    )


def erasure_of(module: Module, category: Category) -> str:
    """The deletion route of a category: its own in the declaration, else the module's."""
    declared = next((c for c in module.data.categories if c.id == category.id), None)
    return declared.erasure if declared is not None else module.data.erasure


def notice(request: Request, session: Session, origin: str) -> str:
    """The notice left for a start page, once, in the person's language."""
    msgid = session.flash.pop(origin, None)
    return gettext_for(lang_of(request, session))(msgid) if isinstance(msgid, str) else ""


def _cell(text: str = "", action: str = "", href: str = "", danger: bool = False) -> dict[str, Any]:
    """One cell of a module's table: a sentence and at most one action."""
    return {"text": text, "action": action, "href": href, "danger": danger}


def _collapse(rows: list[dict[str, Any]], fields: list[tuple[str, str]]) -> dict[str, Any]:
    """The table of a module ("Meine Daten" and the module's page, `_data_table.html`).

    Kind of data, count and purpose are always columns. Every further field is a column
    only when its sentence or action differs between the categories; else it is one line
    below the table, with the action once, or once per category where it leads to a page
    of its own.
    """
    columns: list[dict[str, str]] = []
    lines: list[dict[str, Any]] = []
    for key, label in fields:
        cells = [r[key] for r in rows]
        if len({(c["text"], c["action"], c["danger"]) for c in cells}) > 1:
            columns.append({"key": key, "label": label})
        elif cells:
            first = cells[0]
            each = (
                [(r["title"], c["href"]) for r, c in zip(rows, cells, strict=True)]
                if first["action"] and len({c["href"] for c in cells}) > 1
                else []
            )
            lines.append({**first, "key": key, "label": label, "each": each})
    return {"rows": rows, "columns": columns, "lines": lines}


def _deletion_texts(_: Callable[[str], str]) -> dict[str, str]:
    return {
        "self": _("You can delete this data yourself."),
        "request": _("The data protection contact deletes this data on request."),
        "none": _("Kept according to the retention rule; cannot be deleted on request."),
    }


def _base_row(c: Category, lang: str, _: Callable[[str], str]) -> dict[str, Any]:
    return {
        "title": shown(pick(c.title, lang)),
        "count": str(c.count),
        "purpose": shown(pick(c.purpose, lang)) if c.purpose else _("not stated"),
        "retention": _cell(shown(pick(c.retention, lang)) if c.retention else _("not stated")),
    }


def _erases(module: Module, modes: list[str]) -> bool:
    """False when no category is deleted, neither by the person nor on request: the
    module keeps business records, which the person edits in the module itself."""
    return any(m != "none" for m in modes) if modes else module.data.erasure != "none"


def _records_table(
    categories: list[Category], lang: str, _: Callable[[str], str], *, anchors: bool = False
) -> dict[str, Any]:
    """The table of a module of business records: kind of data, count and purpose only.

    The person edits these records in the module itself; they are neither corrected nor
    deleted on request, so no further field or line is shown, on either page.
    """
    rows = [
        {**_base_row(c, lang, _), **({"anchor": f"c-{c.id}"} if anchors else {})}
        for c in categories
    ]
    return {"rows": rows, "columns": [], "lines": [], "erases": False}


def _open_link(
    request: Request, module: Module, lang: str, _: Callable[[str], str]
) -> dict[str, Any] | None:
    """A link into the module's own surface, when the catalog names one."""
    cache = request.app.state.registry
    surface = surface_of(cache.catalog.get() if cache.catalog is not None else None, module)
    if surface is None:
        return None
    return {
        "label": _("Open in %(module)s") % {"module": shown(pick(module.title, lang))},
        "href": surface.public_url,
        "new_tab": surface.opens_in == "new_tab",
    }


def _categories(summary: Summary, lang: str, _: Callable[[str], str]) -> dict[str, Any]:
    """The table of a module on "Meine Daten": retention and deletion route as text."""
    if summary.state != "ok":
        return {"rows": [], "columns": [], "lines": [], "erases": True}
    texts = _deletion_texts(_)
    modes = [erasure_of(summary.module, c) for c in summary.categories]
    if not _erases(summary.module, modes):
        return _records_table(summary.categories, lang, _)
    rows = [
        {**_base_row(c, lang, _), "deletion": _cell(texts.get(mode, texts["none"]))}
        for c, mode in zip(summary.categories, modes, strict=True)
    ]
    fields = [("retention", _("Retention")), ("deletion", _("Deletion"))]
    return {**_collapse(rows, fields), "erases": True}


@router.get("/data")
async def data(request: Request) -> Response:
    session = require_session(request)
    registry: Registry = request.app.state.registry.get()
    client: ModuleClient = request.app.state.modules
    summaries: list[Summary] = list(
        await asyncio.gather(*(client.summary(session, m) for m in registry.modules))
    )
    for s in summaries:
        if s.state == "forbidden":
            session.hidden_modules.add(s.module.module)
    visible = [s for s in summaries if s.state != "forbidden"]
    _installation, contact = _branding(request)
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    return render(
        request,
        "data.html",
        session,
        cards=[
            {
                "summary": s,
                **_categories(s, lang, _),
                "open": _open_link(request, s.module, lang, _),
            }
            for s in visible
        ],
        not_connected=registry.not_connected,
        # Without a contact point the kit's general wording ("Ihre Ansprechstelle").
        contact=contact or contact_name(request, lang),
        notice=notice(request, session, "/data"),
    )


@router.get("/data/export")
async def export_page(request: Request, ticket: str = "") -> Response:
    session = require_session(request)
    return _confirm_page(request, session, "export_all", ticket[:MAX_FIELD])


@router.get("/data/export.zip")
async def export_link(request: Request) -> Response:
    """An old link or bookmark: the export starts from its confirmation only."""
    require_session(request)
    return RedirectResponse("/data/export", 303)


@router.post("/data/export.zip")
async def export(request: Request) -> Response:
    session = require_session(request)
    ticket = await _confirmed(request, session)
    if isinstance(ticket, Response):
        return ticket
    stand_in = fresh.gate(request, session, "export_all", ticket)
    if stand_in is not None:
        return stand_in
    fresh.carried_out(request, session, "export_all")
    registry: Registry = request.app.state.registry.get()
    client: ModuleClient = request.app.state.modules
    installation, contact = _branding(request)
    name = time.strftime("papaia-meine-daten-%Y-%m-%d.zip")
    return StreamingResponse(
        stream_export(
            client,
            session,
            registry,
            installation=installation,
            contact=contact,
            limit_bytes=request.app.state.settings.max_export_bytes,
        ),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/memory/export")
async def memory_export_page(request: Request, ticket: str = "") -> Response:
    session = require_session(request)
    return _confirm_page(request, session, "export_memory", ticket[:MAX_FIELD])


@router.post("/memory/export.json")
async def memory_export_file(request: Request) -> Response:
    session = require_session(request)
    ticket = await _confirmed(request, session)
    if isinstance(ticket, Response):
        return ticket
    stand_in = fresh.gate(request, session, "export_memory", ticket)
    if stand_in is not None:
        return stand_in
    registry: Registry = request.app.state.registry.get()
    client: ModuleClient = request.app.state.modules
    document = await memory_export(client, session, registry)
    if document is None:
        return fresh.refused_by_module(request, session, "export_memory")
    fresh.carried_out(request, session, "export_memory")
    name = time.strftime("gedaechtnis-%Y-%m-%d.json")
    return Response(
        json.dumps(document, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "no-store",
        },
    )


# -- correction and deletion per module (MF-32) -----------------------------------------


@dataclass(frozen=True)
class Row:
    """One category of a module with what the person can do about it."""

    category: Category
    mode: str  # self | request | none
    # The module's own route (version 2), or None: then a request is only guided.
    declared: DataCategory | None
    # The page where the category is deleted instead (memory, reminders).
    page: Group | None
    # Every category of the module is `none`: business records the person edits in
    # the module itself; no correction or deletion is requested here.
    records: bool = False
    # The person corrects the category on a page of the area and erases it here.
    correct_here: bool = False

    @property
    def erasable(self) -> bool:
        """The person deletes the category here herself."""
        d = self.declared
        return self.page is None and d is not None and d.erasure == "self" and bool(d.endpoint)

    @property
    def registered(self) -> bool:
        """The module registers a request of this category."""
        d = self.declared
        return self.page is None and d is not None and d.erasure == "request" and bool(d.endpoint)

    def offers(self, kind: str) -> bool:
        """A request of `kind` (registered or guided) fits this category."""
        if self.records or self.page is not None or kind not in REQUEST_KINDS:
            return False
        if self.correct_here:
            # The person changes these entries herself; there is nothing to request.
            return False
        if kind == "erasure":
            return self.mode == "request" or (self.mode == "self" and not self.erasable)
        return True


def _own_page(module: Module, category_id: str) -> Group | None:
    if memory_place.is_own(module):
        # The whole memory of the platform (entries, suggestions, earlier versions) is
        # erased here; its page deletes entries only.
        return None
    role = OWN_PAGE.get(category_id)
    return next((g for g in module.groups if role is not None and g.role == role), None)


def _rows(summary: Summary) -> list[Row]:
    module = summary.module
    declared = {c.id: c for c in module.data.categories}
    modes = [erasure_of(module, c) for c in summary.categories]
    records = not _erases(module, modes)
    return [
        Row(
            c,
            mode,
            declared.get(c.id),
            _own_page(module, c.id),
            records,
            memory_place.is_own(module),
        )
        for c, mode in zip(summary.categories, modes, strict=True)
    ]


async def _module_rows(
    request: Request, session: Session, module_name: str
) -> tuple[Summary, list[Row]] | Response:
    """The person's summary of one module; not found when unknown, hidden or refused."""
    registry: Registry = request.app.state.registry.get()
    module = next(
        (m for m in registry.modules if m.module == module_name and MODULE_NAME.match(module_name)),
        None,
    )
    if module is None or module.module in session.hidden_modules:
        return not_found_page(request)
    client: ModuleClient = request.app.state.modules
    summary = await client.summary(session, module)
    if summary.state == "forbidden":
        session.hidden_modules.add(module.module)
        return not_found_page(request)
    return summary, _rows(summary) if summary.state == "ok" else []


async def _category(
    request: Request, session: Session, module_name: str, category_id: str
) -> tuple[Summary, Row] | Response:
    if not CATEGORY_ID.match(category_id):
        return not_found_page(request)
    found = await _module_rows(request, session, module_name)
    if isinstance(found, Response):
        return found
    summary, rows = found
    if summary.state == "unreachable":
        return _module_page(request, session, summary, rows, status_code=503)
    row = next((r for r in rows if r.category.id == category_id), None)
    return (summary, row) if row is not None else not_found_page(request)


def _today(lang: str, time_zone: str) -> str:
    today = dt.datetime.now(dt.UTC).astimezone(ZoneInfo(time_zone)).date()
    return today.strftime("%d.%m.%Y") if lang == "de" else today.isoformat()


def request_text(
    _: Callable[[str], str],
    *,
    kind: str,
    category: str,
    module: str,
    date: str,
    name: str,
    receipt_id: str | None,
) -> str:
    """The prepared request (MF-32): module, category and date; the id where registered."""
    what = _("deletion") if kind == "erasure" else _("correction")
    text = _(
        "I request the %(what)s of my data of the category “%(category)s” in %(module)s. "
        "Date: %(date)s."
    ) % {"what": what, "category": category, "module": module, "date": date}
    if receipt_id:
        text += " " + _("Request id: %(id)s.") % {"id": receipt_id}
    return f"{text} {name}".strip()


def _module_table(
    module: Module, rows: list[Row], addon_memory: str, lang: str, _: Callable[[str], str]
) -> dict[str, Any]:
    """The table of the module's page: retention, deletion and correction with their actions."""
    texts = _deletion_texts(_)
    modes = [r.mode for r in rows]
    if not _erases(module, modes):
        return _records_table([r.category for r in rows], lang, _, anchors=True)
    out = []
    for r in rows:
        c = r.category
        base = f"/data/{module.module}/{c.id}"
        if r.page is not None:
            page = addon_memory if r.page.role == "memory" else f"/m/{module.module}/{r.page.id}"
            opened = _("Open “%(page)s”") % {"page": pick(r.page.title, lang)}
            deletion = _cell(_("You delete these entries on their own page."), opened, page)
            correction = _cell("", _("Correct"), page)
        else:
            if r.erasable and c.count == 0:
                # Nothing kept: no red button for an empty category.
                deletion = _cell(texts["self"])
            elif r.erasable:
                deletion = _cell(texts["self"], _("Delete"), f"{base}/erase", danger=True)
            elif r.mode == "self":
                elsewhere = _("This module offers no deletion through this area.")
                deletion = _cell(
                    f"{texts['self']} {elsewhere}",
                    _("Request deletion"),
                    f"{base}/request?kind=erasure",
                )
            elif r.mode == "request":
                deletion = _cell(
                    texts["request"], _("Request deletion"), f"{base}/request?kind=erasure"
                )
            else:
                deletion = _cell(texts["none"])
            correction = (
                _cell("", _("Correct"), "/memory/mine")
                if r.correct_here
                else _cell("", _("Request correction"), f"{base}/request?kind=rectification")
            )
        out.append(
            {
                **_base_row(c, lang, _),
                "anchor": f"c-{c.id}",
                "deletion": deletion,
                "correction": correction,
            }
        )
    fields = [
        ("retention", _("Retention")),
        ("deletion", _("Deletion")),
        ("correction", _("Correction")),
    ]
    return {**_collapse(out, fields), "erases": True}


def _module_page(
    request: Request,
    session: Session,
    summary: Summary,
    rows: list[Row],
    *,
    status_code: int = 200,
) -> Response:
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    origin = f"/data/{summary.module.module}"
    flashed = session.flash.pop(origin, None)
    notice: states.Notice | None = None
    receipt: dict[str, str] | None = None
    if isinstance(flashed, str):
        notice = states.Notice("info", _(flashed))
    elif isinstance(flashed, states.Notice):
        notice = flashed
    elif isinstance(flashed, dict):
        receipt = flashed
    name, mail = contact_of(request)
    if receipt is not None and receipt.get("text"):
        receipt = {**receipt, "mailto": mailto(mail, receipt["subject"], receipt["text"]) or ""}
    if summary.state == "unreachable":
        notice = notice or states.Notice(
            "warning",
            _("%(module)s is currently unreachable. The overview is therefore incomplete.")
            % {"module": pick(summary.module.title, lang)},
        )
    return render(
        request,
        "data_module.html",
        session,
        status_code,
        module=summary.module,
        state=summary.state,
        table=_module_table(
            summary.module,
            rows,
            memory_place.addon_page(request.app.state.registry.get(), session.hidden_modules),
            lang,
            _,
        ),
        notice=notice,
        receipt=receipt,
        contact=name,
        crumbs=[
            {"label": _("My data"), "href": "/data"},
            {"label": pick(summary.module.title, lang)},
        ],
    )


@router.get("/data/{module_name}")
async def data_module(request: Request, module_name: str) -> Response:
    session = require_session(request)
    found = await _module_rows(request, session, module_name)
    if isinstance(found, Response):
        return found
    summary, rows = found
    return _module_page(
        request, session, summary, rows, status_code=503 if summary.state == "unreachable" else 200
    )


def _target(module_name: str, category_id: str) -> dict[str, str]:
    return {"module_name": module_name, "category_id": category_id}


@router.get("/data/{module_name}/{category_id}/erase")
async def erase_confirm(
    request: Request, module_name: str, category_id: str, ticket: str = ""
) -> Response:
    """Pattern 5 with the number of entries (MF-32, PLT-62)."""
    session = require_session(request)
    found = await _category(request, session, module_name, category_id)
    if isinstance(found, Response):
        return found
    summary, row = found
    if not row.erasable:
        return not_found_page(request)
    lang = lang_of(request, session)
    action = fresh.ACTIONS["erase_category"]
    target = _target(module_name, category_id)
    ticket = ticket[:MAX_FIELD]
    waiting = bool(ticket) and fresh.waiting(session, action.key(target), ticket)
    title = pick(row.category.title, lang)
    return render(
        request,
        "data_erase.html",
        session,
        title=states.pattern(lang, "destructive_title", object=title),
        category=title,
        module_title=pick(summary.module.title, lang),
        count=row.category.count,
        action=f"/data/{module_name}/{category_id}/erase",
        back=f"/data/{module_name}",
        ticket=ticket if waiting else "",
        labels={
            "cancel": states.pattern(lang, "cancel"),
            "submit": states.pattern(lang, "delete"),
        },
    )


async def _form(
    request: Request, session: Session, fields: frozenset[str], limit: int = MAX_FIELD
) -> dict[str, str] | Response:
    """The fields of a form of this page, each once; else the refusal (403)."""
    _ = translator(request)
    form = await request.form(max_files=0, max_fields=len(fields))
    items = form.multi_items()
    values = {k: v for k, v in items if isinstance(v, str)}
    if (
        set(form.keys()) - fields
        or len(values) != len(items)
        or any(len(v) > limit for v in values.values())
        or not csrf_ok(request, session, values.get("csrf_token", ""))
    ):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    return values


def _refused(request: Request, session: Session, summary: Summary, result: WriteResult) -> Response:
    """The message of a refused deletion or request on the module page (MF-09)."""
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    module = pick(summary.module.title, lang)
    notice = states.for_write(result, lang, module, _) or states.stopped(
        lang, module, writing=True, correlation_id=result.correlation_id
    )
    session.flash[f"/data/{summary.module.module}"] = notice
    return RedirectResponse(f"/data/{summary.module.module}", 303)


@router.post("/data/{module_name}/{category_id}/erase")
async def erase(request: Request, module_name: str, category_id: str) -> Response:
    session = require_session(request)
    values = await _form(request, session, ERASE_FIELDS)
    if isinstance(values, Response):
        return values
    found = await _category(request, session, module_name, category_id)
    if isinstance(found, Response):
        return found
    summary, row = found
    if not row.erasable or row.declared is None:
        return not_found_page(request)
    path = f"/data/{module_name}/{category_id}/erase"
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(path, 303)
    target = _target(module_name, category_id)
    stand_in = fresh.gate(request, session, "erase_category", values.get("ticket", ""), target)
    if stand_in is not None:
        return stand_in
    client: ModuleClient = request.app.state.modules
    result = await client.erase(session, summary.module, row.declared)
    if result.status == "step_up":
        return fresh.refused_by_module(request, session, "erase_category", target)
    if memory_place.is_own(summary.module):
        forget_waiting(request, session)
    if result.status != "ok":
        return _refused(request, session, summary, result)
    session.flash[f"/data/{module_name}"] = {
        "kind": "erased",
        "category": row.category.title,
        "deleted": str(result.deleted or 0),
        "receipt_id": result.receipt_id or "",
    }
    return RedirectResponse(f"/data/{module_name}", 303)


@router.get("/data/{module_name}/{category_id}/request")
async def request_page(
    request: Request, module_name: str, category_id: str, kind: str = ""
) -> Response:
    """A request: registered in the module (pattern 4) or, without a route, guided."""
    session = require_session(request)
    found = await _category(request, session, module_name, category_id)
    if isinstance(found, Response):
        return found
    summary, row = found
    if not row.offers(kind):
        return not_found_page(request)
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    category, module = pick(row.category.title, lang), pick(summary.module.title, lang)
    registered = row.registered
    text = subject = ""
    if not registered:
        text = request_text(
            _,
            kind=kind,
            category=category,
            module=module,
            date=_today(lang, time_zone_of(request, session)),
            name=session.name,
            receipt_id=None,
        )
        subject = _subject(_, kind, module)
    name, mail = contact_of(request)
    return render(
        request,
        "data_request.html",
        session,
        kind=kind,
        category=category,
        module_title=module,
        registered=registered,
        action=f"/data/{module_name}/{category_id}/request",
        back=f"/data/{module_name}",
        text=text,
        mailto=mailto(mail, subject, text) if text else None,
        contact=name,
        note_max=2000,
    )


def _subject(_: Callable[[str], str], kind: str, module: str) -> str:
    if kind == "erasure":
        return _("Request for deletion: %(module)s") % {"module": module}
    return _("Request for correction: %(module)s") % {"module": module}


@router.post("/data/{module_name}/{category_id}/request")
async def request_post(request: Request, module_name: str, category_id: str) -> Response:
    session = require_session(request)
    values = await _form(request, session, REQUEST_FIELDS, NOTE_FIELD_MAX)
    if isinstance(values, Response):
        return values
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    kind = values.get("kind", "")
    # Line breaks of the text field become spaces; the note is plain text of the contract.
    note = " ".join(values.get("note", "").replace("\r", "\n").split("\n")).strip()
    if kind not in REQUEST_KINDS or not request_note(note):
        return error_page(
            request,
            422,
            _("Please check the note."),
            _("The note may hold at most 2000 characters of plain text, without links or markup."),
        )
    found = await _category(request, session, module_name, category_id)
    if isinstance(found, Response):
        return found
    summary, row = found
    if not row.registered or row.declared is None or not row.offers(kind):
        return not_found_page(request)
    client: ModuleClient = request.app.state.modules
    result = await client.erase(session, summary.module, row.declared, kind=kind, note=note or None)
    if result.status != "ok":
        return _refused(request, session, summary, result)
    category, module = pick(row.category.title, lang), pick(summary.module.title, lang)
    session.flash[f"/data/{module_name}"] = {
        "kind": "requested",
        "receipt_id": result.receipt_id or "",
        "subject": _subject(_, kind, module),
        "text": request_text(
            _,
            kind=kind,
            category=category,
            module=module,
            date=_today(lang, time_zone_of(request, session)),
            name=session.name,
            receipt_id=result.receipt_id,
        ),
    }
    return RedirectResponse(f"/data/{module_name}", 303)
