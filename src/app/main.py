"""Application factory of `me-web`, the personal settings area."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth.oidc import OIDCClient
from app.auth.session import COOKIE, PendingSeal, SessionStore
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings
from app.core.modules import ModuleClient, ModuleHttp
from app.core.registry import RegistryCache
from app.routers import auth, data, pages
from app.web import NeedsLogin, current_session, error_page, login_redirect, translator

STATIC = Path(__file__).resolve().parent / "static"


def _csp(settings: Settings) -> str:
    # No inline script, no foreign source; the provider is a form target only
    # because a step-up starts from a form post and ends there by redirect.
    return (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "font-src 'self'; connect-src 'self'; "
        f"form-action 'self' {settings.issuer_origin}; "
        "frame-ancestors 'none'; base-uri 'none'"
    )


class QueryFilter(logging.Filter):
    """Drops the query string from the server's access lines.

    The settings search sends what a person typed as `q`; a log line is no place for
    it (concept 3.6: who, which module, result; never a value)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):  # noqa: PLR2004
            path, _, query = args[2].partition("?")
            if query:
                record.args = (*args[:2], path, *args[3:])
        return True


def _quiet_logs() -> None:
    # The client library logs every request line at INFO, query string included: a
    # person search would name who was looked for. Only its warnings are kept.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, QueryFilter) for f in access.filters):
        access.addFilter(QueryFilter())


def create_app(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    settings = settings or Settings.from_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    _quiet_logs()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Module calls: one client per module, trusting the platform CA and that
        # module's own CA file only.
        module_http = ModuleHttp(settings, transport)
        async with httpx.AsyncClient(transport=transport, follow_redirects=False) as http:
            oidc = OIDCClient(settings, http)
            app.state.oidc = oidc
            app.state.modules = ModuleClient(settings, module_http, TokenKeeper(oidc))
            try:
                yield
            finally:
                await module_http.aclose()

    app = FastAPI(
        title="papaia me", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.settings = settings
    app.state.sessions = SessionStore(settings.session_idle_seconds, settings.session_max_seconds)
    app.state.pending = PendingSeal()
    app.state.registry = RegistryCache(settings.registry_path)
    csp = _csp(settings)

    @app.middleware("http")
    async def headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(NeedsLogin)
    async def needs_login(request: Request, exc: NeedsLogin) -> Response:
        return login_redirect(exc.path)

    @app.exception_handler(SessionEnded)
    async def session_ended(request: Request, exc: SessionEnded) -> Response:
        session = current_session(request)
        if session is not None:
            request.app.state.sessions.drop(session.id)
        response = login_redirect(request.url.path)
        response.delete_cookie(COOKIE, path="/")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        _ = translator(request)
        if exc.status_code == 404:  # noqa: PLR2004
            return error_page(request, 404, _("Not found"), _("This page does not exist."))
        if exc.status_code == 405:  # noqa: PLR2004
            return error_page(request, 405, _("Not found"), _("This page does not exist."))
        return error_page(request, exc.status_code, _("Error"), _("The request failed."))

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> Response:
        _ = translator(request)
        return error_page(request, 400, _("Error"), _("The request failed."))

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> Response:
        # Only the area itself and the provider; a missing module is not our failure.
        ok = await request.app.state.oidc.ready()
        body = {
            "status": "ok" if ok else "degraded",
            "identity_provider": "ok" if ok else "unreachable",
        }
        return JSONResponse(body, status_code=200 if ok else 503)

    app.include_router(auth.router)
    app.include_router(data.router)
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
