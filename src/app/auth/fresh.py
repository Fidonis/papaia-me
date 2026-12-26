"""Fresh sign-in for sensitive operations (ME-33 in the wording of Ä-24, MF-20).

Every export with content from data class 'personal' on (the full export, the
partial export of the memory and the export of one's own documents), deleting the
whole memory (MF-14) and every deletion of a category (MF-32) needs a sign-in at
most FRESH_SECONDS old. An
operation on one object (a category of a module) names it as its target: the
ticket then holds for that object only, and the confirmation and start pages are
the ones of that object. The area
checks its own session first to spare the person a detour; the module's own check
of `auth_time` in the exchanged token stays the control (security 1.8).

When the session is too old, the started operation gets a ticket in the server-side
session and the person sees an interstitial page. After the fresh sign-in the
person comes back to the confirmation of exactly that operation, never to the
operation itself: a return that set it off on its own could be triggered with a
prepared `next` address (OWASP CSRF Prevention Cheat Sheet). The confirmation
takes the ticket, so one started operation runs at most once.
"""

from __future__ import annotations

import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse, Response

from app.audit import AuditLog
from app.auth.session import Session
from app.web import render

# The bound of ME-33 (platform decision PLT-17).
FRESH_SECONDS = 300
# A sign-in time this far ahead of the area's clock is no fresh sign-in.
FUTURE_SKEW = 60
# How long a started operation waits for its fresh sign-in (MF-20: 15 min).
TICKET_TTL = 900
# Started operations one session keeps at once; older ones go.
MAX_TICKETS = 8
TICKET = re.compile(r"^[A-Za-z0-9_-]{22,64}$")


def _(text: str) -> str:
    """Marks a text for the catalogue; it is translated where it is shown."""
    return text


# Notice on the start page after a cancelled fresh sign-in (ME-33-A3).
CANCELLED = _("The fresh sign-in was cancelled. Nothing was carried out.")


@dataclass(frozen=True)
class SensitiveAction:
    id: str
    # Name of the operation on the interstitial page (catalogue id).
    label: str
    # The confirmation page the person returns to after the fresh sign-in; with a
    # target, its `{name}` parts are filled from it.
    confirm: str
    # The page the person started from; shown again on cancel.
    origin: str
    # Operation name in the audit row.
    operation: str

    def key(self, target: Mapping[str, str] | None) -> str:
        """What a ticket is bound to: the operation, and its object where it has one."""
        if not target:
            return self.id
        return self.id + ":" + "/".join(target[k] for k in sorted(target))

    def pages(self, target: Mapping[str, str] | None) -> tuple[str, str]:
        """(confirmation, origin) of the operation on its object."""
        values = dict(target or {})
        return self.confirm.format_map(values), self.origin.format_map(values)


ACTIONS: dict[str, SensitiveAction] = {
    a.id: a
    for a in (
        SensitiveAction("export_all", _("Export all data"), "/data/export", "/data", "data_export"),
        SensitiveAction(
            "export_memory", _("Export the memory"), "/memory/export", "/data", "memory_export"
        ),
        SensitiveAction(
            "export_documents",
            _("Export my documents"),
            "/documents/export",
            "/documents",
            "documents_export",
        ),
        SensitiveAction(
            "delete_memory",
            _("Delete the whole memory"),
            "/memory/delete-all",
            "/memory",
            "memory_delete_all",
        ),
        SensitiveAction(
            "delete_own_memory",
            _("Delete all my entries"),
            "/memory/mine/delete-all",
            "/memory/mine",
            "memory_delete_all",
        ),
        SensitiveAction(
            "erase_category",
            _("Delete data"),
            "/data/{module_name}/{category_id}/erase",
            "/data/{module_name}",
            "data_erase",
        ),
    )
}


def is_fresh(session: Session, now: float | None = None) -> bool:
    """The session's sign-in is at most FRESH_SECONDS old."""
    now = time.time() if now is None else now
    return -FUTURE_SKEW <= now - session.auth_time <= FRESH_SECONDS


def _prune(session: Session, now: float) -> None:
    tickets = session.fresh_tickets
    for key, (_action, created) in list(tickets.items()):
        if now - created > TICKET_TTL:
            del tickets[key]
    while len(tickets) >= MAX_TICKETS:
        del tickets[min(tickets, key=lambda k: tickets[k][1])]


def begin(session: Session, action: str) -> str:
    """A ticket for a started operation that waits for a fresh sign-in."""
    now = time.time()
    _prune(session, now)
    ticket = secrets.token_urlsafe(24)
    session.fresh_tickets[ticket] = (action, now)
    return ticket


def waiting(session: Session, action: str, ticket: str) -> bool:
    """`ticket` names a started `action` of this session that has not run yet."""
    if not TICKET.match(ticket):
        return False
    entry = session.fresh_tickets.get(ticket)
    if entry is None or entry[0] != action:
        return False
    if time.time() - entry[1] > TICKET_TTL:
        session.fresh_tickets.pop(ticket, None)
        return False
    return True


def interstitial(
    request: Request,
    session: Session,
    action: SensitiveAction,
    ticket: str,
    target: Mapping[str, str] | None = None,
) -> Response:
    """'Bestätigen Sie, dass Sie es sind' with 'Erneut anmelden' and 'Abbrechen'."""
    audit: AuditLog = request.app.state.audit
    audit.operation(
        operation=action.operation,
        effect="read",
        result="denied",
        sub=session.sub,
        role="server",
        error_code="step_up_required",
    )
    confirm, origin = action.pages(target)
    back = f"{confirm}?ticket={ticket}"
    step_up = "/auth/step-up?next=" + quote(back, safe="/") + "&cancel=" + quote(origin, safe="/")
    return render(
        request,
        "fresh_login.html",
        session,
        action_label=action.label,
        step_up=step_up,
        cancel=origin,
    )


def gate(
    request: Request,
    session: Session,
    action_id: str,
    ticket: str,
    target: Mapping[str, str] | None = None,
) -> Response | None:
    """None when the operation may run now; else the answer that stands in for it.

    - a ticket that is not waiting (already run, expired, of another operation or
      session): nothing runs; back to the start page with a notice;
    - a sign-in older than FRESH_SECONDS: the interstitial page;
    - otherwise the ticket is taken, so the same confirmation never runs twice.
    """
    action = ACTIONS[action_id]
    key = action.key(target)
    _confirm, origin = action.pages(target)
    if ticket and not waiting(session, key, ticket):
        # The start page shows the notice once, in the person's language.
        session.flash[origin] = _(
            "This was already carried out or has expired. Nothing was carried out again."
        )
        return RedirectResponse(origin, 303)
    if not is_fresh(session):
        return interstitial(request, session, action, ticket or begin(session, key), target)
    if ticket:
        session.fresh_tickets.pop(ticket, None)
    return None


def refused_by_module(
    request: Request,
    session: Session,
    action_id: str,
    target: Mapping[str, str] | None = None,
) -> Response:
    """The module answered `step_up_required`: its check is the control (ME-33-A2)."""
    action = ACTIONS[action_id]
    return interstitial(request, session, action, begin(session, action.key(target)), target)


def carried_out(request: Request, session: Session, action_id: str) -> None:
    audit: AuditLog = request.app.state.audit
    audit.operation(
        operation=ACTIONS[action_id].operation,
        effect="read",
        result="allowed",
        sub=session.sub,
        role="server",
    )
