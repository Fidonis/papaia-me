"""'Aktivität' (`/activity`, MF-18, GV-31): what was done in the person's name and
who looked into the audit log about her.

The list merges the modules' own `data.activity` entries with the person's
operations from `papaia-audit` (`/v1/me/operations`, papaia-kit#105), newest
first; an operation with the `correlation_id` of a module entry is the same
change and is not shown twice. Operations carry catalog ids, not modules of
the registry, so a filter by module leaves them out.

Read only: the page changes nothing and writes no audit row. The person is never
a parameter; both sources answer for the `sub` of the token alone (ME-32,
ME-34-A1). The two parameters are checked at the boundary, anything else is
refused.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from papaia_kit.catalog import Catalog
from papaia_kit.ui.formats import format_moment

from app.core import states
from app.core.activity import (
    DEFAULT_PERIOD,
    PERIODS,
    AuditOperations,
    AuditReader,
    AuditReads,
    Entry,
    Operation,
)
from app.core.modules import ModuleClient
from app.core.registry import Module, Registry
from app.core.text import pick
from app.i18n import gettext_for
from app.web import error_page, lang_of, render, require_session, shown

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


def operation_labels(_: Callable[[str], str]) -> tuple[dict[str, str], dict[str, str]]:
    """The words for `effect` and `result` of an operation (papaia-kit#105)."""
    effects = {"write": _("Changed"), "send": _("Sent"), "delete": _("Deleted")}
    results = {"allowed": _("done"), "denied": _("refused"), "error": _("failed")}
    return effects, results


def operation_names(catalog: Catalog | None, op: Operation, lang: str) -> tuple[str, str]:
    """Titles of the catalog entry and its operation in the person's language; the ids
    where the catalog no longer lists them."""
    entry = catalog.entry(op.catalog_id) if catalog is not None else None
    if entry is None:
        return op.catalog_id, op.operation
    where = pick(entry.data.get("title") or {}, lang) or op.catalog_id
    what = op.operation
    for declared in entry.data.get("operations") or ():
        if isinstance(declared, Mapping) and declared.get("name") == op.operation:
            title = declared.get("title")
            what = (pick(title, lang) if isinstance(title, Mapping) else "") or op.operation
            break
    return where, what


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
    results, audit, operations = await asyncio.gather(
        asyncio.gather(*(client.activity(session, m) for m in asked)),
        reader.reads(session),
        reader.operations(session),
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
    rows: list[tuple[dt.datetime, dict[str, Any]]] = []
    for e in entries:
        when = _moment(e.time, lang)
        row = {
            "iso": when.iso,
            "when": f"{when.date} {when.time}",
            "where": pick(e.module.title, lang),
            "what": _what(e, labels, lang),
            "who": _("You"),
            "reference": e.reference,
        }
        rows.append((e.time, row))
    if not chosen:
        # The module entries also name a change outside the period: one change, one row.
        known = {
            e.correlation_id
            for r in results
            if r.state == "ok"
            for e in r.entries
            if e.correlation_id
        }
        rows += _operation_rows(request, operations, known, since, lang)
    rows.sort(key=lambda r: r[0], reverse=True)
    return render(
        request,
        "activity.html",
        session,
        rows=[r for _t, r in rows],
        operations_state=operations.state if not chosen else "ok",
        without=", ".join(without),
        unreachable=unreachable,
        reads=_reads(audit, since, lang),
        audit_state=audit.state,
        modules=[{"id": m.module, "title": pick(m.title, lang)} for m in visible],
        chosen=chosen,
        days=days,
        periods=PERIODS,
    )


def _operation_rows(
    request: Request,
    operations: AuditOperations,
    known: set[str],
    since: dt.datetime,
    lang: str,
) -> list[tuple[dt.datetime, dict[str, Any]]]:
    """The person's operations from the audit service as rows of the list (no link)."""
    _ = gettext_for(lang)
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    effects, results = operation_labels(_)
    out = []
    for op in operations.operations:
        if op.time < since or op.correlation_id in known:
            continue
        where, what = operation_names(catalog, op, lang)
        when = _moment(op.time, lang)
        row = {
            "iso": when.iso,
            "when": f"{when.date} {when.time}",
            "where": shown(where),
            "what": shown(f"{what}: {effects[op.effect]} ({results[op.result]})"),
            "who": _("You"),
            "reference": op.correlation_id,
        }
        out.append((op.time, row))
    return out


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
