"""'Meine Daten': what the platform knows about me (concept 3.5).

The overview asks every connected module for its summary (categories and
counts, no content). The export streams one ZIP built per request. Services
that do not take part are named, so the page never claims completeness.

Both exports hold content from data class 'personal' on, so each one needs a
sign-in at most five minutes old (ME-33 in the wording of Ä-24, MF-20): they
start from a confirmation form, never from a plain link, and run through
`fresh.gate`.
"""

from __future__ import annotations

import asyncio
import json
import time

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse

from app.auth import fresh
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core.export import memory_export, stream_export
from app.core.modules import ModuleClient, Summary
from app.core.registry import Registry
from app.i18n import gettext_for
from app.web import error_page, lang_of, render, require_session, translator

router = APIRouter()
# The confirmation form: its token and, after a fresh sign-in, the ticket.
FORM_FIELDS = frozenset({"csrf_token", "ticket"})
MAX_FIELD = 128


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
    return render(
        request,
        "confirm_export.html",
        session,
        active="data",
        action_label=action.label,
        run={"export_all": "/data/export.zip", "export_memory": "/memory/export.json"}[action.id],
        cancel=action.origin,
        ticket=ticket if waiting else "",
        memory=action.id == "export_memory",
    )


def notice(request: Request, session: Session, origin: str) -> str:
    """The notice left for a start page, once, in the person's language."""
    msgid = session.flash.pop(origin, None)
    return gettext_for(lang_of(request, session))(msgid) if isinstance(msgid, str) else ""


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
    shown = [s for s in summaries if s.state != "forbidden"]
    return render(
        request,
        "data.html",
        session,
        active="data",
        summaries=shown,
        not_connected=registry.not_connected,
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
    name = time.strftime("meine-daten-%Y-%m-%d.zip")
    return StreamingResponse(
        stream_export(client, session, registry),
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
