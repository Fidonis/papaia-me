"""'Meine Anbindungen' (`/integrations`, MF-16): one card per connection of the catalog.

The page reads; it writes nothing and grants nothing. The rights shown are the
connection's own answer for the person in the token (ME-15); the connection
checks them again on every request it serves.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.connections import Access, ConnectionReader, State, connections_of
from app.web import render, require_session

router = APIRouter()


@router.get("/integrations")
async def integrations(request: Request) -> Response:
    session = require_session(request)
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    reader: ConnectionReader = request.app.state.connections
    cards = await reader.cards(session, connections_of(catalog) if catalog is not None else [])
    branding = (catalog.branding if catalog is not None else None) or {}
    contact = (branding.get("contact") or {}).get("name") or ""
    return render(
        request,
        "connections.html",
        session,
        cards=cards,
        contact=contact,
        State=State,
        Access=Access,
    )
