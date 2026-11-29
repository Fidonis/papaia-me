"""Routes the kit's frame expects of every module (shell contract 2, 4 and 7).

- `/_kit/<kit version>/…`: stylesheet, script, symbols and fonts, served from the
  vendored kit wheel (no copy in this repository, ME-41-A1).
- `/_kit/brand/logo`: the installation's logo `platform/brand-logo` next to the
  catalog, only while its SHA-256 equals `branding.logo_sha256`.
- `POST /_kit/sidebar`, `/_kit/appearance`, `/_kit/language`: the footer and
  account menu forms (`pk_csrf`); each answers `303` back to the page it came
  from and writes one audit row without the value. Appearance and language are
  written to the person's record in `prefs`, the one source for every surface
  (MF-13, UXB-P01); the sidebar is a cookie of this browser.
- `/_kit/signed-out`: the page after signing out (one address for all modules).
"""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import papaia_kit
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit import ui_dist_dir

from app.audit import AuditLog
from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.config import Settings
from app.routers.groups import set_ui_cookie, write_one
from app.shell import LANGUAGE_SETTINGS, SIDEBARS
from app.web import (
    SIDEBAR_COOKIE,
    NeedsLogin,
    current_session,
    error_page,
    render,
    safe_next,
    translator,
)

KIT_VERSION = papaia_kit.__version__

router = APIRouter()

SIDEBAR_MAX_AGE = 365 * 24 * 3600
APPEARANCES = ("light", "dark")
MAX_LOGO_BYTES = 512 * 1024
# Folders of the kit's dist directory a page may load, and the file types in each.
ASSETS = {"css": {".css"}, "js": {".js"}, "icons": {".svg"}, "fonts": {".woff2"}}
TYPES = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml"}
FORM_FIELDS = {"pk_csrf"}
Kind = Literal["sidebar", "appearance", "language"]


def _asset(version: str, folder: str, name: str) -> Path | None:
    suffixes = ASSETS.get(folder)
    if version != KIT_VERSION or suffixes is None:
        return None
    if "/" in name or "\\" in name or name.startswith(".") or Path(name).suffix not in suffixes:
        return None
    path = ui_dist_dir() / folder / name
    return path if path.is_file() else None


@router.get("/_kit/{version}/{folder}/{name}", include_in_schema=False)
async def kit_asset(version: str, folder: str, name: str) -> Response:
    path = _asset(version, folder, name)
    if path is None:
        return Response(status_code=404)
    media = TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0] or "font/woff2"
    # The path names the kit version: the bytes never change under it.
    return Response(
        path.read_bytes(),
        media_type=media,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


def _logo_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    head = data[:256].lstrip()
    if head.startswith((b"<svg", b"<?xml")):
        return "image/svg+xml"
    return None


@router.get("/_kit/brand/logo", include_in_schema=False)
async def brand_logo(request: Request) -> Response:
    reader = request.app.state.registry.catalog
    catalog = reader.get() if reader is not None else None
    branding = catalog.branding if catalog is not None else None
    digest = str((branding or {}).get("logo_sha256") or "").removeprefix("sha256:")
    settings: Settings = request.app.state.settings
    path = settings.catalog_path.parent / "brand-logo"
    if not digest:
        return Response(status_code=404)
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_LOGO_BYTES + 1)
    except OSError:
        return Response(status_code=404)
    media = _logo_type(data)
    if len(data) > MAX_LOGO_BYTES or media is None or hashlib.sha256(data).hexdigest() != digest:
        return Response(status_code=404)
    # A logo is shown, never run: no script in an SVG gets to execute.
    return Response(
        data,
        media_type=media,
        headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"},
    )


def _back(request: Request) -> str:
    """The page the form was sent from, if it is a page of this area; else the overview."""
    referer = request.headers.get("referer") or ""
    settings: Settings = request.app.state.settings
    own = urlsplit(settings.public_url)
    parts = urlsplit(referer)
    if (parts.scheme, parts.netloc) != (own.scheme, own.netloc):
        return "/"
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    return safe_next(path)


async def _choice(
    request: Request, kind: Kind, allowed: tuple[str, ...]
) -> tuple[Session, str] | Response:
    session = current_session(request)
    if session is None:
        raise NeedsLogin("/")
    _ = translator(request)
    form = await request.form()
    names = set(form.keys())
    values = form.getlist(kind)
    token = form.get("pk_csrf")
    if not csrf_ok(request, session, token if isinstance(token, str) else None):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    value = values[0] if len(values) == 1 else None
    if names - FORM_FIELDS - {kind} or not isinstance(value, str) or value not in allowed:
        return error_page(request, 400, _("Error"), _("The request failed."))
    return session, value


async def _to_prefs(request: Request, *, operation: str, name: str, value: str) -> Response:
    """Write one display setting to `prefs`; back to the page, or say nothing was saved."""
    session = current_session(request)
    if session is None:
        raise NeedsLogin("/")
    platform = await write_one(request, session, operation=operation, name=name, value=value)
    if platform is None:
        _ = translator(request)
        return error_page(
            request,
            503,
            _("Not saved"),
            _("The setting could not be saved. Please try again later."),
        )
    response = RedirectResponse(_back(request), 303)
    set_ui_cookie(request, response, platform)
    return response


@router.post("/_kit/sidebar", include_in_schema=False)
async def sidebar(request: Request) -> Response:
    chosen = await _choice(request, "sidebar", SIDEBARS)
    if isinstance(chosen, Response):
        return chosen
    audit: AuditLog = request.app.state.audit
    audit.operation(
        operation="sidebar", effect="write", result="allowed", sub=chosen[0].sub, role="server"
    )
    settings: Settings = request.app.state.settings
    response = RedirectResponse(_back(request), 303)
    response.set_cookie(
        SIDEBAR_COOKIE,
        chosen[1],
        max_age=SIDEBAR_MAX_AGE,
        path="/",
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
    )
    return response


@router.post("/_kit/appearance", include_in_schema=False)
async def appearance(request: Request) -> Response:
    chosen = await _choice(request, "appearance", APPEARANCES)
    if isinstance(chosen, Response):
        return chosen
    return await _to_prefs(request, operation="appearance", name="appearance", value=chosen[1])


@router.post("/_kit/language", include_in_schema=False)
async def language(request: Request) -> Response:
    chosen = await _choice(request, "language", LANGUAGE_SETTINGS)
    if isinstance(chosen, Response):
        return chosen
    return await _to_prefs(request, operation="language", name="locale", value=chosen[1])


@router.get("/_kit/signed-out", include_in_schema=False)
async def signed_out(request: Request) -> Response:
    return render(request, "signed_out.html", None)
