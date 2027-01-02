"""Rendering helpers shared by the routers.

Templates run with autoescape on; nothing is ever marked safe. Every text that
comes from a declaration or a module reaches the page through `t()` (pick a
language) and is escaped like any other value.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import papaia_kit
from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape
from papaia_kit.catalog import ReturnTarget, resolve_from
from papaia_kit.correlation import new_correlation_id
from papaia_kit.data_classes import UnknownDataClassError
from papaia_kit.data_classes import parse as parse_data_class
from papaia_kit.errors import load_catalog
from papaia_kit.ui import extend_environment
from papaia_kit.ui.prefs import COOKIE_NAME as UI_COOKIE
from papaia_kit.ui.prefs import SIDEBAR_COOKIE, sidebar_set_cookie

from app import shell
from app.auth.session import COOKIE, Session
from app.config import Settings
from app.core import memory_place, states
from app.core.own_surface import is_grant
from app.core.registry import Registry
from app.core.text import pick
from app.i18n import choose, gettext_for, ngettext_for

KIT_VERSION = papaia_kit.__version__
log = logging.getLogger(__name__)

TEMPLATES = Path(__file__).resolve().parent / "templates"
KIT_CSS = f"/_kit/{KIT_VERSION}/css/papaia-kit.css"
# The kit's symbols, served by routers/kit.py from the vendored kit.
KIT_SPRITE = f"/_kit/{KIT_VERSION}/icons/sprite.svg"
MAX_NAV_ROWS = 30
MAX_NAV_GROUPS = 12
# The way back to the calling module (MF-05): `?from=<module>:<target>:<key>`.
FROM = "from"

env = Environment(
    loader=FileSystemLoader(TEMPLATES),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)
# The kit's macros (`{% import "pk/components.html" as pk with context %}`): the
# kit's loader comes after the area's own, so an own template of the same name wins.
extend_environment(env, sprite=KIT_SPRITE)

# Attributes the area's tests and checks find its blocks by (`data-me-*`); a kit
# macro has no place for them, so `hook` adds one to the first element it names.
HOOKS = frozenset({"data-me-tile", "data-me-count", "data-me-connection", "data-me-registry"})
# Characters a kit macro refuses in a shown text (control, format, private use,
# surrogate, line and paragraph separators), and its longest text.
HIDDEN = frozenset({"Cc", "Cf", "Co", "Cs", "Zl", "Zp"})
SHOWN_MAX = 2000


def hook(markup: object, tag: str, name: str, value: object) -> Markup:
    """`markup` with `name="value"` on its first `<tag` element; the value is escaped."""
    if name not in HOOKS or not tag.isalpha():
        raise ValueError(f"unknown hook {name!r} on {tag!r}")
    html = str(markup if isinstance(markup, Markup) else escape(markup))
    start = html.find(f"<{tag}")
    end = start + len(tag) + 1
    if start < 0 or html[end : end + 1] not in (" ", ">"):
        raise ValueError(f"no element {tag!r} to carry {name!r}")
    return Markup(f'{html[:end]} {name}="{escape(str(value))}"{html[end:]}')  # noqa: S704


def shown(value: object) -> str:
    """A text of a module or the catalog as a kit macro takes it: without hidden
    characters, at most SHOWN_MAX characters, never empty."""
    text = "".join(
        " " if unicodedata.category(ch) in HIDDEN else ch for ch in str(value or "")
    ).strip()
    if len(text) > SHOWN_MAX:
        text = text[: SHOWN_MAX - 1] + "…"
    return text or "–"


env.filters["hook"] = hook
env.filters["shown"] = shown


class NeedsLogin(Exception):  # noqa: N818 - a redirect, not a failure
    def __init__(self, path: str, *, again: bool = False) -> None:
        super().__init__(path)
        self.path, self.again = path, again


# A step on the entries of a group. Only a final one has a page of its own, its dialog.
_STEP = re.compile(r"(/m/[^/]+/[^/]+)/items(?:/[^/]+/(?P<step>[^/]+))?")
_WITH_DIALOG = frozenset({"end", "delete"})


def page_of_step(request: Request) -> str | None:
    """The page a person comes back to when a sign-in came between her and a step on an entry:
    the dialog of a final step, else the group. None when the request is no such step."""
    step = _STEP.fullmatch(request.url.path) if request.method == "POST" else None
    if step is None:
        return None
    return request.url.path if step["step"] in _WITH_DIALOG else step[1]


@dataclass
class NavGroup:
    module: str
    group: str
    title: str
    # The page of the group: its own for a group with a role that has one (MF-14).
    href: str = ""
    symbol: str = "settings"


# Collections with a role that has a page of its own (MF-14, MF-15).
OWN_PAGES = {"memory": "/memory", "reminders": "/reminders"}
MEMORY = "/memory"
# The pages below the memory of the platform (routers/platform_memory.py).
MEMORY_PARTS = tuple(
    f"{MEMORY}/{part}" for part in ("mine", "proposals", "shared", "teams", "settings")
)
# The kit's symbols of the module rows (shell.md section 15): the open sidebar shows row
# symbols only when every row has one. A group without an entry here is a form of settings.
GROUP_SYMBOLS = {"memory": "sticky-note", "reminders": "clock"}
GROUP_SYMBOL = "settings"


def safe_next(raw: str | None) -> str:
    """A same-origin path to return to, else `/`."""
    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return "/"
    if any(ch in raw for ch in ("\\", "\x00", "\n", "\r", "\t")):
        return "/"
    parts = urlsplit(raw)
    if parts.scheme or parts.netloc:
        return "/"
    return raw


def sign_in_path(path: str, back: str, *, cancel: str | None = None, again: bool = False) -> str:
    """`path` of the sign-in (`/auth/login`, `/auth/step-up`) with where to go afterwards.

    `again`: the sign-in interrupts a step, which is not carried out by itself afterwards.

    The slashes are encoded as well: the rules against common exploits of a proxy in front
    refuse a parameter that reads `=/m/`, as every page of a module's group has it."""
    query = "next=" + quote(back, safe="")
    if cancel is not None:
        query += "&cancel=" + quote(cancel, safe="")
    return f"{path}?{query}" + ("&again=1" if again else "")


