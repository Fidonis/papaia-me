"""Application factory of `me-web`, the personal settings area."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

import httpx
import papaia_kit
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from papaia_kit.catalog import Catalog
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import envcontract
from app.audit import AuditHandOver, AuditLog, AuditRelay
from app.auth.oidc import OIDCClient
from app.auth.session import COOKIE, PendingSeal, SessionStore, expire_cookie
from app.auth.tokens import SessionEnded, TokenKeeper
from app.config import Settings, audit_tls, module_tls
from app.core.activity import AuditReader
from app.core.channel_test import ASSIST_MODULE, ChannelTester
from app.core.connection_registry import RegistryClient
from app.core.connections import ConnectionReader
from app.core.documents import DocumentsClient
from app.core.modules import ModuleClient, ModuleHttp
from app.core.notifications import PrefsClient
from app.core.prefs import PrefsClient as PlatformPrefsClient
from app.core.prefs import follow
from app.core.registry import RegistryCache
from app.routers import (
    activity,
    auth,
    connections,
    data,
    delegations,
    documents,
    groups,
    kit,
    memory,
    notifications,
    pages,
    platform_memory,
    platform_memory_shared,
    reminders,
    welcome,
)
from app.web import (
    NeedsLogin,
    current_session,
    error_page,
    login_redirect,
    not_found_page,
    page_of_step,
    translator,
)
from prefs.relay import RelayError, Signer

log = logging.getLogger(__name__)

KIT_VERSION = papaia_kit.__version__

# Files of the kit under a versioned path never change; they may be cached.
KIT_ASSETS = f"/_kit/{KIT_VERSION}/"
# Task sources are reached with the platform CA only, never with a module's own CA.
TASKS_TRUST = "papaia-tasks"
# The core service prefs: the platform CA and its own CA file only.
PREFS_TRUST = "prefs"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Fetch metadata of a request the browser made from this origin or by the person
# (address bar, bookmark); anything else is another site.
OWN_FETCH_SITES = frozenset({"same-origin", "none"})
# No page of a signed-in person is rendered under these paths.
NO_PAGE = ("/_kit/", "/auth/", "/healthz", "/readyz")


def foreign_origin(request: Request, own_origin: str) -> bool:
    """A writing request a page of another origin set off (security 1.8, ISB-T54).

    `Sec-Fetch-Site` and `Origin` are checked when the browser sends them; without
    either the synchronizer token of the form stays the control (OWASP CSRF).
    """
    site = request.headers.get("sec-fetch-site")
    if site is not None and site.lower() not in OWN_FETCH_SITES:
        return True
    origin = request.headers.get("origin")
    return origin is not None and origin.lower() != own_origin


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


def _refuse_foreign_writes(app: FastAPI, settings: Settings) -> None:
    """Refuse every writing request from another origin, with one audit row."""
    public = urlsplit(settings.public_url)
    own_origin = f"{public.scheme}://{public.netloc}".lower()

    @app.middleware("http")
    async def same_origin_writes(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # The provider's back-channel call carries no cookie; its logout token is the proof.
        if (
            request.method not in SAFE_METHODS
            and request.url.path != auth.BACKCHANNEL_PATH
            and foreign_origin(request, own_origin)
        ):
            session = current_session(request)
            if session is not None:
                app.state.audit.operation(
                    operation="request",
                    effect="write",
                    result="denied",
                    sub=session.sub,
                    role="server",
                    error_code="foreign_origin",
                )
            _ = translator(request)
            return error_page(
                request,
                403,
                _("Request refused"),
                _("The form has expired. Please reload the page."),
            )
        return await call_next(request)


def _follow_prefs(app: FastAPI) -> None:
    """Before a page of a signed-in person: language and appearance as `prefs` holds them.

    A change made in another module shows on the first byte of the area's next
    page (`app.core.prefs.follow`); a page is never held up or broken by `prefs`.
    A `pk_ui` that names an older record than `prefs` holds is renewed with the page."""

    @app.middleware("http")
    async def follow_prefs(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        client = getattr(request.app.state, "platform_prefs", None)
        current = None
        if (
            client is not None
            and request.method in ("GET", "HEAD")
            and not request.url.path.startswith(NO_PAGE)
        ):
            session = current_session(request)
            if session is not None:
                # On SessionEnded the page itself ends the session the way it always does.
                with contextlib.suppress(SessionEnded):
                    current = await follow(client, session, request.headers.get("cookie"))
        response = await call_next(request)
        if current is not None:
            groups.set_ui_cookie(request, response, current)
        return response


def _security_headers(app: FastAPI, csp: str) -> None:
    @app.middleware("http")
    async def headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = csp
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Pages of this origin learn the page a form came from (the frame's forms
        # answer 303 back to it); no other origin ever receives the address.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        if not request.url.path.startswith(KIT_ASSETS):
            # Every page may carry personal data: no browser, proxy or HTTP/1.0
            # cache keeps it (ME-36-A3), and "Back" after a sign-out finds nothing.
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response


async def _audit_http(
    settings: Settings, stack: AsyncExitStack, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient | None:
    """papaia-audit only with its own CA and the area's client certificate."""
    audit_context = audit_tls(settings) if settings.audit_url else None
    if audit_context is None:
        return None
    return await stack.enter_async_context(
        httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            verify=audit_context,
        )
    )


