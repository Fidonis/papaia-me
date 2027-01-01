"""Pages of the area: start page, group pages, collections, search.

Every page works as a plain form without script (concept 3.4). Each save puts
one whole group with the module's ETag; a conflict (412) reloads the group,
a module's 422 is shown per field, and `step_up_required` leads through a
fresh sign-in and back to the filled form.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.catalog import Catalog, Surface
from papaia_kit.correlation import new_correlation_id
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.macros import symbol_names
from papaia_kit.ui.messages import text
from starlette.datastructures import FormData

from app import shell
from app.auth.csrf import csrf_ok
from app.auth.fresh import is_fresh
from app.auth.profile import PROFILE_CLAIMS
from app.auth.session import Session
from app.core import memory_place, states
from app.core.fields import editable, form_name, parse_form
from app.core.memory import is_memory
from app.core.modules import (
    ETAG,
    ITEM_ID,
    GroupView,
    Item,
    ModuleClient,
    ModuleView,
    WriteResult,
    form_key_fits,
)
from app.core.prefs import WELCOME_KEY
from app.core.prefs import Answer as PrefsAnswer
from app.core.prefs import PrefsClient as PlatformPrefs
from app.core.registry import OPERATIONS, Module, Registry, surface_of
from app.core.reminders import is_reminders
from app.core.states import Notice
from app.core.summary import sentence
from app.core.tasks import my_tasks
from app.core.text import pick
from app.forms import PersonChoice, error_text, field_states, move, submitted, value_text
from app.i18n import ngettext_for
from app.web import (
    contact_of,
    error_page,
    keep_from,
    lang_of,
    not_found_page,
    render,
    require_session,
    shown,
    sign_in_path,
    translator,
)

log = logging.getLogger(__name__)
IDEMPOTENCY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
# Item operations that are not reversible: a dialog before the write (MF-10,
# ui/write-actions.yaml), pattern 4 for ending, pattern 5 for deleting.
CONFIRM = {"end": "muster_4", "delete": "muster_5"}
OBJECT_MAX = 80
UNDO_TOKENS_MAX = 32
UNDO_FORM = frozenset({"csrf_token", "module", "undo_token"})

router = APIRouter()


def registry_of(request: Request) -> Registry:
    registry: Registry = request.app.state.registry.get()
    return registry


def client_of(request: Request) -> ModuleClient:
    client: ModuleClient = request.app.state.modules
    return client


def form_of(form: FormData) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in form.multi_items():
        if isinstance(value, str):
            out.setdefault(key, []).append(value)
    return out


def remember(session: Session, view: ModuleView) -> None:
    """What this person is not to see: a module that refuses her, a group a module leaves out."""
    name = view.module.module
    if view.state == "forbidden":
        session.hidden_modules.add(name)
        return
    session.hidden_modules.discard(name)
    if view.state == "ok":
        answered = {g.group.id for g in view.groups}
        for group in view.module.groups:
            left_out = group.id not in answered
            (session.hidden_groups.add if left_out else session.hidden_groups.discard)(
                f"{name}/{group.id}"
            )


async def _load(
    request: Request, session: Session, module_name: str, group_id: str
) -> tuple[Module, GroupView] | Response:
    registry = registry_of(request)
    module = registry.module(module_name)
    group = module.group(group_id) if module else None
    if (
        module is None
        or group is None
        or is_memory(group)
        or is_reminders(group)
        or memory_place.is_own(module)
    ):
        # The memory and the reminders have their own pages and no second way to
        # change them (MF-14, MF-15).
        return not_found_page(request)
    view = await client_of(request).read(session, module, dt.date.today())
    remember(session, view)
    if view.state == "forbidden":
        return not_found_page(request)
    gv = next((g for g in view.groups if g.group.id == group_id), None)
    if gv is None:
        # The module leaves the group out for this person (contract, "Read all groups").
        return not_found_page(request)
    return module, gv


def keep_unread(gv: GroupView, values: dict[str, Any]) -> tuple[dict[str, Any], frozenset[str]]:
    """`values` with the module's own value wherever the area could not read or offer it.

    A PUT replaces the whole group. A field the form cannot offer (options the module
    named without titles, a type of a newer contract) and a field whose stored value the
    area could not read and the person left empty are written back exactly as the module
    sent them, never as null. Returns the values and the keys taken from the module."""
    raw = gv.raw or {}
    out = dict(values)
    kept: set[str] = set()
    for f in gv.fields:
        if f.key not in raw:
            continue
        unread = (gv.values or {}).get(f.key) is None and raw[f.key] is not None
        if not editable(f) or (unread and out.get(f.key) in (None, "", [])):
            out[f.key] = raw[f.key]
            kept.add(f.key)
    return out, frozenset(kept)


# -- start page ----------------------------------------------------------------------


@router.get("/")
async def home(request: Request) -> Response:
    session = require_session(request)
    registry = registry_of(request)
    platform: PlatformPrefs = request.app.state.platform_prefs
    # The modules and `prefs` are asked at once; each call is bounded by the
    # module timeout, so a module that hangs keeps the page within 5 s (ME-43).
    views, answer = await asyncio.gather(
        client_of(request).read_all(session, registry.modules, dt.date.today()),
        platform.read(session, new_correlation_id()),
    )
    if answer.platform is not None:
        # The record just read is what the page shows: its language and appearance too.
        answer.platform.apply(session)
    lang = lang_of(request, session)
    _ = translator(request)
    tiles: list[dict[str, Any]] = []
    for view in views:
        remember(session, view)
    memory_page = memory_place.addon_page(registry, session.hidden_modules)
    for view in views:
        if view.state == "forbidden" or (view.state == "ok" and not view.groups):
            continue
        tiles.append(
            {
                "module": view.module,
                "state": view.state,
                "consequence": states.partial_consequence(lang),
                "groups": [
                    _card(g, view.module, memory_page, lang, _)
                    for g in view.groups
                    # The switches of the platform's memory are a part of its page.
                    if is_memory(g.group) or not memory_place.is_own(view.module)
                ],
            }
        )
    connected = sum(1 for v in views if v.state != "forbidden")
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    tasks = await my_tasks(
        session,
        catalog=catalog,
        keeper=client_of(request).keeper,
        http=request.app.state.tasks_http,
        lang=lang,
        require_https=request.app.state.settings.security_profile == "kritis",
    )
    return render(
        request,
        "home.html",
        session,
        modules=module_tiles(catalog, session.roles, lang, _),
        tasks={
            "count": tasks.count,
            "hints": tasks.hints,
            "rows": [
                {"title": i.title, "href": i.href, "source": i.source, "due": _due(i.due_at)}
                for i in tasks.items
            ],
        },
        tiles=tiles,
        connected=connected,
        others=len(registry.not_connected),
        rejected=registry.rejected,
        time_zone=states.TIME_ZONE,
        welcome=welcome_step(request, answer, lang, _),
    )


def _card(
    g: GroupView, module: Module, addon_memory: str, lang: str, _: Callable[[str], str]
) -> dict[str, Any]:
    """A group as a card of the overview: its page, its sentence and the one action."""
    group = g.group
    href = f"/m/{module.module}/{group.id}"
    if group.role == "memory":
        href = "/memory" if memory_place.is_own(module) else addon_memory
    if g.state != "ok":
        action = _("View")
    elif group.collection and not g.items:
        action = _("Set up")
    else:
        action = _("Change")
    return {
        "view": g,
        "href": href,
        "action": action,
        "sentence": _card_sentence(g, lang, _) if g.state == "ok" else _card_note(g, lang, _),
    }


def _card_sentence(g: GroupView, lang: str, _: Callable[[str], str]) -> str:
    if memory_place.is_own(g.module) and g.count is not None:
        # The service's own count: the overview reads the first page of the entries only.
        return (
            _("What the models know about you.")
            + " "
            + ngettext_for(lang)(
                "%(count)s entry of yours.", "%(count)s entries of yours.", g.count
            )
            % {"count": g.count}
        )
    return sentence(g, lang, _)


def _card_note(g: GroupView, lang: str, _: Callable[[str], str]) -> str:
    """Why a card shows no values, as its group's page says it: "read-only" only where
    the values are there but cannot be changed here."""
    if g.state in ("unreachable", "invalid"):
        return states.partial(lang, pick(g.module.title, lang))
    if g.state == "missing":
        return _("The module sent no values for this group.")
    return _("The settings are shown read-only.")


def _due(raw: object) -> dt.datetime | None:
    """A task's due time when it carries an offset; anything else is shown without one."""
    if not isinstance(raw, str):
        return None
    try:
        moment = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    return moment if moment.utcoffset() is not None else None


