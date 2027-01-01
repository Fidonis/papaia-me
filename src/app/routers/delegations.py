"""'In meinem Namen' (`/delegations`, MF-17): see and revoke delegations.

The holders (Flow and the assistant) are asked with the person's own token and
check every request themselves; this page grants and stores nothing. Revoking
asks first (pattern 4, the dialog as its own page) and needs no fresh sign-in
(ME-14-A5). Granting and renewing happen at the holder's grant page with
`return_to=me:delegations:-`; the area runs no sign-in of its own for that step
(UXA-S06, RE-69, RE-80).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.catalog import Catalog
from papaia_kit.ui.address import delegation_url
from papaia_kit.ui.formats import format_moment

from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.config import Settings
from app.core import states
from app.core.clock import offset_note
from app.core.connection_registry import RegistryError, RegistryNotReleased, RegistryOff
from app.core.delegations import (
    DELEGATION_ID,
    PURPOSES,
    Grant,
    HolderView,
    find,
    holders,
    lifetime_of,
    service_identities,
)
from app.core.linked_accounts import PAGE as LINKED_ACCOUNTS
from app.core.linked_accounts import acting
from app.core.modules import ModuleClient
from app.core.own_surface import grant_page, is_grant
from app.core.registry import Registry
from app.core.text import pick
from app.routers.connections import failure, linked_registry
from app.routers.pages import GRANTS_PAGE, item_text, offers, outcome_of, own_links, remember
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

PAGE = "/delegations"
RETURN_TO = "me:delegations:-"
# The dialog before a revocation (ui/write-actions.yaml, MF-10).
CONFIRM = {"revoke": "muster_4"}
REVOKE_FORM = frozenset({"csrf_token", "_confirmed"})
FIELD_MAX = 128


def _sentences(_: Any) -> dict[str, tuple[str, str]]:
    """Purpose -> (sentence, consequence of revoking it) (MF-17, UXA-P08)."""
    return {
        "assist.event": (
            _("Check reminders when something arrives"),
            _("Your reminders on arrival are paused."),
        ),
        "assist.tools": (
            _("Use functions and workflows in the chat, check links in reminders"),
            _(
                "Functions and workflows in the chat stop, and reminders arrive"
                " without checked links."
            ),
        ),
        "assist.room-check": (
            _("Check in rooms what you may see"),
            _("In rooms, only what is public applies to you."),
        ),
        "flow.run": (
            _("Run the steps of your workflows"),
            _("Your workflows stop at the next step that runs in your name."),
        ),
    }


def _catalog(request: Request) -> Catalog | None:
    cache = request.app.state.registry
    catalog: Catalog | None = cache.catalog.get() if cache.catalog is not None else None
    return catalog


async def _views(request: Request, session: Session) -> list[HolderView]:
    registry: Registry = request.app.state.registry.get()
    settings: Settings = request.app.state.settings
    client: ModuleClient = request.app.state.modules
    lifetime = lifetime_of(_catalog(request), settings.security_profile)
    found = holders(registry)
    views: list[HolderView] = list(
        await asyncio.gather(*(client.delegations(session, m, h, lifetime) for m, h in found))
    )
    for view in views:
        if view.state == "forbidden":
            session.hidden_modules.add(view.module.module)
    return [v for v in views if v.state != "forbidden"]


def _day(value: dt.datetime, lang: str, time_zone: str) -> str:
    return format_moment(value, kind="log", lang=lang, time_zone=time_zone).date


def _row(
    grant: Grant, lang: str, sentences: dict[str, tuple[str, str]], time_zone: str
) -> dict[str, Any]:
    used = None
    if grant.last_used_at is not None:
        at = grant.last_used_at
        used = format_moment(at, kind="log", lang=lang, time_zone=time_zone).stamp
        used += offset_note(at, time_zone)
    return {
        "purpose": sentences[grant.purpose][0],
        "granted": _day(grant.granted_at, lang, time_zone),
        "used": used,
        "valid_until": _day(grant.valid_until, lang, time_zone),
        "idle_until": _day(grant.idle_until, lang, time_zone)
        if grant.idle_until is not None
        else None,
        "revoke": f"{PAGE}/{grant.module}/{grant.id}/{grant.purpose}/revoke",
    }


@router.get(PAGE)
async def delegations_page(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    time_zone = time_zone_of(request, session)
    sentences = _sentences(_)
    catalog = _catalog(request)
    sections = []
    for view in await _views(request, session):
        title = pick(view.module.title, lang)
        grant = delegation_url(catalog, view.holder.surface, RETURN_TO) if catalog else None
        sections.append(
            {
                "title": title,
                "state": view.state,
                "stopped": states.partial(lang, title) if view.state != "ok" else "",
                "rows": [_row(g, lang, sentences, time_zone) for g in view.grants],
                "grant_url": grant,
            }
        )
    # Information only (ME-14-A4): names from the catalog, no control.
    services = [
        {
            "title": pick(system.title, lang),
            "lines": [
                _("%(service)s does not act in your name.") % {"service": pick(title, lang)}
                if title is not None
                else _("Another service of the installation does not act in your name.")
                for title in system.services
            ],
        }
        for system in service_identities(catalog)
    ]
    grants = await _grants(request, session, lang)
    registry = await _registry_rows(request, session, lang)
    flash = session.flash.pop(PAGE, None)
    receipt = None
    if isinstance(flash, dict) and isinstance(flash.get("cid"), str):
        receipt = flash["cid"]
    return render(
        request,
        "delegations.html",
        session,
        sections=sections,
        grants=grants,
        empty=not any(s["rows"] for s in sections)
        # Nobody can say so while a module that holds authorisations does not answer.
        and not any(g["stopped"] or any(r["active"] for r in g["rows"]) for g in grants)
        and not (registry and registry["rows"]),
        registry=registry,
        services=services,
        receipt=receipt,
    )


async def _grants(request: Request, session: Session, lang: str) -> list[dict[str, Any]]:
    """What other modules may do in the person's name: their collections with the role
    `delegation` (app.core.own_surface). Flow and the assistant are asked at their own route.

    The module keeps the grant and the person takes it back with its operation `end`. She
    grants it at the module itself; the address comes from the catalog alone, so a module
    without a grant page there gets no button, but what it holds is shown all the same."""
    _ = translator(request)
    time_zone = time_zone_of(request, session)
    catalog = _catalog(request)
    registry: Registry = request.app.state.registry.get()
    asked = [
        m
        for m in registry.modules
        if m.supported
        and m.module not in session.hidden_modules
        and any(is_grant(m, g) for g in m.groups)
    ]
    client: ModuleClient = request.app.state.modules
    out: list[dict[str, Any]] = []
    for view in await client.read_all(session, tuple(asked), dt.date.today()):
        remember(session, view)
        if view.state == "forbidden":
            continue
        title = pick(view.module.title, lang)
        address = grant_page(catalog, view.module, RETURN_TO)
        for gv in (g for g in view.groups if is_grant(g.module, g.group)):
            outcome = outcome_of(
                session, gv, session.flash.pop(gv.key, None), lang, _, time_zone=time_zone
            )
            out.append(
                {
                    "id": f"{view.module.module}-{gv.group.id}",
                    "title": title,
                    "stopped": states.partial(lang, title) if gv.state != "ok" else "",
                    "rows": [
                        {
                            "name": shown[0][1] if shown else pick(gv.group.title, lang),
                            "values": shown[1:],
                            "active": item.state == "active",
                            "revoke": f"/m/{gv.key}/items/{item.id}/end?page={GRANTS_PAGE}"
                            if gv.writable and offers(gv, item, "end")
                            else None,
                        }
                        for item in gv.items or []
                        for shown in [
                            item_text(
                                gv,
                                item,
                                lang,
                                _,
                                time_zone=time_zone,
                                leave_out=own_links(request, gv, item.values, lang),
                            )
                        ]
                    ],
                    "outcome": outcome,
                    "grant_url": address,
                }
            )
    return out


async def _registry_rows(request: Request, session: Session, lang: str) -> dict[str, Any] | None:
    """The modules that may use the person's linked accounts at the connection registry
    (ME-13), linking to their page; None without catalog entry or pairing (MF-16).
    While the provider does not release the registry to the area, a calm state
    without the link."""
    client = linked_registry(request)
    if client is None:
        return None
    _ = translator(request)
    try:
        overview = await client.overview(session)
    except RegistryOff:
        return None
    except RegistryNotReleased:
        # Not approved yet: the page behind the link could only say the same, so no link.
        return {"rows": [], "notice": None, "href": None, "released": False}
    except RegistryError as exc:
        return {"rows": [], "notice": failure(exc, lang), "href": LINKED_ACCOUNTS, "released": True}
    rows = acting(overview, _catalog(request), lang, _)
    return {"rows": rows, "notice": None, "href": LINKED_ACCOUNTS, "released": True}


async def _target(
    request: Request, session: Session, module_name: str, delegation_id: str, purpose: str
) -> tuple[HolderView, Grant] | None:
    """The holder and the row a revocation names, read again from the holder."""
    if not DELEGATION_ID.match(delegation_id) or purpose not in PURPOSES:
        return None
    for view in await _views(request, session):
        if view.module.module != module_name:
            continue
        grant = find([view], module_name, delegation_id, purpose)
        return (view, grant) if grant is not None else None
    return None


@router.get(PAGE + "/{module_name}/{delegation_id}/{purpose}/revoke")
async def revoke_confirm(
    request: Request, module_name: str, delegation_id: str, purpose: str
) -> Response:
    """Pattern 4 as its own page: focus on "Abbrechen", nothing sent before "Ausführen"."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    target = await _target(request, session, module_name, delegation_id, purpose)
    if target is None:
        return not_found_page(request)
    view, grant = target
    sentence, consequence = _sentences(_)[grant.purpose]
    module = pick(view.module.title, lang)
    return render(
        request,
        "confirm.html",
        session,
        title=_("Revoke the authorisation “%(purpose)s” for %(module)s?")
        % {"purpose": sentence, "module": module},
        final=CONFIRM["revoke"],
        integration=module,
        function=_("Revoke authorisation"),
        object=sentence,
        sentence=consequence,
        action=f"{PAGE}/{module_name}/{delegation_id}/{purpose}/revoke",
        back=PAGE,
        labels={
            "integration": states.pattern(lang, "confirm_integration"),
            "function": states.pattern(lang, "confirm_function"),
            "object": states.pattern(lang, "confirm_object"),
            "cancel": states.pattern(lang, "cancel"),
            "submit": states.pattern(lang, "confirm_button"),
        },
    )


