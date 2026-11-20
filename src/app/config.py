"""Settings of `me-web`, read from the environment once at start.

The area holds no secrets of its own beyond its client secret; everything it
shows comes from the modules at the moment a person asks.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    # Issuer as it appears in tokens (the realm's public URL).
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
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

    @property
    def registry_path(self) -> Path:
        return self.registry_file or self.config_dir / "personal-settings" / "registry.yaml"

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
        return cls(
            issuer=issuer,
            auth_url=opt("ME_OIDC_AUTH_URL", "OIDC_AUTH_URL"),
            token_url=opt("ME_OIDC_TOKEN_URL", "OIDC_TOKEN_URL"),
            jwks_url=opt("ME_OIDC_JWKS_URL", "OIDC_JWKS_URL"),
            logout_url=opt("ME_OIDC_LOGOUT_URL", "OIDC_LOGOUT_URL"),
            registry_file=Path(registry_file) if registry_file else None,
            client_id=e.get("ME_OIDC_CLIENT_ID", "papaia-me"),
            client_secret=req("ME_OIDC_CLIENT_SECRET"),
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
        )
