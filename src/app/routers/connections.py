"""'Meine Anbindungen' (`/integrations`, MF-16) and the linked accounts of the registry.

`/integrations` shows one list row per connection of the catalog. The page reads; it
writes nothing and grants nothing. The rights shown are the connection's own
answer for the person in the token (ME-15); the connection checks them again on
every request it serves.

`/integrations/connections` (ME-13) shows the person's linked accounts at the
connection registry: per account the modules that may use it with the dates of
their delegation, and the last uses. Ending one module's delegation asks first
(pattern 5, no fresh sign-in), needs the form token and is decided by the
registry for the person of the token; the page is no control. Without the
catalog entry `connect` or without the pairing the page does not exist.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.catalog import Catalog
from papaia_kit.errors import ErrorClass, display_text_for

from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core import linked_accounts, states
from app.core.connection_registry import (
    ENTRY,
    Overview,
    RegistryClient,
    RegistryError,
    RegistryNotReleased,
    RegistryOff,
    valid_id,
)
from app.core.connections import Access, ConnectionReader, State, connections_of
from app.core.text import pick
from app.web import (
    contact_name,
    contact_of,
    error_page,
    lang_of,
    mailto,
    not_found_page,
    render,
    require_session,
    time_zone_of,
    translator,
)

router = APIRouter()

PAGE = linked_accounts.PAGE
END = PAGE + "/{account_id}/{service}/end"
# The dialog before ending a delegation at the registry (ui/write-actions.yaml, MF-10).
CONFIRM = {"end_mandate": "muster_5"}
END_FORM = frozenset({"csrf_token", "_confirmed"})
FIELD_MAX = 128
# HTTP status of the page after a failed end, by the class of the registry's answer.
FAILED_STATUS = {ErrorClass.UPSTREAM_UNAVAILABLE: 502, ErrorClass.RATE_LIMITED: 429}


def _catalog(request: Request) -> Catalog | None:
    cache = request.app.state.registry
    catalog: Catalog | None = cache.catalog.get() if cache.catalog is not None else None
    return catalog


def linked_registry(request: Request) -> RegistryClient | None:
    """The registry client when catalog entry and pairing are there, else None."""
    client: RegistryClient | None = getattr(request.app.state, "connection_registry", None)
    return client if client is not None and client.ready() else None


def registry_card(request: Request, lang: str) -> dict[str, Any] | None:
    """The card of the catalog entry `connect` on "Meine Anbindungen"."""
    catalog = _catalog(request)
    entry = catalog.entry(ENTRY) if catalog is not None else None
    if entry is None or linked_registry(request) is None:
        return None
    return {"title": pick(entry.data["title"], lang), "href": PAGE}


def failure(error: RegistryError, lang: str) -> states.Notice:
    """The kit's three-part text for the registry's answer (received texts never show)."""
    text = display_text_for(error.envelope, lang=lang)
    return states.Notice(
        "error", text.what, text.consequence or "", text.todo, error.envelope.correlation_id
    )


@router.get("/integrations")
async def integrations(request: Request) -> Response:
    session = require_session(request)
    lang = lang_of(request, session)
    _ = translator(request)
    catalog = _catalog(request)
    reader: ConnectionReader = request.app.state.connections
    cards = await reader.cards(session, connections_of(catalog) if catalog is not None else [])
    name, mail = contact_of(request)
    views = []
    for card in cards:
        title = pick(card.connection.title, lang)
        view: dict[str, Any] = {"card": card, "title": title, "request": None}
        # The next step without access or without approval (MF-32 pattern): a prepared
        # mail to the contact point; the area sends nothing itself.
        if card.state == State.NO_ACCESS:
            subject = _("Access to %(connection)s") % {"connection": title}
            body = _("Please give me access to %(connection)s.") % {"connection": title}
            view["request"] = mailto(mail, subject, (body + " " + session.name).strip())
        elif card.state == State.NOT_RELEASED:
            subject = _("Approval of My area for %(connection)s") % {"connection": title}
            body = _("Please approve that My area may ask %(connection)s for my rights.") % {
                "connection": title
            }
            view["request"] = mailto(mail, subject, (body + " " + session.name).strip())
        views.append(view)
    return render(
        request,
        "connections.html",
        session,
        cards=views,
        registry=registry_card(request, lang),
        contact=contact_name(request, lang),
        has_contact=name is not None,
        State=State,
        Access=Access,
    )


async def _page(
    request: Request,
    session: Session,
    client: RegistryClient,
    *,
    status_code: int = 200,
    notice: states.Notice | None = None,
) -> Response:
    _ = translator(request)
    lang = lang_of(request, session)
    accounts: list[linked_accounts.AccountView] = []
    uses: list[linked_accounts.UseRow] = []
    released = True
    try:
        overview = await client.overview(session)
    except RegistryOff:
        return not_found_page(request)
    except RegistryNotReleased:
        # Not approved yet: a calm state with the way on, not an error with a reference.
        released = False
    except RegistryError as exc:
        # The read failed: the kit's text, and after a failed end that one first.
        notice = notice or failure(exc, lang)
    else:
        accounts, uses = linked_accounts.views(
            overview, _catalog(request), lang, _, time_zone=time_zone_of(request, session)
        )
    flash = session.flash.pop(PAGE, None)
    receipt = (
        flash["cid"] if isinstance(flash, dict) and isinstance(flash.get("cid"), str) else None
    )
    return render(
        request,
        "linked_accounts.html",
        session,
        status_code,
        accounts=accounts,
        uses=uses,
        notice=notice,
        receipt=receipt,
        released=released,
        crumbs=[
            {"label": _("My connections"), "href": "/integrations"},
            {"label": _("Linked accounts")},
        ],
    )


@router.get(PAGE)
async def linked_accounts_page(request: Request) -> Response:
    session = require_session(request)
    client = linked_registry(request)
    if client is None:
        return not_found_page(request)
    return await _page(request, session, client)


async def _target(
    request: Request, session: Session, client: RegistryClient, account_id: str, service: str
) -> tuple[Overview, str, str] | None:
    """The person's account and delegation the address names, read again from the
    registry; None for anything the registry does not list as the person's own."""
    if not valid_id(account_id) or not valid_id(service):
        return None
    try:
        overview = await client.overview(session)
    except (RegistryOff, RegistryError):
        return None
    found = linked_accounts.find(overview, account_id, service)
    if found is None:
        return None
    _ = translator(request)
    lang = lang_of(request, session)
    account, mandate = found
    other = _("Another module of the installation")
    module = linked_accounts.module_name(_catalog(request), mandate.service, lang, other)
    return overview, module, linked_accounts.account_label(account, _)