# -- welcome (MF-06, UXA-P13, #84) ------------------------------------------------------

# The steps of the welcome. The first three mark a block of the overview and carry
# the kit's titles (`welcome.landing.*`); the others lead to the area's own pages
# and the way to access, with the area's titles, and mark no block.
WELCOME_STEPS = ("modules", "tasks", "settings", "connections", "data", "access")
KIT_STEPS = frozenset({"modules", "tasks", "settings"})
WELCOME_PARAM = "welcome"


def welcome_step(
    request: Request, answer: PrefsAnswer, lang: str, _: Callable[[str], str]
) -> dict[str, Any] | None:
    """The step of the welcome this overview shows, or None.

    `?welcome=<n>` (from "Weiter" and from the help page) names the step; without
    it the welcome starts while `prefs` has no entry `me` in `welcome_seen`. When
    `prefs` does not answer, nothing is shown: a skip could not be recorded. Without a
    contact point in the catalog a greyed tile names nobody, so the steps that speak of
    it say to ask the IT instead.
    """
    values = request.query_params.getlist(WELCOME_PARAM)
    steps = [str(n) for n in range(1, len(WELCOME_STEPS) + 1)]
    step = None
    if len(values) == 1 and values[0] in steps:
        step = int(values[0])
    elif answer.platform is not None and WELCOME_KEY not in answer.platform.welcome_seen:
        step = 1
    if step is None:
        return None
    contact = contact_of(request)[0] is not None
    texts = {
        "modules": _("Open a module from its tile. A greyed tile names who gives you access.")
        if contact
        else _(
            "Open a module from its tile. A greyed tile means that you have no access yet. "
            "Ask your IT for access."
        ),
        "tasks": _(
            "What waits for you in the modules, with its due date. Each task opens in its module."
        ),
        "settings": _("Here you find your settings. “View” or “Change” opens the page for it."),
        "connections": _(
            "Under “My connections” in the navigation you see which systems, such as an "
            "archive, the modules reach for you, and what you may do there."
        ),
        "data": _(
            "Under “My data” you see what each module keeps about you, what for and how long. "
            "From there you export it and see what you can do with it."
        ),
        "access": _(
            "A greyed tile or a connection without access means that you lack the role for it. "
            "The page names whom to ask, and “Help” explains the words."
        )
        if contact
        else _(
            "A greyed tile or a connection without access means that you lack the role for it. "
            "Ask your IT for access; “Help” explains the words."
        ),
    }
    titles = {
        "connections": _("Your connections"),
        "data": _("What is kept about you"),
        "access": _("When you lack access"),
    }
    target = WELCOME_STEPS[step - 1]
    return {
        "step": step,
        "total": len(WELCOME_STEPS),
        "title": text("welcome", lang, f"landing.{target}")
        if target in KIT_STEPS
        else titles[target],
        "text": texts[target],
        "target": target,
    }