def _catalog_of(app: FastAPI) -> Callable[[], Catalog | None]:
    """The platform catalog as the module registry reads it (one reader per area)."""

    def current() -> Catalog | None:
        reader = app.state.registry.catalog
        return reader.get() if reader is not None else None

    return current


def _start_logs(settings: Settings, *, from_env: bool) -> None:
    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _quiet_logs()
    if from_env:
        # ME-26-A2: a variable given but not read is named at start, without its value.
        envcontract.report(os.environ, "me-web")


def _audit_relay(settings: Settings) -> AuditRelay | None:
    """The hand-over of the area's audit rows to `prefs`, checked at start.

    With `ME_AUDIT_CLIENT_DIR` the key of the source certificate must load and
    match its certificate, or the area does not start: it could not hand over a
    row. Messages name the folder and the kind of failure, never a file's content.
    """
    folder = settings.audit_client_dir
    if folder is None:
        log.warning(
            "no audit delivery configured (ME_AUDIT_CLIENT_DIR unset);"
            " audit rows go to the log only"
        )
        return None
    try:
        signer = Signer(folder)
    except RelayError as exc:
        raise SystemExit(f"audit hand-over: client files in {folder}: {exc.reason}") from None
    return AuditRelay(settings.prefs_url, signer)


def _audit_failed(request: Request) -> Response:
    """The answer of a request whose audit rows `prefs` did not take."""
    _ = translator(request)
    return error_page(request, 503, _("Error"), _("The request failed."))