def login_redirect(path: str, *, again: bool = False) -> RedirectResponse:
    return RedirectResponse(sign_in_path("/auth/login", safe_next(path), again=again), 303)


def current_session(request: Request) -> Session | None:
    session: Session | None = request.app.state.sessions.from_cookie(request.cookies.get(COOKIE))
    return session


def require_session(request: Request) -> Session:
    session = current_session(request)
    if session is None:
        # The way back (MF-05) survives the sign-in: the page is asked for again with it.
        step = page_of_step(request)
        raise NeedsLogin(keep_from(request, step or request.url.path), again=step is not None)
    return session


def return_target(request: Request) -> ReturnTarget | None:
    """The calling module named by `from`, resolved by the kit against the catalog only.

    The parameter never carries an address: an unknown module or target, any other
    character or a value too long is dropped without a word (MF-05, interface spec
    2.5). Without a catalog there is nothing to return to.
    """
    values = request.query_params.getlist(FROM)
    if len(values) != 1:
        return None
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    if catalog is None:
        return None
    return resolve_from(catalog, values[0])


def from_value(request: Request) -> str | None:
    """The `from` value of this request when it resolves, to be passed on unchanged."""
    target = return_target(request)
    if target is None:
        return None
    # resolve_from accepted it: only [a-z0-9._~:-] and at most 256 characters.
    return request.query_params[FROM]


def keep_from(request: Request, path: str) -> str:
    """`path` of this area with the way back of the current request (MF-05)."""
    value = from_value(request)
    if value is None:
        return path
    return f"{path}{'&' if '?' in path else '?'}{FROM}={quote(value, safe=':~-.')}"


def lang_of(request: Request, session: Session | None) -> str:
    settings: Settings = request.app.state.settings
    if session is None:
        return choose(None, None, settings.default_lang)
    return choose(session.lang, session.token_locale, settings.default_lang)


def time_zone_of(request: Request, session: Session) -> str:
    """The time zone the person chose, else the one of the installation."""
    settings: Settings = request.app.state.settings
    return session.time_zone or settings.default_time_zone