# Surfaces of the catalog that are no tile: Mein Bereich is the page itself, and the
# manager is a tool of the administration, not a place of the person's work. Every
# other `ui` surface of the catalog, an add-on's included, is a tile. The catalog of
# kit 0.4.0 has no field that marks a surface as a tile (`placement`,
# papaia-kit#78); once it has, that field replaces this set.
NO_TILE = frozenset({shell.SURFACE_ID, "manager"})
# Tiles the person can open first, then the stopped ones, then those without access.
TILE_ORDER = ("open", "stopped", "no_access")


def tile_purpose(catalog: Catalog, s: Surface, lang: str) -> str | None:
    """What the module is for, from the catalog: the surface's summary, else the
    description of its entry; None when the catalog has neither."""
    summary = (s.data.get("summary") or {}).get(lang)
    if summary:
        return str(summary)
    entry = catalog.entry(s.entry_id)
    description = ((entry.data.get("description") or {}) if entry else {}).get(lang)
    return str(description) if description else None


def tile_state(s: Surface, roles: frozenset[str]) -> str:
    """`open`, `stopped` or `no_access` of the kit's tile for the person's roles.

    A person without the role sees the tile without access, whether or not the
    module runs; a person with it sees a stopped module as stopped. A surface
    without a state counts as stopped, as the kit's `link_state` does."""
    if s.visible_for_roles and roles.isdisjoint(s.visible_for_roles):
        return "no_access"
    return "open" if s.running else "stopped"


def module_tiles(
    catalog: Catalog | None, roles: tuple[str, ...], lang: str, _: Callable[[str], str]
) -> list[dict[str, Any]]:
    """One kit tile per `ui` surface of the catalog (PLT-66, PLT-58): first those the
    person can open, then stopped ones, then those without access, each by `order`
    and title.

    Titles, symbols and sentences come from the catalog only; no module is named
    here. Showing or greying a tile grants nothing: each module checks rights on
    every request.
    """
    if catalog is None:
        return []
    held = frozenset(roles)
    branding = catalog.branding or {}
    contact = (branding.get("contact") or {}).get("name") or None
    symbols = symbol_names()
    placed: list[tuple[int, int, str, dict[str, Any]]] = []
    for s in catalog.surfaces:
        if s.id in NO_TILE:
            continue
        state = tile_state(s, held)
        name = shown(s.title.get(lang) or s.id)
        tile: dict[str, Any] = {
            "state": state,
            "name": name,
            "symbol": s.icon if s.icon in symbols else ("go" if state == "open" else "lock"),
        }
        if state == "open":
            purpose = tile_purpose(catalog, s, lang)
            example = (s.data.get("example") or {}).get(lang)
            tile |= {
                "href": s.public_url,
                "new_tab": s.opens_in == "new_tab",
                "purpose": shown(purpose)
                if purpose
                else _("No description is provided for this module."),
                "example": shown(example) if example else None,
            }
        elif state == "no_access":
            tile["contact"] = shown(contact) if contact else None
        placed.append((TILE_ORDER.index(state), s.order, name.casefold(), tile))
    placed.sort(key=lambda t: t[:3])
    return [t[3] for t in placed]


# -- help --------------------------------------------------------------------------------

# Terms of the help page (MF-07), in this order; texts from the kit's glossary.
HELP_TERMS = (
    "rolle",
    "gedaechtnis",
    "erinnerung",
    "benachrichtigungskanal",
    "anbindung",
    "zugangskonto",
    "vollmacht",
    "vertretung",
    "aktivitaet",
    "aufgabe",
)


@router.get("/me")
async def own_area(request: Request) -> Response:
    """The kit's account menu links `/me` while no catalog is there (interface spec 2.3);
    in the area itself that is the overview, so the entry is never a dead link (ME-28-A4)."""
    return RedirectResponse(keep_from(request, "/"), 303)


@router.get("/account")
async def account_page(request: Request) -> Response:
    """Konto (WORK-P28): the profile the sign-in service names, and the way to its account
    console, where name, address, password and sessions are changed; papaia-work sends
    its own profile page here."""
    session = require_session(request)
    _ = translator(request)
    labels = {
        "name": _("Name"),
        "given_name": _("First name"),
        "family_name": _("Last name"),
        "preferred_username": _("User name"),
        "email": _("Email address"),
    }
    profile = session.profile or ({"name": session.name} if session.name else {})
    rows = [(labels[key], profile[key]) for key in PROFILE_CLAIMS if key in profile]
    console = request.app.state.settings.account_console
    account, service = _("Account and security"), _("sign-in service")
    return render(
        request,
        "account.html",
        session,
        rows=rows,
        console=console if console.startswith("https://") else None,
        console_label=f"{account} ({service})",
    )


@router.get("/help")
async def help_page(request: Request) -> Response:
    session = require_session(request)
    lang = lang_of(request, session)
    glossary = load_glossary()
    terms = [
        (part.term, part.definition)
        for part in (glossary.by_id[term].lang(lang) for term in HELP_TERMS)
    ]
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    branding = (catalog.branding if catalog is not None else None) or {}
    contact = branding.get("contact") or {}
    return render(
        request,
        "help.html",
        session,
        terms=terms,
        contact=contact,
    )


# -- group pages -------------------------------------------------------------------------


