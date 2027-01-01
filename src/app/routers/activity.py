"""'Aktivität' (`/activity`, MF-18, GV-31): what was done in the person's name and
who looked into the audit log about her.

The list merges the modules' own `data.activity` entries with the person's
operations from `papaia-audit` (`/v1/me/operations`, papaia-kit#105), newest
first; an operation with the `correlation_id` of a module entry is the same
change and is not shown twice, and the store's own row `write_own` is left out
where the area's row of the same change names what was changed. Operations are
named by the catalog's titles, else by the area's own words for the operations
of Mein Bereich and of the workplace, else by their ids. The filter offers the
modules, Mein Bereich and every catalog entry the operations come from; a
module also shows the operations of its own catalog entry.

Read only: the page changes nothing and writes no audit row. The person is never
a parameter; both sources answer for the `sub` of the token alone (ME-32,
ME-34-A1). The two parameters are checked at the boundary, anything else is
refused.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from papaia_kit.catalog import Catalog

from app.core.activity import (
    DEFAULT_PERIOD,
    PERIODS,
    AuditOperations,
    AuditReader,
    AuditReads,
    Entry,
    Operation,
)
from app.core.clock import plain_day, told
from app.core.modules import ModuleClient
from app.core.registry import Module, Registry
from app.core.text import pick
from app.i18n import gettext_for, ngettext_for
from app.web import error_page, lang_of, render, require_session, shown, time_zone_of

router = APIRouter()
QUERY_FIELDS = frozenset({"module", "days"})
MAX_VALUE = 64
# The filter value of Mein Bereich, and the catalog ids its own audit rows carry: the
# session and frame (`me.session`) and the settings store `prefs`.
OWN = "me"
OWN_SOURCES = frozenset({"me.session", "prefs"})
# The store's row for every save of a person's own settings; the area writes a row of
# its own for the same change (same correlation id) that names what was changed.
STORE_WRITE = "write_own"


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
    """The words for `effect` and for a `result` other than `allowed` (papaia-kit#105)."""
    effects = {"write": _("Changed"), "send": _("Sent"), "delete": _("Deleted")}
    results = {
        "denied": _("not saved (no permission)"),
        "denied_other": _("not carried out (no permission)"),
        "error": _("failed"),
    }
    return effects, results


def own_operations(_: Callable[[str], str]) -> dict[str, tuple[str, str]]:
    """Operation -> (what was done, what was tried) for the operations of Mein Bereich, of
    the settings store and of the workplace, whose catalog entries name no titles."""
    return {
        "logout": (_("Signed out"), _("Sign out")),
        "backchannel_logout": (_("Signed out"), _("Sign out")),
        "sidebar": (_("Sidebar expanded or collapsed"), _("Expand or collapse the sidebar")),
        "appearance": (_("Appearance changed"), _("Change the appearance")),
        "language": (_("Language changed"), _("Change the language")),
        "platform_settings": (
            _("Language and appearance saved"),
            _("Save language and appearance"),
        ),
        "welcome": (_("Welcome finished"), _("Finish the welcome")),
        STORE_WRITE: (_("Settings saved"), _("Save settings")),
        "me.write": (_("Notifications saved"), _("Save notifications")),
        "channel.test": (_("Test message sent"), _("Send a test message")),
        "request": (_("Form from another website taken"), _("Form from another website")),
        "end_mandate": (
            _("Permission for a linked account ended"),
            _("End the permission for a linked account"),
        ),
        "approve_mcp_server": (_("Connection approved"), _("Approve a connection")),
        "approve_mcp_tools": (
            _("Functions of a connection approved"),
            _("Approve the functions of a connection"),
        ),
        "change_mcp_server": (_("Connection changed"), _("Change a connection")),
    }


def operation_title(catalog: Catalog | None, op: Operation, lang: str) -> str | None:
    """The title the catalog declares for the operation, in the person's language."""
    entry = catalog.entry(op.catalog_id) if catalog is not None else None
    for declared in (entry.data.get("operations") or ()) if entry is not None else ():
        if isinstance(declared, Mapping) and declared.get("name") == op.operation:
            title = declared.get("title")
            return (pick(title, lang) if isinstance(title, Mapping) else "") or None
    return None


def source_name(catalog: Catalog | None, catalog_id: str, lang: str) -> str:
    """Mein Bereich for its own rows, else the title of the catalog entry, else its id."""
    _ = gettext_for(lang)
    if catalog_id in OWN_SOURCES:
        return _("My area")
    entry = catalog.entry(catalog_id) if catalog is not None else None
    if entry is None:
        return catalog_id
    return pick(entry.data.get("title") or {}, lang) or catalog_id


def operation_names(catalog: Catalog | None, op: Operation, lang: str) -> tuple[str, str]:
    """Where and what of an operation in plain words: the catalog's titles first, then
    the area's own words, then the ids."""
    _ = gettext_for(lang)
    where = source_name(catalog, op.catalog_id, lang)
    effects, results = operation_labels(_)
    if op.result == "allowed":
        result = ""
    elif op.result == "denied":
        result = results["denied" if op.effect == "write" else "denied_other"]
    else:
        result = results["error"]
    title = operation_title(catalog, op, lang)
    own = own_operations(_).get(op.operation)
    if title is None and own is not None:
        done, tried = own
        return where, done if not result else f"{tried}: {result}"
    what = title or op.operation
    return where, f"{what}: {result or effects[op.effect]}"


def and_list(names: list[str], lang: str) -> str:
    """ "A, B und C": the names as one phrase."""
    _ = gettext_for(lang)
    if len(names) < 2:  # noqa: PLR2004
        return "".join(names)
    return ", ".join(names[:-1]) + _(" and ") + names[-1]


def _what(entry: Entry, labels: dict[str, str], lang: str) -> str:
    action = labels[entry.action]
    titles = {g.id: g.title for g in entry.module.groups}
    if entry.key in titles:
        return f"{pick(titles[entry.key], lang)}: {action}"
    return action


@dataclass(frozen=True)
class _When:
    iso: str
    date: str
    time: str


def _moment(value: dt.datetime, lang: str, time_zone: str) -> _When:
    known = told(value, lang=lang, time_zone=time_zone)
    if known is None:
        return _When(value.isoformat(), plain_day(value.date(), lang), "")
    return _When(known.iso, known.day, known.time)


def _catalog(request: Request) -> Catalog | None:
    cache = request.app.state.registry
    catalog: Catalog | None = cache.catalog.get() if cache.catalog is not None else None
    return catalog


def _query(
    request: Request, visible: list[Module], catalog: Catalog | None
) -> tuple[str, int] | None:
    """(module or source, days) of a valid query, else None. A source is Mein Bereich
    (`me`) or an entry of the catalog."""
    items = request.query_params.multi_items()
    names = [k for k, _v in items]
    if set(names) - QUERY_FIELDS or len(names) != len(set(names)):
        return None
    if any(len(v) > MAX_VALUE for _k, v in items):
        return None
    params = dict(items)
    chosen = params.get("module", "")
    known = chosen in {m.module for m in visible} or chosen == OWN
    if chosen and not known and (catalog is None or catalog.entry(chosen) is None):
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
    catalog = _catalog(request)
    query = _query(request, visible, catalog)
    if query is None:
        return error_page(request, 400, _("Error"), _("The request failed."))
    chosen, days = query
    client: ModuleClient = request.app.state.modules
    reader: AuditReader = request.app.state.audit_reads
    asked = [m for m in visible if not chosen or m.module == chosen]
    sources = _sources(chosen, asked)
    results, audit, operations = await asyncio.gather(
        asyncio.gather(*(client.activity(session, m) for m in asked)),
        reader.reads(session),
        reader.operations(session),
    )
    since = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    labels, time_zone = action_labels(_), time_zone_of(request, session)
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
        when = _moment(e.time, lang, time_zone)
        row = {
            "iso": when.iso,
            "when": f"{when.date} {when.time}".strip(),
            "where": pick(e.module.title, lang),
            "what": _what(e, labels, lang),
            "who": _("You"),
            "reference": e.reference,
        }
        rows.append((e.time, row))
    # The module entries also name a change outside the period: one change, one row.
    known = {
        e.correlation_id for r in results if r.state == "ok" for e in r.entries if e.correlation_id
    }
    shown_ops = [o for o in operations.operations if sources is None or o.catalog_id in sources]
    rows += _operation_rows(catalog, shown_ops, known, since, lang, time_zone=time_zone)
    rows.sort(key=lambda r: r[0], reverse=True)
    ngettext = ngettext_for(lang)
    return render(
        request,
        "activity.html",
        session,
        rows=[r for _t, r in rows],
        operations_state=operations.state,
        operations_cut=_cut(operations, since),
        without=ngettext(
            "%(modules)s reports no activity.", "%(modules)s report no activity.", len(without)
        )
        % {"modules": and_list(without, lang)}
        if without
        else "",
        unreachable=unreachable,
        reads=_reads(audit, since, lang, time_zone),
        audit_state=audit.state,
        modules=_filter_options(visible, catalog, operations, chosen, lang),
        chosen=chosen,
        days=days,
        periods=PERIODS,
    )


def _cut(operations: AuditOperations, since: dt.datetime) -> int | None:
    """How many operations were read when the period holds older ones that are not shown
    (only the first page, newest first, is read), else None."""
    if not operations.more or not operations.operations:
        return None
    oldest = min(o.time for o in operations.operations)
    return len(operations.operations) if oldest >= since else None


def _sources(chosen: str, asked: list[Module]) -> frozenset[str] | None:
    """The catalog ids whose operations the list shows; None for all of them."""
    if not chosen:
        return None
    if chosen == OWN:
        return OWN_SOURCES
    if asked:
        return frozenset(i for m in asked for i in (m.module, m.exposes) if i)
    return frozenset({chosen})


def _filter_options(
    visible: list[Module],
    catalog: Catalog | None,
    operations: AuditOperations,
    chosen: str,
    lang: str,
) -> list[dict[str, str]]:
    """The modules, Mein Bereich, and each catalog entry the person's operations come
    from (only entries the catalog names; the rest has no title to show)."""
    _ = gettext_for(lang)
    options = [{"id": m.module, "title": pick(m.title, lang)} for m in visible]
    taken = {i for m in visible for i in (m.module, m.exposes) if i}
    options.append({"id": OWN, "title": _("My area")})
    extra = {o.catalog_id for o in operations.operations} | ({chosen} if chosen else set())
    for catalog_id in sorted(extra - taken - OWN_SOURCES - {OWN}):
        if catalog is not None and catalog.entry(catalog_id) is not None:
            options.append({"id": catalog_id, "title": source_name(catalog, catalog_id, lang)})
    return options


def _operation_rows(
    catalog: Catalog | None,
    operations: list[Operation],
    known: set[str],
    since: dt.datetime,
    lang: str,
    *,
    time_zone: str,
) -> list[tuple[dt.datetime, dict[str, Any]]]:
    """The person's operations from the audit service as rows of the list (no link)."""
    _ = gettext_for(lang)
    # A change the area names itself: the store's row of the same change is left out.
    named = {op.correlation_id for op in operations if op.operation != STORE_WRITE}
    out = []
    for op in operations:
        if op.time < since or op.correlation_id in known:
            continue
        if op.operation == STORE_WRITE and op.correlation_id in named:
            continue
        where, what = operation_names(catalog, op, lang)
        when = _moment(op.time, lang, time_zone)
        row = {
            "iso": when.iso,
            "when": f"{when.date} {when.time}".strip(),
            "where": shown(where),
            "what": shown(what),
            "who": _("You"),
            "reference": op.correlation_id,
        }
        out.append((op.time, row))
    return out


def _reads(audit: AuditReads, since: dt.datetime, lang: str, time_zone: str) -> list[str]:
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
        at = _moment(read.time, lang, time_zone)
        out.append(
            sentence
            % {
                "date": at.date,
                "time": at.time,
                "start": _moment(read.start, lang, time_zone).date,
                "end": _moment(read.end, lang, time_zone).date,
            }
        )
    return out
