"""Settings of `me-web`, read from the environment once at start.

The area holds no secrets of its own beyond its client secret; everything it
shows comes from the modules at the moment a person asks.
"""

from __future__ import annotations

import logging
import os
import re
import ssl
import zoneinfo
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from papaia_kit.catalog import CatalogError, parse_services

log = logging.getLogger(__name__)
PROFILES = ("standard", "kritis")
AUDIT_CLIENT = "papaia-me"
MIN_SESSION_SECRET = 32
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
MAX_CATALOG_BYTES = 4 * 1024 * 1024
OWN_SURFACE = "me"
# A lower-case host name, as the manager's PREFS_COOKIE_DOMAIN and the kit's pk_ui take it.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*")


@dataclass(frozen=True)
class Settings:
    # Issuer as it appears in tokens (the realm's public URL).
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    # Key of the session cookie's signature (MF-42, ISB-B20); at least 32 bytes.
    session_secret: str = field(repr=False)
    # Where the browser reaches the area; the callback is `<public_url>/auth/callback`.
    public_url: str
    config_dir: Path
    # Base for back-channel calls when the provider is reached under another
    # name inside the platform network (for example `http://keycloak:8080/realms/papaia`).
    internal_issuer: str | None = None
    # Explicit endpoints as the core profile `me` passes them (browser-side
    # authorisation URL; token and keys on the internal name). Each one left
    # out is derived from the issuer with Keycloak's paths.
    auth_url: str | None = None
    token_url: str | None = None
    jwks_url: str | None = None
    logout_url: str | None = None
    # The rendered registry; the profile mounts it at /registry/registry.yaml.
    registry_file: Path | None = None
    # The platform catalog (`platform/services.json`), mounted read-only; which
    # modules of contract version 2 exist and where their interface is (MF-41).
    catalog_file: Path | None = None
    # Keycloak's account console; identity data stays there (concept 3.4).
    account_url: str | None = None
    scope: str = "openid profile"
    # Partial operation: a module that does not answer within this time is shown as
    # unreachable (concept 3.7: 2 s).
    module_timeout: float = 2.0
    export_timeout: float = 10.0
    idp_timeout: float = 5.0
    # Hardening (concept 3.6): bounded answers of modules, bounded export per module.
    max_response_bytes: int = 256 * 1024
    max_export_bytes: int = 16 * 1024 * 1024
    module_port: int = 8080
    session_idle_seconds: int = 8 * 3600
    session_max_seconds: int = 12 * 3600
    default_lang: str = "de"
    # Platform security profile (standard | kritis); under kritis no module is
    # called over plain http, whatever its declaration says.
    security_profile: str = "standard"
    # Trust for module calls (contract "Transport"): the platform CA file and the
    # folder in which modules place the public CA of their endpoint.
    module_ca_file: Path | None = None
    module_ca_dir: Path | None = None
    # Name of the installation in the frame when the catalog carries no branding.
    installation_name: str = "Fidonis AI Plattform"
    # `papaia-audit` for the page "Aktivität" (GV-31, W-28): only `GET /v1/me/reads`,
    # with the area's client certificate and a token for the audience `papaia-audit`.
    # Without an address the page says that audit reads cannot be shown here.
    audit_url: str | None = None
    # client.crt, client.key and ca.crt as `papaia-ctl audit cert papaia-me` writes them.
    # When set, its key also signs the area's audit rows, which prefs queues in the one
    # outbox of the source `papaia-me` (prefs.relay); unset, rows go to the log only.
    audit_client_dir: Path | None = None
    # The core preference store `prefs` (D-02) inside the platform network:
    # language, appearance, time zone and notifications of the person, read and
    # written with the person's token; under kritis only an https address is called.
    prefs_url: str = "http://prefs:8080"
    # The installation's time zone, the default `prefs` gives a person (MF-12);
    # "Auf Standard zurücksetzen" on the page "Sprache und Erscheinungsbild" writes it.
    default_time_zone: str = "Europe/Berlin"
    # LOG_LEVEL of the core profile (MF-50 No. 4).
    log_level: str = "INFO"
    # The connection registry (MF-16, ME-13): the platform CA and the area's client
    # certificate and key, mounted read-only by the core while the profiles `me`
    # and `connect` are both on. The address comes from the catalog entry
    # `connect` only; without these files the registry is never called.
    connect_ca_file: Path | None = None
    connect_cert_file: Path | None = None
    connect_key_file: Path | None = field(default=None, repr=False)
    # The platform domain the frame cookies `pk_ui` and `pk_sidebar` are set for
    # (for example `papaia.example.org`), so every module below it sees a change on
    # its next page; None: cookies for the area's own host only.
    cookie_domain: str | None = None

    def __post_init__(self) -> None:
        if self.cookie_domain is not None and not self.cookie_domain.strip():
            # Empty, as the core passes an unset platform domain: host-only cookies.
            object.__setattr__(self, "cookie_domain", None)
        if self.cookie_domain is not None and not _DOMAIN.fullmatch(self.cookie_domain):
            raise ValueError("setting ME_COOKIE_DOMAIN must be a lower-case host name")
        parts = urlsplit(self.prefs_url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.path not in ("", "/")
        ):
            raise ValueError("setting ME_PREFS_URL must be an http(s) address without a path")

    @property
    def registry_path(self) -> Path:
        return self.registry_file or self.config_dir / "personal-settings" / "registry.yaml"

    @property
    def catalog_path(self) -> Path:
        return self.catalog_file or self.config_dir / "platform" / "services.json"

    @property
    def module_ca_folder(self) -> Path:
        return self.module_ca_dir or self.registry_path.parent / "module-ca"

    @property
    def audit_client_folder(self) -> Path:
        default = self.config_dir / "infra" / "audit" / "clients" / AUDIT_CLIENT
        return self.audit_client_dir or default

    @property
    def redirect_uri(self) -> str:
        return self.public_url.rstrip("/") + "/auth/callback"

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def backchannel(self) -> str:
        return (self.internal_issuer or self.issuer).rstrip("/")

    @property
    def issuer_origin(self) -> str:
        """Origin of the sign-in page the browser is sent to (CSP form-action)."""
        parts = urlsplit(self.auth_url or self.issuer)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def account_console(self) -> str:
        return self.account_url or self.issuer.rstrip("/") + "/account"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        # Looked up name by name, never listed: the names read are exactly those of
        # env-contract.json (tests/test_wiring.py).
        e: Mapping[str, str] = os.environ if env is None else env

        def req(name: str) -> str:
            value = e.get(name, "").strip()
            if not value:
                raise SystemExit(f"setting {name} is required")
            return value

        def opt(*names: str) -> str | None:
            for name in names:
                value = e.get(name, "").strip()
                if value:
                    return value
            return None

        issuer = opt("ME_OIDC_ISSUER", "OIDC_ISSUER")
        if issuer is None:
            raise SystemExit("setting ME_OIDC_ISSUER or OIDC_ISSUER is required")
        registry_file = opt("ME_REGISTRY_FILE")
        catalog_file = opt("ME_CATALOG_FILE")
        profiles = [opt("PAPAIA_SECURITY_PROFILE") or "standard", opt("ME_SECURITY_PROFILE")]
        for value in profiles:
            if value not in (None, *PROFILES):
                raise SystemExit(f"security profile {value!r} is not one of {', '.join(PROFILES)}")
        # The area may only be stricter than the platform.
        profile = "kritis" if "kritis" in profiles else "standard"
        ca_file = opt("ME_MODULE_CA_FILE", "SSL_CERT_FILE")
        ca_dir = opt("ME_MODULE_CA_DIR")
        audit_url = opt("ME_AUDIT_URL")
        if audit_url is not None:
            parts = urlsplit(audit_url)
            if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
                raise SystemExit("setting ME_AUDIT_URL must be an https address")
            audit_url = audit_url.rstrip("/")
        audit_dir = opt("ME_AUDIT_CLIENT_DIR")
        if audit_url is not None and audit_dir is None:
            # The folder of the source certificate is named, never guessed: it also
            # signs the area's audit rows for prefs (prefs.relay).
            raise SystemExit("setting ME_AUDIT_CLIENT_DIR is required with ME_AUDIT_URL")
        conn_ca = opt("ME_CONNECT_CA_FILE")
        conn_cert = opt("ME_CONNECT_CERT_FILE")
        conn_key = opt("ME_CONNECT_KEY_FILE")
        prefs_url = (opt("ME_PREFS_URL") or "http://prefs:8080").rstrip("/")
        prefs = urlsplit(prefs_url)
        if prefs.scheme not in ("http", "https") or not prefs.hostname or prefs.path:
            raise SystemExit("setting ME_PREFS_URL must be http(s)://<host>[:<port>]")
        time_zone = opt("ME_DEFAULT_TIME_ZONE", "PREFS_DEFAULT_TIME_ZONE") or "Europe/Berlin"
        if time_zone not in zoneinfo.available_timezones():
            raise SystemExit("setting ME_DEFAULT_TIME_ZONE is not an IANA time zone")
        session_secret = req("ME_SESSION_SECRET")
        if len(session_secret.encode()) < MIN_SESSION_SECRET:
            # The line names the setting, never its value (ME-26-A2).
            raise SystemExit(f"setting ME_SESSION_SECRET needs at least {MIN_SESSION_SECRET} bytes")
        log_level = (opt("LOG_LEVEL") or "INFO").upper()
        if log_level not in LOG_LEVELS:
            raise SystemExit(f"setting LOG_LEVEL must be one of {', '.join(LOG_LEVELS)}")
        config_dir = Path(e.get("PAPAIA_CONFIG_DIR", "/config"))
        catalog_path = (
            Path(catalog_file) if catalog_file else config_dir / "platform" / "services.json"
        )
        public_url = _own_address(opt("ME_PUBLIC_URL"), catalog_path)
        return cls(
            issuer=issuer,
            auth_url=opt("ME_OIDC_AUTH_URL", "OIDC_AUTH_URL"),
            token_url=opt("ME_OIDC_TOKEN_URL", "OIDC_TOKEN_URL"),
            jwks_url=opt("ME_OIDC_JWKS_URL", "OIDC_JWKS_URL"),
            logout_url=opt("ME_OIDC_LOGOUT_URL", "OIDC_LOGOUT_URL"),
            registry_file=Path(registry_file) if registry_file else None,
            catalog_file=Path(catalog_file) if catalog_file else None,
            client_id=e.get("ME_OIDC_CLIENT_ID", "papaia-me"),
            client_secret=req("ME_OIDC_CLIENT_SECRET"),
            session_secret=session_secret,
            public_url=public_url,
            config_dir=config_dir,
            internal_issuer=e.get("ME_OIDC_INTERNAL_ISSUER") or None,
            account_url=e.get("ME_ACCOUNT_URL") or None,
            scope=e.get("ME_OIDC_SCOPE", "openid profile"),
            module_timeout=float(e.get("ME_MODULE_TIMEOUT", "2")),
            export_timeout=float(e.get("ME_EXPORT_TIMEOUT", "10")),
            max_export_bytes=int(e.get("ME_EXPORT_MAX_BYTES", str(16 * 1024 * 1024))),
            module_port=int(e.get("ME_MODULE_PORT", "8080")),
            default_lang=e.get("ME_DEFAULT_LANG", "de"),
            security_profile=profile,
            module_ca_file=Path(ca_file) if ca_file else None,
            module_ca_dir=Path(ca_dir) if ca_dir else None,
            installation_name=(e.get("ME_INSTALLATION_NAME") or "Fidonis AI Plattform")[:60],
            audit_url=audit_url,
            audit_client_dir=Path(audit_dir) if audit_dir else None,
            prefs_url=prefs_url,
            default_time_zone=time_zone,
            log_level=log_level,
            connect_ca_file=Path(conn_ca) if conn_ca else None,
            connect_cert_file=Path(conn_cert) if conn_cert else None,
            connect_key_file=Path(conn_key) if conn_key else None,
            cookie_domain=_cookie_domain(opt("ME_COOKIE_DOMAIN"), public_url),
        )