def _group_page(
    request: Request,
    session: Session,
    gv: GroupView,
    *,
    status_code: int = 200,
    form_values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    notice: str | Notice = "",
    notice_kind: str = "info",
    outcome: dict[str, Any] | None = None,
    create_values: dict[str, Any] | None = None,
    create_errors: dict[str, str] | None = None,
    form_etag: str | None = None,
    messages: dict[str, str] | None = None,
    searches: dict[str, PersonChoice] | None = None,
) -> Response:
    lang = lang_of(request, session)
    _ = translator(request)
    g = gv.group
    writable = gv.writable
    states = []
    if not g.collection:
        states = field_states(
            g.id,
            gv.fields,
            _with_read_only(gv, form_values) if form_values is not None else gv.values,
            lang,
            _,
            writable=writable,
            errors=errors,
            messages=messages,
            from_form=form_values is not None,
        )
    items = []
    if g.collection and gv.items is not None:
        for item in gv.items:
            renew_fields = [f for f in gv.fields if f.type == "date" and editable(f)]
            items.append(
                {
                    "item": item,
                    "shown": _item_text(gv, item, lang),
                    "offers": [op for op in OPERATIONS if _offers(gv, item, op)],
                    "renew": field_states(
                        g.id,
                        renew_fields,
                        item.values,
                        lang,
                        _,
                        writable=writable,
                        id_prefix=f"{item.id}--",
                    ),
                }
            )
    create = []
    if g.collection:
        # A field that is not editable is shown with the entry; a form never asks for it.
        create = field_states(
            g.id,
            [f for f in gv.fields if f.editable],
            create_values,
            lang,
            _,
            writable=writable,
            errors=create_errors,
            messages=messages,
            id_prefix="",
            from_form=create_values is not None,
            searches=searches,
            # A new entry names a person; item_create refuses it without one.
            required={f.key for f in gv.fields if f.type == "person"},
        )
    all_errors = {**(errors or {}), **(create_errors or {})}
    summary = []
    source = states if not g.collection else create
    for fs in source:
        if fs.error:
            summary.append({"href": "#" + fs.anchor, "text": f"{fs.title}: {fs.error_text}"})
    if "" in all_errors:
        summary.append(
            {"href": "", "text": error_text(all_errors[""], None, _, (messages or {}).get(""))}
        )
    return render(
        request,
        "group.html",
        session,
        status_code,
        gv=gv,
        module=gv.module,
        group=g,
        states=states,
        items=items,
        create=create,
        writable=writable,
        message=notice
        if isinstance(notice, Notice)
        else Notice(notice_kind, notice)
        if notice
        else None,
        outcome=outcome,
        error_summary=summary,
        # A refused write says why itself; the state line would repeat it.
        state_notice=None
        if isinstance(notice, Notice) and notice.alert
        else _state_notice(gv, lang, _),
        dropped_text=(
            _(
                "The module offered more than it declared at installation. "
                "That part is not offered here."
            )
            if gv.dropped
            else ""
        ),
        form_etag=form_etag or gv.etag or "",
        # A UUID: version 2 modules take nothing else (Idempotency-Key, D-08).
        idempotency_key=str(uuid.uuid4()),
        sign_in_first=_sign_in_first(request, session, gv) if create_values is None else None,
        foreign_type=_foreign_type(request, gv, lang, _),
    )


def _sign_in_first(request: Request, session: Session, gv: GroupView) -> str | None:
    """Where a new entry of a sensitive collection starts while the sign-in is too old: with
    the fresh sign-in, so nobody fills in a form twice. The module checks it all the same."""
    if not (gv.group.collection and gv.group.sensitive and gv.writable) or is_fresh(session):
        return None
    return sign_in_path("/auth/step-up", keep_from(request, f"/m/{gv.key}"))


def _with_read_only(gv: GroupView, typed: dict[str, Any]) -> dict[str, Any]:
    """What a person typed, with the module's own values of the fields no form offers."""
    stored = gv.values or {}
    return {**typed, **{f.key: stored.get(f.key) for f in gv.fields if not f.editable}}


def _offers(gv: GroupView, item: Item, operation: str) -> bool:
    """Whether the entry offers an operation now. The module says so per entry; where it says
    nothing (version 1), an entry that ended or expired offers none."""
    return (
        operation in gv.group.operations
        and item.allows(operation)
        and (item.operations is not None or item.state == "active")
    )


def _foreign_type(
    request: Request, gv: GroupView, lang: str, _: Callable[[str], str]
) -> dict[str, Any] | None:
    """A group with a field type the area has no form for is shown read-only, with a
    link into the module where it can be changed (ME-17-A2); other groups stay usable."""
    if gv.state != "ok" or not gv.module.foreign_fields(gv.group):
        return None
    cache = request.app.state.registry
    surface = surface_of(cache.catalog.get() if cache.catalog is not None else None, gv.module)
    name = pick(gv.module.title, lang)
    return {
        "text": _(
            "This group has a kind of setting this area cannot offer as a form. "
            "It is shown read-only; change it in %(module)s."
        )
        % {"module": name},
        "href": surface.public_url if surface is not None else None,
        "new_tab": surface is not None and surface.opens_in == "new_tab",
        "label": _("Open %(module)s") % {"module": name},
    }


def _state_notice(gv: GroupView, lang: str, _: Callable[[str], str]) -> Notice | None:
    """MF-08 state of a group: a stopped or broken module shows no values (ME-43)."""
    if gv.state in ("unreachable", "invalid"):
        return states.stopped(lang, pick(gv.module.title, lang), writing=False)
    text = {
        "unsupported": _(
            "This module uses a contract version that is not supported here. "
            "The settings are shown read-only; please change them in the module."
        ),
        "missing": _("The module sent no values for this group."),
    }.get(gv.state, "")
    return Notice("info", text) if text else None


def _item_text(gv: GroupView, item: Item, lang: str) -> list[tuple[str, str]]:
    out = []
    for f in gv.fields:
        v = item.values.get(f.key)
        if v is None:
            continue
        shown = item.display[f.key] if f.key in item.display else value_text(f, v, lang)
        out.append((pick(f.title, lang), shown))
    return out