def nav(registry: Registry, session: Session | None, lang: str) -> list[NavGroup]:
    hidden = session.hidden_modules if session else set()
    pages = {**OWN_PAGES, "memory": memory_place.addon_page(registry, hidden)}
    out: list[NavGroup] = []
    for m in registry.modules:
        # The memory of the platform is a page of the area (`frame_nav`), no module's row.
        if m.module in hidden or memory_place.is_own(m):
            continue
        for g in m.groups:
            if session is not None and f"{m.module}/{g.id}" in session.hidden_groups:
                continue
            if is_grant(m, g):
                continue  # it stands on "In meinem Namen", which has a row of its own
            href = pages.get(g.role or "", "") if g.collection else ""
            href = href or f"/m/{m.module}/{g.id}"
            symbol = GROUP_SYMBOLS.get(g.role or "", GROUP_SYMBOL)
            out.append(NavGroup(m.module, g.id, pick(g.title, lang), href, symbol))
    return out


def frame_nav(request: Request, registry: Registry, session: Session, lang: str) -> dict[str, Any]:
    """The navigation of the area after the fixed first row "Übersicht" (MF-04).

    The area's own pages come first, with the help page last; then the settings that
    hold for every module (MF-13) and the pages of the core service `prefs` (MF-12);
    then one group per module with its settings, named by the module. The kit's frame
    takes at most MAX_NAV_GROUPS groups: modules beyond the last one share it, each
    row with the module's name in front."""
    _ = gettext_for(lang)
    # "Meine Dokumente" only while the catalog declares the personal operations (#99).
    app = getattr(request, "app", None)
    client = getattr(app.state, "documents", None) if app is not None else None
    own_documents = (
        [{"label": _("My documents"), "href": "/documents", "symbol": "file-text"}]
        if client is not None and client.source() is not None
        else []
    )
    own = memory_place.of(registry, session.hidden_modules)
    own_memory = [{"label": _("Memory"), "href": MEMORY, "symbol": "sticky-note"}] if own else []
    groups: list[dict[str, Any]] = [
        {
            "label": _("My area"),
            "items": [
                *own_memory,
                {"label": _("My data"), "href": "/data", "symbol": "database"},
                *own_documents,
                {"label": _("In my name"), "href": "/delegations", "symbol": "key"},
                {"label": _("My connections"), "href": "/integrations", "symbol": "plug"},
                {"label": _("Activity"), "href": "/activity", "symbol": "history"},
                {"label": _("Search"), "href": "/search", "symbol": "search"},
                # The account console of the sign-in service is linked from "Konto".
                {"label": _("Account"), "href": "/account", "symbol": "user"},
                {"label": _("Help"), "href": "/help", "symbol": "help"},
            ],
        },
        {
            "label": _("Settings for all modules"),
            "items": [
                {
                    "label": _("Language and appearance"),
                    "href": "/groups/platform",
                    "symbol": "language",
                },
                {"label": _("Notifications"), "href": "/notifications", "symbol": "bell"},
            ],
        },
    ]
    rows = nav(registry, session, lang)
    titles = {m.module: shell.label(pick(m.title, lang), m.module) for m in registry.modules}
    modules = list(dict.fromkeys(item.module for item in rows))
    room = MAX_NAV_GROUPS - len(groups)
    cut = len(modules) if len(modules) <= room else room - 1
    single, shared = modules[:cut], modules[cut:]
    # A module's group named like a row above ("Benachrichtigungen") carries the module's
    # name, so the two rows can be told apart ("Flow-Benachrichtigungen").
    fixed = {item["label"].casefold() for g in groups for item in g["items"]}
    for module in single:
        items = [
            {
                "label": shell.label(
                    _("%(group)s of %(module)s") % {"group": item.title, "module": titles[module]}
                    if item.title.casefold() in fixed
                    else item.title,
                    item.group,
                ),
                "href": item.href,
                "symbol": item.symbol,
            }
            for item in rows
            if item.module == module
        ]
        groups.append({"label": titles[module], "items": items[:MAX_NAV_ROWS]})
    if shared:
        items = [
            {
                "label": shell.label(f"{titles[item.module]}: {item.title}", item.group),
                "href": item.href,
                "symbol": item.symbol,
            }
            for item in rows
            if item.module in shared
        ]
        groups.append({"label": _("More module settings"), "items": items[:MAX_NAV_ROWS]})
    current = request.url.path
    if own and current.startswith(MEMORY_PARTS):
        # The parts of the memory are one row of the navigation.
        current = MEMORY
    return {"current": current, "groups": groups}


