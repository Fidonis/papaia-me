"""'Aktivität' (`/activity`, MF-18, GV-31): what was done in the person's name and
who looked into the audit log about her.

Read only: the page changes nothing and writes no audit row. The person is never
a parameter; both sources answer for the `sub` of the token alone (ME-32,
ME-34-A1). The two parameters are checked at the boundary, anything else is
refused.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from papaia_kit.ui.formats import format_moment

from app.core import states
from app.core.activity import DEFAULT_PERIOD, PERIODS, AuditReader, AuditReads, Entry
from app.core.modules import ModuleClient
from app.core.registry import Module, Registry
from app.core.text import pick
from app.i18n import gettext_for
from app.web import error_page, lang_of, render, require_session

router = APIRouter()
QUERY_FIELDS = frozenset({"module", "days"})
MAX_VALUE = 64


def action_labels(_: Callable[[str], str]) -> dict[str, str]:
    """The sentence for each `action` of contract 2 (Activity)."""
    return {
        "replace": _("Settings saved"),
        "create": _("Entry added"),
        "update": _("Entry changed"),
        "delete": _("Entry deleted"),
        "end": _("Ended"),
        "renew": _("Renewed"),
        "delete_all": _("All entries deleted"),
        "undo": _("Undone"),
        "erase": _("Data deleted"),
        "request": _("Deletion requested"),
    }


def _what(entry: Entry, labels: dict[str, str], lang: str) -> str:
    action = labels[entry.action]
    titles = {g.id: g.title for g in entry.module.groups}
    if entry.key in titles:
        return f"{pick(titles[entry.key], lang)}: {action}"
    return action


def _moment(value: dt.datetime, lang: str) -> Any:
    return format_moment(value, kind="log", lang=lang, time_zone=states.TIME_ZONE)


def _query(request: Request, visible: list[Module]) -> tuple[str, int] | None:
    """(module, days) of a valid query, else None."""
    items = request.query_params.multi_items()
    names = [k for k, _v in items]
    if set(names) - QUERY_FIELDS or len(names) != len(set(names)):
        return None
    if any(len(v) > MAX_VALUE for _k, v in items):
        return None
    params = dict(items)
    chosen = params.get("module", "")
    if chosen and chosen not in {m.module for m in visible}:
        return None
    raw_days = params.get("days", str(DEFAULT_PERIOD))
    if raw_days not in {str(p) for p in PERIODS}:
        return None
    return chosen, int(raw_days)


@router.get("/activity")
async def activity(request: Request) -> Response:
    session = require_session(request)
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    registry: Registry = request.app.state.registry.get()
    visible = [m for m in registry.modules if m.module not in session.hidden_modules]
    query = _query(request, visible)
    if query is None:
        return error_page(request, 400, _("Error"), _("The request failed."))
    chosen, days = query
    client: ModuleClient = request.app.state.modules
    reader: AuditReader = request.app.state.audit_reads
    asked = [m for m in visible if not chosen or m.module == chosen]
    results, audit = await asyncio.gather(
        asyncio.gather(*(client.activity(session, m) for m in asked)),
        reader.reads(session),
    )
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    labels = action_labels(_)
    entries: list[Entry] = []
    without: list[str] = []
    unreachable: list[str] = []
    for result in results:
        title = pick(result.module.title, lang)
        if result.state == "forbidden":
            session.hidden_modules.add(result.module.module)
        elif result.state == "none":
            without.append(title)
        elif result.state == "unreachable":
            unreachable.append(title)
        else:
            entries += [e for e in result.entries if e.time >= since]
    entries.sort(key=lambda e: e.time, reverse=True)
    rows = []
    for e in entries:
        when = _moment(e.time, lang)
        rows.append(
            {
                "iso": when.iso,
                "when": f"{when.date} {when.time}",
                "where": pick(e.module.title, lang),
                "what": _what(e, labels, lang),
                "who": _("You"),
                "reference": e.reference,
            }
        )
    return render(
        request,
        "activity.html",
        session,
        rows=rows,
        without=", ".join(without),
        unreachable=unreachable,
        reads=_reads(audit, since, lang),
        audit_state=audit.state,
        modules=[{"id": m.module, "title": pick(m.title, lang)} for m in visible],
        chosen=chosen,
        days=days,
        periods=PERIODS,
    )


def _reads(audit: AuditReads, since: dt.datetime, lang: str) -> list[str]:
    """One sentence per read with a person filter (GV-31, wording verbatim), newest first."""
    _ = gettext_for(lang)
    sentence = _(
        "On %(date)s at %(time)s a person with the auditor role viewed your events "
        "from %(start)s to %(end)s. A second person confirmed this. The contents of your "
        "work are not stored in the audit log."
    )
    out = []
    for read in sorted(audit.reads, key=lambda r: r.time, reverse=True):
        if read.time < since:
            continue
        at = _moment(read.time, lang)
        out.append(
            sentence
            % {
                "date": at.date,
                "time": at.time,
                "start": _moment(read.start, lang).date,
                "end": _moment(read.end, lang).date,
            }
        )
    return out
