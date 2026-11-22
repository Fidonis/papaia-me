"""Settings of `me-web`, read from the environment once at start.

The area holds no secrets of its own beyond its client secret; everything it
shows comes from the modules at the moment a person asks.
"""

from __future__ import annotations

import logging
import os
import ssl
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)
PROFILES = ("standard", "kritis")
AUDIT_CLIENT = "papaia-me"
MIN_SESSION_SECRET = 32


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
    audit_client_dir: Path | None = None
    # The core preference store `prefs` (D-02) inside the platform network:
    # language, appearance, time zone and notifications of the person, read and
    # written with the person's token; under kritis only an https address is called.
    prefs_url: str = "http://prefs:8080"
    # The installation's time zone, the default `prefs` gives a person (MF-12);
    # "Auf Standard zurücksetzen" on the page "Sprache und Erscheinungsbild" writes it.
    default_time_zone: str = "Europe/Berlin"

    def __post_init__(self) -> None:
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
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ if env is None else env)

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
            public_url=req("ME_PUBLIC_URL"),
            config_dir=Path(e.get("PAPAIA_CONFIG_DIR", "/config")),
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
        )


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