@router.get(END)
async def end_confirm(request: Request, account_id: str, service: str) -> Response:
    """Pattern 5 as its own page: focus on "Abbrechen", nothing sent before the button."""
    session = require_session(request)
    client = linked_registry(request)
    if client is None:
        return not_found_page(request)
    target = await _target(request, session, client, account_id, service)
    if target is None:
        return not_found_page(request)
    _overview, module, account = target
    _ = translator(request)
    lang = lang_of(request, session)
    title = _("End the permission of %(module)s?") % {"module": module}
    return render(
        request,
        "confirm.html",
        session,
        title=title,
        crumbs=[
            {"label": _("My connections"), "href": "/integrations"},
            {"label": _("Linked accounts"), "href": PAGE},
            {"label": title},
        ],
        final=CONFIRM["end_mandate"],
        integration="",
        function="",
        object=account,
        sentence=_(
            "%(module)s can no longer use the linked account “%(account)s”. "
            "Other modules keep their permission."
        )
        % {"module": module, "account": account},
        action=linked_accounts.end_path(account_id, service),
        back=PAGE,
        labels={
            "cancel": states.pattern(lang, "cancel"),
            "submit": _("End permission"),
        },
    )


@router.post(END)
async def end(request: Request, account_id: str, service: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = await request.form(max_files=0, max_fields=len(END_FORM))
    values = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    if (
        set(form.keys()) - END_FORM
        or len(values) != len(form.multi_items())
        or any(len(v) > FIELD_MAX for v in values.values())
        or not csrf_ok(request, session, values.get("csrf_token", ""))
    ):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    client = linked_registry(request)
    if client is None:
        return not_found_page(request)
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        if not valid_id(account_id) or not valid_id(service):
            return not_found_page(request)
        return RedirectResponse(linked_accounts.end_path(account_id, service), 303)
    if await _target(request, session, client, account_id, service) is None:
        return not_found_page(request)
    try:
        cid = await client.end_mandate(session, account_id, service)
    except RegistryOff:
        return not_found_page(request)
    except RegistryError as exc:
        status = FAILED_STATUS.get(exc.envelope.error_class, 409)
        return await _page(request, session, client, status_code=status, notice=failure(exc, lang))
    session.flash[PAGE] = {"cid": cid}
    return RedirectResponse(PAGE, 303)