def data_class_title(data_class: str) -> dict[str, str]:
    """Title of a class of the platform's eight-level scale (contract version 2), from
    the kit; the area's own wording covers the five names of version 1."""
    try:
        return dict(parse_data_class(data_class).title)
    except UnknownDataClassError:
        return {"de": data_class, "en": data_class}


def _blocks(template: str, context: dict[str, Any]) -> tuple[str, Markup]:
    """Title (as plain text) and content of a page template."""
    tmpl = env.get_template(template)
    ctx = tmpl.new_context(context)
    # The blocks come out of the autoescaping environment: every value in them is
    # already escaped, so the joined output is markup, and the title its text.
    title = Markup("".join(tmpl.blocks["title"](ctx))).unescape().strip()  # noqa: S704
    return title, Markup("".join(tmpl.blocks["content"](ctx)))  # noqa: S704


def render(
    request: Request,
    template: str,
    session: Session | None,
    status_code: int = 200,
    **values: Any,
) -> HTMLResponse:
    """A page: the template's content in the kit's frame (plain without a session)."""
    settings: Settings = request.app.state.settings
    lang = lang_of(request, session)
    _ = gettext_for(lang)
    cache = request.app.state.registry
    registry: Registry = cache.get()
    crumbs = values.pop("crumbs", None)
    primary = values.pop("primary", None)
    context: dict[str, Any] = {
        "lang": lang,
        # The kit's macros (`import "pk/components.html" as pk with context`) read the
        # language for their fixed texts and the token of their forms; the area's own
        # forms carry their field `csrf_token`.
        "pk_lang": lang,
        "pk_csrf": session.csrf if session else "",
        "_": _,
        "ngettext": ngettext_for(lang),
        "t": lambda text: pick(text, lang),
        "data_class_title": data_class_title,
        "session": session,
        "user_name": session.name if session else "",
        "csrf_token": session.csrf if session else "",
        "account_url": settings.account_console,
        "path": request.url.path,
        "reference_label": states.reference_label(lang),
        "undo_ms": states.UNDO_WINDOW_MS,
        # Form targets and follow-up links keep the way back (MF-05).
        "keep": lambda path: keep_from(request, path),
        "from_value": from_value(request) if session is not None else None,
    }
    context.update(values)
    title, body = _blocks(template, context)
    title = shell.label(title, _("My area"))
    if session is None:
        html = env.get_template("plain.html").render(
            lang=lang,
            title=title,
            body=body,
            css=KIT_CSS,
            kit_version=KIT_VERSION,
            skip=shell.texts(lang)["skip"],
            module=shell.own_module()["title"][lang],
            installation=settings.installation_name,
        )
        return HTMLResponse(html, status_code=status_code)
    catalog = cache.catalog.get() if cache.catalog is not None else None
    if crumbs is None and request.url.path != "/":
        crumbs = [{"label": shell.texts(lang)["overview"], "href": "/"}, {"label": title}]
    page: dict[str, Any] = {"title": title}
    target = return_target(request)
    # A stopped calling module gets no link: the area never shows a dead one (ME-28-A4).
    if target is not None and target.running:
        page["back"] = {"module": target.module, "href": target.url}
    if crumbs:
        page["breadcrumb"] = crumbs
    if primary:
        page["primary_action"] = primary
    doc = shell.document(
        catalog=catalog,
        installation=settings.installation_name,
        person=shell.label(session.name, session.sub),
        roles=session.roles,
        lang=lang,
        language_setting=session.lang or "browser",
        theme=session.appearance or "system",
        sidebar=request.cookies.get(SIDEBAR_COOKIE, "pinned"),
        csrf=session.csrf,
        page=page,
        nav=frame_nav(request, registry, session, lang),
    )
    html = shell.frame(shell.checked(doc, settings.installation_name), body)
    return HTMLResponse(html, status_code=status_code)