@router.post(PAGE + "/{module_name}/{delegation_id}/{purpose}/revoke")
async def revoke(request: Request, module_name: str, delegation_id: str, purpose: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = await request.form(max_files=0, max_fields=len(REVOKE_FORM))
    values = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    if (
        set(form.keys()) - REVOKE_FORM
        or len(values) != len(form.multi_items())
        or any(len(v) > FIELD_MAX for v in values.values())
        or not csrf_ok(request, session, values.get("csrf_token", ""))
    ):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    path = f"{PAGE}/{module_name}/{delegation_id}/{purpose}/revoke"
    if values.get("_confirmed") != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        return RedirectResponse(path, 303)
    target = await _target(request, session, module_name, delegation_id, purpose)
    if target is None:
        return not_found_page(request)
    view, grant = target
    client: ModuleClient = request.app.state.modules
    result = await client.revoke_delegation(session, view.module, grant.id, grant.purpose)
    if result.status != "ok":
        notice = states.for_write(result, lang, pick(view.module.title, lang), _)
        parts = (
            (notice.what, notice.consequence, notice.todo)
            if notice is not None
            else (_("Reload the page and try again."),)
        )
        reference = f"{states.reference_label(lang)}: {result.correlation_id}"
        return error_page(
            request,
            502 if result.status in ("unreachable", "refused") else 409,
            _("The authorisation was not revoked."),
            " ".join([*(p for p in parts if p), reference]),
        )
    # "Entzogen. Wirkt spätestens in 5 Minuten. Kennung: <id>" with the id of the audit row.
    session.flash[PAGE] = {"cid": result.correlation_id}
    return RedirectResponse(PAGE, 303)
