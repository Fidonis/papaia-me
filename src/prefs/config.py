"""Settings of `prefs`, read from the environment (names in `.env.example`)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from prefs.model import DEFAULT_CHANNELS, parse_disabled_channels, valid_time_zone

Dialect = Literal["sqlite", "postgres"]

# The audience of the tokens prefs accepts.
AUDIENCE = "papaia-prefs"
# The writer of prefs' audit rows. papaia-audit binds a row's writer to the source of
# the client certificate it arrives with; prefs delivers with the source certificate
# `papaia-me`, so its rows are written in that module's namespace.
WRITER = "papaia-me/prefs"
ALLOWLIST_FILE = Path("/run/papaia/security/azp-allowlist.json")
AUDIT_URL = "https://papaia-audit:8443/v1/ingest"


@dataclass(frozen=True)
class DatabaseSettings:
    """`prefs-db`: PostgreSQL in the core profile; SQLite for a single file store."""

    dialect: Dialect = "postgres"
    host: str = "prefs-db"
    port: int = 5432
    name: str = "prefs"
    user: str = "prefs"
    password_file: Path | None = None
    sqlite_file: Path | None = None

    def __post_init__(self) -> None:
        if self.dialect not in ("sqlite", "postgres"):
            raise ValueError("database dialect must be 'postgres' or 'sqlite'")
        if self.dialect == "sqlite" and self.sqlite_file is None:
            raise ValueError("the sqlite dialect needs PREFS_SQLITE_FILE")
        if not 0 < self.port < 65536:  # noqa: PLR2004
            raise ValueError("database port out of range")

    def password(self) -> str | None:
        """The password, read from its file at connect time; never kept in the environment."""
        if self.password_file is None:
            return None
        return self.password_file.read_text(encoding="utf-8").strip()


@dataclass(frozen=True)
class AuditSettings:
    """Mutual TLS to `papaia-audit` with a client certificate of the platform PKI."""

    cert_file: Path
    key_file: Path
    ca_file: Path
    url: str = AUDIT_URL


@dataclass(frozen=True)
class PrefsSettings:
    issuer: str
    database: DatabaseSettings
    jwks_url: str | None = None
    allowlist_file: Path = ALLOWLIST_FILE
    audit: AuditSettings | None = None
    default_time_zone: str = "Europe/Berlin"
    default_channel: str = "mail"
    lang: str = "de"
    # Channels the operator switched off for the installation (ME-07-A7).
    disabled_channels: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not self.issuer.startswith("https://"):
            raise ValueError("OIDC_ISSUER must be an https URL")
        if not valid_time_zone(self.default_time_zone):
            raise ValueError("PREFS_DEFAULT_TIME_ZONE must be an IANA time zone name")
        if self.default_channel not in DEFAULT_CHANNELS:
            raise ValueError("PREFS_DEFAULT_CHANNEL must be 'mail' or 'chat_window'")
        if self.lang not in ("de", "en"):
            raise ValueError("PREFS_LANG must be 'de' or 'en'")
        if not self.disabled_channels <= set(DEFAULT_CHANNELS):
            raise ValueError("PREFS_DISABLED_CHANNELS names an unknown channel")

    @property
    def jwks(self) -> str:
        return self.jwks_url or self.issuer.rstrip("/") + "/protocol/openid-connect/certs"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PrefsSettings:
        env = os.environ if env is None else env

        def get(name: str, default: str = "") -> str:
            return env.get(name, "").strip() or default

        def path(name: str) -> Path | None:
            value = get(name)
            return Path(value) if value else None

        dialect = get("PREFS_DB_DIALECT", "postgres")
        if dialect not in ("sqlite", "postgres"):
            raise ValueError("PREFS_DB_DIALECT must be 'postgres' or 'sqlite'")
        database = DatabaseSettings(
            dialect="sqlite" if dialect == "sqlite" else "postgres",
            host=get("PREFS_DB_HOST", "prefs-db"),
            port=int(get("PREFS_DB_PORT", "5432")),
            name=get("PREFS_DB_NAME", "prefs"),
            user=get("PREFS_DB_USER", "prefs"),
            password_file=path("PREFS_DB_PASSWORD_FILE"),
            sqlite_file=path("PREFS_SQLITE_FILE"),
        )
        audit = AuditSettings(
            cert_file=Path(get("PREFS_AUDIT_CERT_FILE", "/run/secrets/audit-client.crt")),
            key_file=Path(get("PREFS_AUDIT_KEY_FILE", "/run/secrets/audit-client.key")),
            ca_file=Path(get("PREFS_AUDIT_CA_FILE", "/run/secrets/platform-ca.crt")),
            url=get("PREFS_AUDIT_URL", AUDIT_URL),
        )
        return cls(
            issuer=get("OIDC_ISSUER"),
            database=database,
            jwks_url=get("OIDC_JWKS_URL") or None,
            allowlist_file=Path(get("PREFS_AZP_ALLOWLIST_FILE", str(ALLOWLIST_FILE))),
            audit=audit,
            default_time_zone=get("PREFS_DEFAULT_TIME_ZONE", "Europe/Berlin"),
            default_channel=get("PREFS_DEFAULT_CHANNEL", "mail"),
            lang=get("PREFS_LANG", "de"),
            disabled_channels=parse_disabled_channels(get("PREFS_DISABLED_CHANNELS")),
        )