def _lifespan(
    settings: Settings, transport: httpx.AsyncBaseTransport | None
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        audit: AuditLog = app.state.audit
        # Module calls: one client per module, trusting the platform CA and that
        # module's own CA file only.
        module_http = ModuleHttp(settings, transport)
        async with (
            AsyncExitStack() as stack,
            httpx.AsyncClient(transport=transport, follow_redirects=False) as http,
            httpx.AsyncClient(
                transport=transport,
                follow_redirects=False,
                trust_env=False,
                verify=module_tls(settings, TASKS_TRUST),
            ) as tasks_http,
            httpx.AsyncClient(
                transport=transport,
                follow_redirects=False,
                trust_env=False,
                verify=module_tls(settings, PREFS_TRUST),
            ) as prefs_http,
        ):
            if audit.relay is not None:
                audit.relay.client = prefs_http
            app.state.oidc = oidc = OIDCClient(settings, http)
            app.state.tasks_http = tasks_http
            keeper = TokenKeeper.create(oidc, http, audit)
            app.state.modules = ModuleClient(settings, module_http, keeper, audit=audit)
            # Connections (MF-16): the same per-name clients, each trusting its own CA only.
            app.state.connections = ConnectionReader(settings, module_http.client, keeper)
            # The connection registry (ME-13): address from the catalog entry
            # `connect` only, the person's token, mutual TLS.
            app.state.connection_registry = RegistryClient(
                settings, keeper, audit, _catalog_of(app), transport
            )
            # "Meine Dokumente" (#99): the catalog entry that declares the personal
            # operations, the person's token of its audience, its own CA only.
            app.state.documents = DocumentsClient(
                settings, module_http.client, keeper, audit, _catalog_of(app)
            )
            audit_http = await _audit_http(settings, stack, transport)
            app.state.audit_reads = AuditReader(settings, audit_http, keeper)
            # The core service `prefs` (MF-12, MF-40): the person's token of its audience.
            app.state.prefs = PrefsClient(settings, keeper, audit, transport)
            # "Testnachricht senden" (ME-07-A8): mail through prefs, the chat window
            # through the assistant at the catalog entry assist.me; the area sends nothing.
            app.state.channel_tests = ChannelTester(
                settings,
                keeper,
                audit,
                catalog=_catalog_of(app),
                prefs=app.state.prefs,
                chat_http=module_http.client(ASSIST_MODULE),
            )
            # Language, appearance and time zone in `prefs` (MF-13), same audience.
            app.state.platform_prefs = PlatformPrefsClient(settings, prefs_http, keeper)
            # Beside the start, which does not wait for the provider.
            checked = asyncio.create_task(oidc.check_logout_endpoint())
            try:
                yield
            finally:
                checked.cancel()
                # Its end is awaited before the HTTP client it uses closes.
                await asyncio.gather(checked, return_exceptions=True)
                await module_http.aclose()
                await app.state.prefs.aclose()
                # Rows written outside a request, before the client to prefs closes.
                await audit.hand_over([])
                if audit.relay is not None:
                    audit.relay.client = None

    return lifespan


def _error_handlers(app: FastAPI) -> None:
    @app.exception_handler(NeedsLogin)
    async def needs_login(request: Request, exc: NeedsLogin) -> Response:
        return login_redirect(exc.path, again=exc.again)

    @app.exception_handler(SessionEnded)
    async def session_ended(request: Request, exc: SessionEnded) -> Response:
        # The reason is a fixed text of the area, never one of the provider and never a token.
        log.info("session ended: %s", exc)
        session = current_session(request)
        if session is not None:
            request.app.state.sessions.drop(session.id)
        step = page_of_step(request)
        response = login_redirect(step or request.url.path, again=step is not None)
        expire_cookie(response, COOKIE, "/", secure=request.app.state.settings.secure_cookies)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        _ = translator(request)
        if exc.status_code in (404, 405):  # noqa: PLR2004
            return not_found_page(request)
        return error_page(request, exc.status_code, _("Error"), _("The request failed."))

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> Response:
        _ = translator(request)
        return error_page(request, 400, _("Error"), _("The request failed."))


def _health(app: FastAPI) -> None:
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


def create_app(
    settings: Settings | None = None, *, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    from_env = settings is None
    settings = settings or Settings.from_env()
    _start_logs(settings, from_env=from_env)
    relay = _audit_relay(settings)

    app = FastAPI(
        title="papaia me",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(settings, transport),
    )
    app.state.settings = settings
    app.state.sessions = SessionStore(
        settings.session_idle_seconds, settings.session_max_seconds, settings.session_secret
    )
    app.state.pending = PendingSeal()
    app.state.registry = RegistryCache(settings.registry_path, settings.catalog_path)
    app.state.audit = audit = AuditLog(settings.client_id, relay)

    # The last middleware added runs first: the security headers wrap every answer,
    # also the one that replaces a request whose audit rows prefs did not take; the
    # hand-over wraps the refusal of foreign writes, which writes a row too.
    _refuse_foreign_writes(app, settings)
    # Inside the hand-over: a refused exchange during the reload leaves audit rows.
    _follow_prefs(app)
    app.add_middleware(AuditHandOver, audit=audit, failed=_audit_failed)
    _security_headers(app, _csp(settings))
    _error_handlers(app)
    _health(app)

    # `groups` before `pages`: `/groups/platform` is not a module.
    # `data` before `memory`: `/memory/export` is the export of 'Meine Daten'. The pages of
    # the platform's memory come before the memory of an add-on, whose entries are
    # `/memory/{entry_id}`; without the core service they do not exist.
    routers = (
        activity,
        auth,
        connections,
        data,
        platform_memory_shared,
        platform_memory,
        memory,
        documents,
        reminders,
        delegations,
        kit,
        groups,
        pages,
        notifications,
        welcome,
    )
    for module in routers:
        app.include_router(module.router)
    return app