@router.get("/m/{module_name}/{group_id}")
async def group_page(request: Request, module_name: str, group_id: str) -> Response:
    session = require_session(request)
    _ = translator(request)
    module = registry_of(request).module(module_name)
    group = module.group(group_id) if module else None
    if module is not None and memory_place.is_own(module):
        return RedirectResponse(memory_place.page_of(group_id), 303)
    if module is not None and group is not None and is_memory(group):
        page = memory_place.addon_page(registry_of(request), session.hidden_modules)
        return RedirectResponse(page, 303)
    if module is not None and group is not None and is_reminders(group):
        return RedirectResponse("/reminders", 303)
    loaded = await _load(request, session, module_name, group_id)
    if isinstance(loaded, Response):
        return loaded
    _module, gv = loaded
    flash = session.flash.pop(gv.key, None)
    draft = session.drafts.pop(gv.key, None)
    if draft is not None and gv.writable:
        if "form" not in draft:
            # A step on an entry: what it was is chosen again at the entry, as it stands now.
            notice = _("Sign-in confirmed. Please choose the step once more.")
            return _group_page(request, session, gv, notice=notice)
        form = draft["form"]
        notice = _("Sign-in confirmed. Please save once more.")
        if gv.group.collection:
            values = {f.key: submitted(gv.group.id, f, form) for f in gv.fields}
            return _group_page(
                request,
                session,
                gv,
                create_values=values,
                notice=notice,
                searches=await _search_persons(request, session, gv, form),
            )
        values = {f.key: submitted(gv.group.id, f, form) for f in gv.fields}
        return _group_page(
            request,
            session,
            gv,
            form_values=values,
            notice=notice,
            form_etag=(form.get("_etag") or [""])[-1] or None,
        )
    return _group_page(
        request, session, gv, outcome=_outcome(session, gv, flash, lang_of(request, session), _)
    )


def _outcome(
    session: Session, gv: GroupView, flash: object, lang: str, _: Callable[[str], str]
) -> dict[str, Any] | None:
    """What the last write of this page left: status line, undo offer or receipt."""
    if not isinstance(flash, dict):
        return None
    kind = flash.get("kind")
    label = states.pattern(lang, "undo")
    undo: dict[str, str] | None = None
    token = flash.get("undo_token")
    offered = session.undo_tokens.get(token) if isinstance(token, str) else None
    if offered is not None and states.within_window(offered[2]):
        undo = {"token": str(token), "module": offered[0], "label": label}
    elif (
        kind == "saved" and gv.key in session.undo and states.within_window(session.undo[gv.key][1])
    ):
        undo = {"action": f"/m/{gv.key}", "label": label}
    text = {
        "saved": states.pattern(lang, "saved"),
        "created": _("Entry added."),
        "undone": states.pattern(lang, "undone"),
    }.get(str(kind), "")
    receipt = None
    if kind == "done" and isinstance(flash.get("cid"), str):
        receipt = states.receipt(lang, flash["cid"], flash.get("at"))
    return {"text": text, "undo": undo, "receipt": receipt}


def _offer_undo(session: Session, gv: GroupView, token: str | None) -> str | None:
    return offer_undo(session, gv.module.module, gv.key, token)


def offer_undo(session: Session, module_name: str, key: str, token: str | None) -> str | None:
    """Keep a version 2 undo token for this session within its window (MF-21).

    `key` is `<module>/<group>`: after the undo the person is led back to its page."""
    for known, (_m, _k, at) in list(session.undo_tokens.items()):
        if not states.within_window(at):
            del session.undo_tokens[known]
    if token is None:
        return None
    while len(session.undo_tokens) >= UNDO_TOKENS_MAX:
        del session.undo_tokens[next(iter(session.undo_tokens))]
    session.undo_tokens[token] = (module_name, key, states.now())
    return token


def _after_write(
    request: Request,
    session: Session,
    gv: GroupView,
    result: WriteResult,
    form: dict[str, list[str]],
    *,
    retry_values: dict[str, Any] | None,
    create: bool = False,
    form_etag: str | None = None,
    searches: dict[str, PersonChoice] | None = None,
    dialog: str | None = None,
    entry: bool = False,
) -> Response | None:
    """The common answers to a write; None when it succeeded.

    `entry`: the write was a step on an entry. Nothing of its form is kept over a fresh
    sign-in, and a step with a dialog (`dialog`) goes back to that."""
    _ = translator(request)
    path = f"/m/{gv.module.module}/{gv.group.id}"
    if result.status == "ok":
        return None
    if result.status == "step_up":
        if dialog is not None:
            return RedirectResponse(sign_in_path("/auth/step-up", keep_from(request, dialog)), 303)
        # Keep what was typed, only in the server-side session, until the person is back.
        session.drafts[gv.key] = {} if entry else {"form": form}
        return RedirectResponse(sign_in_path("/auth/step-up", keep_from(request, path)), 303)
    if result.status == "invalid":
        if create:
            return _group_page(
                request,
                session,
                gv,
                status_code=422,
                create_values=retry_values,
                create_errors=result.errors,
                messages=result.messages,
                searches=searches,
            )
        return _group_page(
            request,
            session,
            gv,
            status_code=422,
            form_values=retry_values,
            errors=result.errors,
            form_etag=form_etag,
            messages=result.messages,
        )
    if result.status == "not_now":
        return _group_page(
            request,
            session,
            gv,
            status_code=409,
            notice_kind="warning",
            notice=result.messages.get("")
            or _("This step does not fit the entry's current state. Nothing was changed."),
        )
    if result.status == "conflict":
        # Version 2: the same key came with other content; a fresh form gets a fresh key.
        return _group_page(
            request,
            session,
            gv,
            status_code=409,
            notice_kind="warning",
            notice=_(
                "This change was already sent with other content. Nothing was saved. "
                "Reload the page and try again."
            ),
        )
    if result.status == "forbidden":
        # MF-09: 403 and 404 of the module read as "Nicht gefunden".
        return not_found_page(request)
    lang = lang_of(request, session)
    notice = states.for_write(result, lang, pick(gv.module.title, lang), _)
    return _group_page(
        request,
        session,
        gv,
        status_code=WRITE_STATUS.get(result.status, 502),
        notice=notice
        or states.stopped(
            lang, pick(gv.module.title, lang), writing=True, correlation_id=result.correlation_id
        ),
    )