def _drop_host_cookie(response: Response, name: str, settings: Settings, httponly: bool) -> None:
    """Remove a host-only frame cookie left from before the platform domain was set, so it
    cannot hide the new one: the browser would send both."""
    if settings.cookie_domain is not None:
        response.delete_cookie(
            name, path="/", secure=settings.secure_cookies, httponly=httponly, samesite="lax"
        )


def set_ui_frame_cookie(request: Request, response: Response, value: str) -> None:
    """`pk_ui` of the kit's frame, a session cookie scripts may read.

    With `ME_COOKIE_DOMAIN` it is set for the platform domain, so every module
    below it reads the same value. Without the setting it stays a cookie of the
    area's own host."""
    settings: Settings = request.app.state.settings
    _drop_host_cookie(response, UI_COOKIE, settings, httponly=False)
    response.set_cookie(
        UI_COOKIE,
        value,
        path="/",
        domain=settings.cookie_domain,
        secure=settings.secure_cookies,
        httponly=False,
        samesite="lax",
    )


def set_sidebar_cookie(request: Request, response: Response, value: str) -> None:
    """`pk_sidebar` as the kit writes it (shell.md section 7), for the domain of `pk_ui`:
    every module opens the sidebar the way the person left it."""
    settings: Settings = request.app.state.settings
    _drop_host_cookie(response, SIDEBAR_COOKIE, settings, httponly=True)
    response.headers.append(
        "set-cookie",
        sidebar_set_cookie(value, domain=settings.cookie_domain, secure=settings.secure_cookies),
    )


def contact_name(request: Request, lang: str) -> str:
    """The installation's contact point from the catalog branding, else the kit's
    general wording ("Ihre Ansprechstelle")."""
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    contact = ((catalog.branding if catalog is not None else None) or {}).get("contact") or {}
    name = contact.get("name") if isinstance(contact, Mapping) else None
    if isinstance(name, str) and name.strip():
        return shown(name)
    return str(load_catalog().contact_default[lang])


# A contact address fit for a mailto link (catalog: branding.contact.mail).
MAIL = re.compile(r"^[^@\s?&#%<>\"]+@[^@\s?&#%<>\"]+\.[^@\s?&#%<>\"]+$")


def contact_of(request: Request) -> tuple[str | None, str | None]:
    """Name and mail address of the installation's contact point (catalog branding)."""
    cache = request.app.state.registry
    catalog = cache.catalog.get() if cache.catalog is not None else None
    branding = (catalog.branding if catalog is not None else None) or {}
    contact = branding.get("contact")
    if not isinstance(contact, Mapping):
        return None, None
    name, mail = contact.get("name"), contact.get("mail")
    return (
        name if isinstance(name, str) and name else None,
        mail if isinstance(mail, str) and MAIL.match(mail) else None,
    )


def mailto(mail: str | None, subject: str, body: str) -> str | None:
    """A prepared mail for the person's own mail program; the area sends nothing itself."""
    if mail is None:
        return None
    query = f"subject={quote(subject, safe='')}&body={quote(body, safe='')}"
    return f"mailto:{quote(mail, safe='@')}?{query}"


def translator(request: Request) -> Callable[[str], str]:
    return gettext_for(lang_of(request, current_session(request)))


def error_page(request: Request, status_code: int, heading: str, message: str) -> HTMLResponse:
    """An error as a page; `heading` and `message` are already translated."""
    session = current_session(request)
    return render(request, "error.html", session, status_code, heading=heading, message=message)


def not_found_page(request: Request) -> HTMLResponse:
    """MF-08 "Nicht gefunden": unknown, foreign or refused alike, always 404 and the
    same size (ME-32); the id is in the area's log."""
    session = current_session(request)
    title, text, todo = states.not_found(lang_of(request, session))
    correlation_id = new_correlation_id()
    log.info("me.state state=not_found correlation_id=%s", correlation_id)
    return render(
        request,
        "error.html",
        session,
        404,
        heading=title,
        message=text,
        todo=todo,
        correlation_id=correlation_id,
        symbol="search",
    )