def _cookie_domain(value: str | None, public_url: str) -> str | None:
    """The domain of the frame cookies: a host name that covers the area's own host.

    A browser drops a cookie whose Domain does not cover the host that sets it: `pk_ui`
    and `pk_sidebar` would never be stored, and nothing would say why."""
    if value is None:
        return None
    if not _DOMAIN.fullmatch(value):
        raise SystemExit("setting ME_COOKIE_DOMAIN must be a lower-case host name")
    host = (urlsplit(public_url).hostname or "").lower()
    if host != value and not host.endswith(f".{value}"):
        raise SystemExit(
            "setting ME_COOKIE_DOMAIN must be the host of ME_PUBLIC_URL or a domain above it"
        )
    return value


def catalog_address(path: Path) -> str | None:
    """`public_url` of the catalog entry `me`, or None without a readable catalog naming it."""
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_CATALOG_BYTES + 1)
        if len(data) > MAX_CATALOG_BYTES:
            return None
        own = parse_services(data).surface(OWN_SURFACE)
    except (OSError, CatalogError, ValueError):
        return None
    return own.public_url.rstrip("/") if own is not None else None


def _own_address(configured: str | None, catalog_path: Path) -> str:
    """The area's address: one source, the catalog entry `me` (MF-50 No. 5, ME-28-A3).

    `ME_PUBLIC_URL` is for operation without a catalog. Given both and different,
    the configured one is kept (it is the address the client is registered with)
    and the log names the drift once.
    """
    from_catalog = catalog_address(catalog_path)
    if configured is None:
        if from_catalog is None:
            raise SystemExit(
                "setting ME_PUBLIC_URL is required while the catalog names no module me"
            )
        return from_catalog
    if from_catalog is not None and from_catalog != configured.rstrip("/"):
        log.warning("setting ME_PUBLIC_URL differs from the catalog entry me")
    return configured


