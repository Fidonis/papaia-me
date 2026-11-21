"""Rendering helpers shared by the routers.

Templates run with autoescape on; nothing is ever marked safe. Every text that
comes from a declaration or a module reaches the page through `t()` (pick a
language) and is escaped like any other value.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from papaia_kit.data_classes import UnknownDataClassError
from papaia_kit.data_classes import parse as parse_data_class

from app.auth.session import COOKIE, Session
from app.config import Settings
from app.core.registry import Registry
from app.core.text import pick
from app.i18n import choose, gettext_for

TEMPLATES = Path(__file__).resolve().parent / "templates"

env = Environment(
    loader=FileSystemLoader(TEMPLATES),
    autoescape=True,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


class NeedsLogin(Exception):  # noqa: N818 - a redirect, not a failure
    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


@dataclass
class NavGroup:
    module: str
    group: str
    title: str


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


def login_redirect(path: str) -> RedirectResponse:
    return RedirectResponse("/auth/login?next=" + quote(safe_next(path), safe="/"), 303)


def current_session(request: Request) -> Session | None:
    session: Session | None = request.app.state.sessions.from_cookie(request.cookies.get(COOKIE))
    return session


def require_session(request: Request) -> Session:
    session = current_session(request)
    if session is None:
        raise NeedsLogin(request.url.path)
    return session


def lang_of(request: Request, session: Session | None) -> str:
    settings: Settings = request.app.state.settings
    if session is None:
        return choose(None, None, settings.default_lang)
    return choose(session.lang, session.token_locale, settings.default_lang)


def nav(registry: Registry, session: Session | None, lang: str) -> list[NavGroup]:
    hidden = session.hidden_modules if session else set()
    out: list[NavGroup] = []
    for m in registry.modules:
        if m.module in hidden:
            continue
        for g in m.groups:
            out.append(NavGroup(m.module, g.id, pick(g.title, lang)))
    return out


def data_class_title(data_class: str) -> dict[str, str]:
    """Title of a class of the platform's eight-level scale (contract version 2), from
    the kit; the area's own wording covers the five names of version 1."""
    try:
        return dict(parse_data_class(data_class).title)
    except UnknownDataClassError:
        return {"de": data_class, "en": data_class}


def render(
    request: Request,
    template: str,
    session: Session | None,
    status_code: int = 200,
    **values: Any,
) -> HTMLResponse:
    settings: Settings = request.app.state.settings
    lang = lang_of(request, session)
    registry: Registry = request.app.state.registry.get()
    context: dict[str, Any] = {
        "lang": lang,
        "_": gettext_for(lang),
        "t": lambda text: pick(text, lang),
        "data_class_title": data_class_title,
        "session": session,
        "user_name": session.name if session else "",
        "csrf_token": session.csrf if session else "",
        "nav": nav(registry, session, lang) if session else [],
        "active": values.pop("active", ""),
        "account_url": settings.account_console,
        "path": request.url.path,
    }
    context.update(values)
    html = env.get_template(template).render(context)
    return HTMLResponse(html, status_code=status_code)


def translator(request: Request) -> Callable[[str], str]:
    return gettext_for(lang_of(request, current_session(request)))


def error_page(request: Request, status_code: int, heading: str, message: str) -> HTMLResponse:
    """An error as a page; `heading` and `message` are already translated."""
    session = current_session(request)
    return render(request, "error.html", session, status_code, heading=heading, message=message)