WRITE_STATUS = {"unreachable": 503, "maintenance": 503, "rate_limited": 429, "undo_expired": 409}


async def _post_prelude(
    request: Request, module_name: str, group_id: str
) -> tuple[Session, dict[str, list[str]], GroupView] | Response:
    session = require_session(request)
    _ = translator(request)
    form = form_of(await request.form())
    if not csrf_ok(request, session, (form.get("csrf_token") or [""])[-1]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    loaded = await _load(request, session, module_name, group_id)
    if isinstance(loaded, Response):
        return loaded
    _module, gv = loaded
    if gv.state in ("unreachable", "invalid"):
        # Saving is closed while the module is stopped (ME-43-A1); the id is logged.
        correlation_id = new_correlation_id()
        log.info(
            "me.write_refused module=%s state=%s correlation_id=%s",
            gv.module.module,
            gv.state,
            correlation_id,
        )
        lang = lang_of(request, session)
        return _group_page(
            request,
            session,
            gv,
            status_code=503,
            notice=states.stopped(
                lang, pick(gv.module.title, lang), writing=True, correlation_id=correlation_id
            ),
        )
    if not gv.writable:
        return _group_page(request, session, gv, status_code=409)
    return session, form, gv


@router.post("/m/{module_name}/{group_id}")
async def group_post(request: Request, module_name: str, group_id: str) -> Response:  # noqa: PLR0911
    prelude = await _post_prelude(request, module_name, group_id)
    if isinstance(prelude, Response):
        return prelude
    session, form, gv = prelude
    _ = translator(request)
    g = gv.group
    path = f"/m/{module_name}/{group_id}"
    if g.collection:
        return not_found_page(request)
    action = (form.get("_action") or ["save"])[-1]
    client = client_of(request)
    typed = {f.key: submitted(g.id, f, form) for f in gv.fields}
    if gv.etag is None or gv.values is None:
        return _group_page(request, session, gv, status_code=409)
    # The version the form was built from; a change in between is a conflict (412). Without
    # a usable one nobody can tell what the person saw, so nothing is written either.
    etag = (form.get("_etag") or [""])[-1]
    if not ETAG.fullmatch(etag):
        return await _group_changed(request, session, module_name, group_id, WriteResult("stale"))

    if action.startswith("move:"):
        parts = action.split(":")
        if len(parts) == 4 and parts[3] in ("up", "down"):  # noqa: PLR2004
            key, value, direction = parts[1], parts[2], parts[3]
            if key in typed and isinstance(typed[key], dict):
                typed[key] = move(typed[key], value, direction)
        return _group_page(
            request,
            session,
            gv,
            form_values=typed,
            form_etag=etag,
            notice=_("Order changed, not saved yet."),
        )

    if action == "undo":
        previous = session.undo.get(gv.key)
        if previous is None:
            return _group_page(
                request, session, gv, status_code=409, notice=_("There is nothing to undo.")
            )
        if not states.within_window(previous[1]):
            # MF-21: past the window the server writes nothing, whatever the page shows.
            session.undo.pop(gv.key, None)
            return _group_page(
                request,
                session,
                gv,
                status_code=409,
                notice=states.undo_expired(lang_of(request, session), _),
            )
        values = dict(previous[0])
    elif action == "reset":
        values = {f.key: (f.default if f.has_default else gv.values.get(f.key)) for f in gv.fields}
    else:
        values, errors = parse_form(g.id, gv.fields, form, dt.date.today())
        for f in gv.fields:
            if not editable(f):
                errors.pop(f.key, None)
        if errors:
            return _group_page(
                request,
                session,
                gv,
                status_code=422,
                form_values=typed,
                errors=errors,
                form_etag=etag,
            )

    values, raw_keys = keep_unread(gv, values)
    result = await client.put_group(session, gv.module, g, values, etag, raw_keys=raw_keys)
    if result.status == "stale":
        return await _group_changed(request, session, module_name, group_id, result)
    answer = _after_write(request, session, gv, result, form, retry_values=typed, form_etag=etag)
    if answer is not None:
        return answer
    if action == "undo":
        session.undo.pop(gv.key, None)
        session.flash[gv.key] = {"kind": "undone"}
        return RedirectResponse(keep_from(request, path), 303)
    # The module's token where it hands one (version 2), else the previous values.
    token = _offer_undo(session, gv, result.undo_token)
    if token is None:
        session.undo[gv.key] = (dict(gv.values), states.now())
    session.flash[gv.key] = {"kind": "saved", "undo_token": token}
    return RedirectResponse(keep_from(request, path), 303)


async def _search_persons(
    request: Request,
    session: Session,
    gv: GroupView,
    form: dict[str, list[str]],
    *,
    only: str | None = None,
) -> dict[str, PersonChoice]:
    """The search of every person field of the form (or of `only`), run again so a
    form shown once more keeps its list and the person chosen in it."""
    choices: dict[str, PersonChoice] = {}
    for f in gv.fields:
        if f.type != "person":
            continue
        query = (form.get(form_name(gv.group.id, f.key) + ".q") or [""])[-1].strip()[:64]
        choice = PersonChoice(query=query)
        if (only is None and len(query) >= 2) or only == f.key:  # noqa: PLR2004
            found = await client_of(request).persons(session, gv.module, gv.group, query)
            choice.status, choice.persons = found.status, found.persons
        choices[f.key] = choice
    return choices


@router.post("/m/{module_name}/{group_id}/items")
async def item_create(request: Request, module_name: str, group_id: str) -> Response:  # noqa: PLR0911
    prelude = await _post_prelude(request, module_name, group_id)
    if isinstance(prelude, Response):
        return prelude
    session, form, gv = prelude
    _ = translator(request)
    g = gv.group
    if not g.collection or "create" not in g.operations:
        return not_found_page(request)
    fields = tuple(f for f in gv.fields if f.editable)
    typed = {f.key: submitted(g.id, f, form) for f in fields}
    action = (form.get("_action") or ["create"])[-1]
    if action.startswith("search:"):
        # Ask the module whom the person may name; nothing is written (contract 3.3).
        key = action.split(":", 1)[1]
        if not any(f.key == key and f.type == "person" for f in fields):
            return not_found_page(request)
        searches = await _search_persons(request, session, gv, form, only=key)
        status = searches[key].status
        return _group_page(
            request,
            session,
            gv,
            status_code={"too_short": 422, "rate_limited": 429}.get(status, 200),
            create_values=typed,
            create_errors={key: "query_too_short"} if status == "too_short" else None,
            searches=searches,
        )
    values, errors = parse_form(g.id, fields, form, dt.date.today())
    for f in fields:
        if f.type == "person" and values.get(f.key) is None:
            errors[f.key] = "choose_person"
    if errors:
        return _group_page(
            request,
            session,
            gv,
            status_code=422,
            create_values=typed,
            create_errors=errors,
            searches=await _search_persons(request, session, gv, form),
        )
    key = (form.get("_idempotency") or [""])[-1]
    result = await client_of(request).create_item(
        session,
        gv.module,
        g,
        values,
        fields=gv.fields,
        # A key the module cannot take is not sent; the client makes a fresh one.
        idempotency_key=key if IDEMPOTENCY.match(key) and form_key_fits(gv.module, key) else None,
    )
    again = (
        await _search_persons(request, session, gv, form) if result.status == "invalid" else None
    )
    answer = _after_write(
        request, session, gv, result, form, retry_values=typed, create=True, searches=again
    )
    if answer is not None:
        return answer
    session.flash[gv.key] = {
        "kind": "created",
        "undo_token": _offer_undo(session, gv, result.undo_token),
    }
    return RedirectResponse(keep_from(request, f"/m/{module_name}/{group_id}"), 303)


async def _group_changed(
    request: Request, session: Session, module_name: str, group_id: str, result: WriteResult
) -> Response:
    """Nothing was saved: the settings are no longer the ones the person saw."""
    fresh = await _load(request, session, module_name, group_id)
    if isinstance(fresh, Response):
        return fresh
    lang = lang_of(request, session)
    title = pick(fresh[1].module.title, lang)
    return _group_page(
        request,
        session,
        fresh[1],
        status_code=409,
        notice=states.for_write(result, lang, title, translator(request)) or "",
    )


async def _entry_changed(
    request: Request, session: Session, module_name: str, group_id: str
) -> Response:
    """Nothing was done: the entry is no longer the one the person saw."""
    _ = translator(request)
    fresh = await _load(request, session, module_name, group_id)
    if isinstance(fresh, Response):
        return fresh
    return _group_page(
        request,
        session,
        fresh[1],
        status_code=409,
        notice_kind="warning",
        notice=_(
            "This entry was changed elsewhere in the meantime. The current version "
            "has been reloaded."
        ),
    )


@router.post("/m/{module_name}/{group_id}/items/{item_id}/{operation}")
async def item_operation(
    request: Request, module_name: str, group_id: str, item_id: str, operation: str
) -> Response:
    _ = translator(request)
    if not ITEM_ID.match(item_id) or item_id in (".", ".."):
        require_session(request)
        return not_found_page(request)
    prelude = await _post_prelude(request, module_name, group_id)
    if isinstance(prelude, Response):
        return prelude
    session, form, gv = prelude
    g = gv.group
    item = next((i for i in gv.items or [] if i.id == item_id), None)
    if (
        not g.collection
        or operation not in g.operations
        or operation == "create"
        or item is None
        or not _offers(gv, item, operation)
    ):
        return not_found_page(request)
    if operation in CONFIRM and (form.get("_confirmed") or [""])[-1] != "yes":
        # Not reversible: nothing is sent before the dialog was confirmed (PLT-59-A1).
        confirm = f"/m/{module_name}/{group_id}/items/{item_id}/{operation}"
        return RedirectResponse(keep_from(request, confirm), 303)
    # The version the page or the dialog showed (If-Match), never the one just read: whoever
    # confirms an entry confirms what stood there, and a change in between is a conflict.
    seen = (form.get("_etag") or [""])[-1]
    if item.etag is not None and not ETAG.fullmatch(seen):
        return await _entry_changed(request, session, module_name, group_id)
    values: dict[str, Any] = {}
    if operation == "renew":
        date_fields = [f for f in gv.fields if f.type == "date" and editable(f)]
        values, errors = parse_form(g.id, date_fields, form, dt.date.today())
        if errors:
            return _group_page(
                request,
                session,
                gv,
                status_code=422,
                notice_kind="error",
                notice=_("Please check the new date."),
            )
    result = await client_of(request).operate_item(
        session,
        gv.module,
        g,
        replace(item, etag=seen if item.etag is not None else None),
        operation=operation,
        values=values,
        fields=gv.fields,
    )
    if result.status == "stale":
        return await _entry_changed(request, session, module_name, group_id)
    here = f"/m/{module_name}/{group_id}/items/{item_id}/{operation}"
    answer = _after_write(
        request,
        session,
        gv,
        result,
        form,
        retry_values=None,
        entry=True,
        dialog=here if operation in CONFIRM else None,
    )
    if answer is not None:
        return answer
    if operation in CONFIRM:
        # Pattern 4 receipt with the id that is in the audit row of this write.
        session.flash[gv.key] = {
            "kind": "done",
            "cid": result.correlation_id,
            "at": states.now(),
        }
    else:
        session.flash[gv.key] = {
            "kind": "saved",
            "undo_token": _offer_undo(session, gv, result.undo_token),
        }
    return RedirectResponse(keep_from(request, f"/m/{module_name}/{group_id}"), 303)


@router.get("/m/{module_name}/{group_id}/items/{item_id}/{operation}")
async def item_confirm(
    request: Request, module_name: str, group_id: str, item_id: str, operation: str
) -> Response:
    """The dialog of a final action as its own page (MF-44): pattern 4 or 5."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    if not ITEM_ID.match(item_id) or operation not in CONFIRM:
        return not_found_page(request)
    loaded = await _load(request, session, module_name, group_id)
    if isinstance(loaded, Response):
        return loaded
    _module, gv = loaded
    item = next((i for i in gv.items or [] if i.id == item_id), None)
    if not gv.writable or item is None or not _offers(gv, item, operation):
        return not_found_page(request)
    shown = _item_text(gv, item, lang)
    name = (shown[0][1] if shown else _("Entry"))[:OBJECT_MAX].strip() or _("Entry")
    name = " ".join(name.split())
    integration = pick(gv.module.title, lang)
    final = CONFIRM[operation]
    if final == "muster_5":
        title = states.pattern(lang, "destructive_title", object=name)
        sentence = states.pattern(lang, "destructive_final", object=name)
        submit = states.pattern(lang, "delete")
    else:
        title = states.pattern(lang, "confirm_title", integration=integration)
        sentence = _("“%(object)s” will be ended for good.") % {"object": name}
        submit = states.pattern(lang, "confirm_button")
    back = f"/m/{module_name}/{group_id}"
    return render(
        request,
        "confirm.html",
        session,
        title=title,
        final=final,
        integration=integration,
        function=_("End"),
        object=name,
        sentence=sentence,
        action=f"{back}/items/{item_id}/{operation}",
        back=back,
        hidden={"_etag": item.etag} if item.etag else {},
        labels={
            "integration": states.pattern(lang, "confirm_integration"),
            "function": states.pattern(lang, "confirm_function"),
            "object": states.pattern(lang, "confirm_object"),
            "cancel": states.pattern(lang, "cancel"),
            "submit": submit,
        },
    )


@router.post("/undo")
async def undo(request: Request) -> Response:
    """Take back a version 2 write with the module's token (MF-21).

    Only a token this session was handed and still within its window reaches the
    module; the module decides again and answers `undo_expired` when it is spent."""
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = form_of(await request.form())
    if not csrf_ok(request, session, (form.get("csrf_token") or [""])[-1]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    if set(form) != UNDO_FORM or any(len(v) != 1 or len(v[0]) > 128 for v in form.values()):  # noqa: PLR2004
        return error_page(request, 400, _("Error"), _("The request failed."))
    module_name, token = form["module"][0], form["undo_token"][0]
    offered = session.undo_tokens.pop(token, None)
    module = registry_of(request).module(module_name)
    if offered is None or offered[0] != module_name or module is None or module.api < 2:  # noqa: PLR2004
        return _undo_expired(request, session, lang)
    if not states.within_window(offered[2]):
        return _undo_expired(request, session, lang)
    result = await client_of(request).undo(session, module, token)
    if result.status == "ok":
        session.flash[offered[1]] = {"kind": "undone"}
        return RedirectResponse(f"/m/{offered[1]}", 303)
    if result.status == "undo_expired":
        return _undo_expired(request, session, lang, result.correlation_id)
    notice = states.for_write(result, lang, pick(module.title, lang), _) or states.stopped(
        lang, pick(module.title, lang), writing=True, correlation_id=result.correlation_id
    )
    return render(
        request,
        "error.html",
        session,
        WRITE_STATUS.get(result.status, 502),
        heading=states.pattern(lang, "undo"),
        notice=notice,
    )


def _undo_expired(
    request: Request, session: Session, lang: str, correlation_id: str = ""
) -> Response:
    _ = translator(request)
    return render(
        request,
        "error.html",
        session,
        409,
        heading=states.pattern(lang, "undo"),
        notice=states.undo_expired(lang, _, correlation_id),
    )


# -- search ------------------------------------------------------------------


@router.get("/search")
async def search(request: Request, q: str = "") -> Response:
    session = require_session(request)
    lang = lang_of(request, session)
    needle = q.strip().casefold()[:100]
    hits: list[dict[str, str]] = []
    if needle:
        for m in registry_of(request).modules:
            if m.module in session.hidden_modules:
                continue
            for g in m.groups:
                if f"{m.module}/{g.id}" in session.hidden_groups:
                    continue
                base = f"/m/{m.module}/{g.id}"
                if needle in (pick(g.title, lang) + " " + pick(g.description, lang)).casefold():
                    hits.append(
                        {
                            "href": base,
                            "title": pick(g.title, lang),
                            "where": pick(m.title, lang),
                            "text": pick(g.description, lang),
                        }
                    )
                for f in g.fields:
                    text = pick(f.title, lang) + " " + pick(f.hint, lang)
                    if needle in text.casefold():
                        hits.append(
                            {
                                "href": f"{base}#{g.id}--{f.key}",
                                "title": pick(f.title, lang),
                                "where": f"{pick(m.title, lang)} › {pick(g.title, lang)}",
                                "text": pick(f.hint, lang),
                            }
                        )
    return render(request, "search.html", session, q=q[:100], hits=hits)