def module_tls(settings: Settings, module: str) -> ssl.SSLContext:
    """TLS for the calls to one module: certificate and host name are always checked.

    Trusted are the platform CA file and `<module>.pem` in the module CA folder, the
    CA that module placed for its own endpoint (a public certificate only; a file
    with a key is skipped). The CA of another module is never trusted here: it
    vouches for that module alone. With neither file, the system's store applies.
    """
    files = []
    if settings.module_ca_file is not None and settings.module_ca_file.is_file():
        files.append(settings.module_ca_file)
    own = settings.module_ca_folder / f"{module}.pem"
    # The module name follows the registry's name rule, so it is a plain file name.
    if "/" not in module and not module.startswith(".") and own.is_file():
        files.append(own)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    loaded = 0
    for path in files:
        try:
            text = path.read_text(encoding="ascii")
            if "PRIVATE KEY" in text:
                log.warning("module CA %s holds a key; skipped", path)
                continue
            context.load_verify_locations(cadata=text)
            loaded += 1
        except (OSError, UnicodeDecodeError, ssl.SSLError, ValueError) as exc:
            log.warning("module CA %s not loaded: %s", path, exc)
    if not loaded:
        context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context


def audit_tls(settings: Settings) -> ssl.SSLContext | None:
    """TLS for the calls to `papaia-audit`: its CA only, and the area's client certificate.

    `papaia-audit` answers only clients it knows by their certificate. When a file
    is missing or unreadable the page shows no audit reads; it never falls back to
    the system's store or to a call without the certificate.
    """
    folder = settings.audit_client_folder
    ca, cert, key = folder / "ca.crt", folder / "client.crt", folder / "client.key"
    try:
        ca_text = ca.read_text(encoding="ascii")
        if "PRIVATE KEY" in ca_text:
            log.warning("audit CA %s holds a key; audit reads are off", ca)
            return None
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=ca_text)
        context.load_cert_chain(cert, key)
    except (OSError, UnicodeDecodeError, ssl.SSLError, ValueError) as exc:
        # Names the folder and the kind of failure, never a file's content.
        log.warning(
            "audit client files in %s not loaded (%s); audit reads are off",
            folder,
            exc.__class__.__name__,
        )
        return None
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context


def connect_tls(settings: Settings) -> ssl.SSLContext | None:
    """TLS for the calls to the connection registry: the platform CA only, and the
    area's client certificate (the registry answers only callers that show one).

    With a file missing or unreadable there is no context and the registry is not
    called; there is never a fallback to the system's store or to a call without
    the certificate. The log line names the setting and the kind of failure,
    never a file's content.
    """
    ca, cert, key = (
        settings.connect_ca_file,
        settings.connect_cert_file,
        settings.connect_key_file,
    )
    if ca is None or cert is None or key is None:
        log.warning("connection registry client files not set; the registry is not called")
        return None
    try:
        ca_text = ca.read_text(encoding="ascii")
        if "PRIVATE KEY" in ca_text:
            log.warning("setting ME_CONNECT_CA_FILE holds a key; the registry is not called")
            return None
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=ca_text)
        context.load_cert_chain(cert, key)
    except (OSError, UnicodeDecodeError, ssl.SSLError, ValueError) as exc:
        log.warning(
            "connection registry client files not loaded (%s); the registry is not called",
            exc.__class__.__name__,
        )
        return None
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.check_hostname = True
    return context
