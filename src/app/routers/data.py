"""'Meine Daten': what the platform knows about me (concept 3.5).

The overview asks every connected module for its summary (categories and
counts, no content). The export streams one ZIP built per request. Services
that do not take part are named, so the page never claims completeness.
"""

from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse

from app.core.export import stream_export
from app.core.modules import ModuleClient, Summary
from app.core.registry import Registry
from app.web import render, require_session

router = APIRouter()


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
    )


@router.get("/data/export.zip")
async def export(request: Request) -> Response:
    session = require_session(request)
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
