"""Settings of `prefs` from the environment: fail at start instead of at the first request."""

from __future__ import annotations

from pathlib import Path

import pytest

from prefs.config import PrefsSettings

BASE = {"OIDC_ISSUER": "https://idp.test/realms/papaia"}


def test_defaults_name_the_core_profile() -> None:
    settings = PrefsSettings.from_env(BASE)
    assert settings.database.dialect == "postgres"
    assert settings.database.host == "prefs-db"
    assert settings.database.password_file is None
    assert settings.allowlist_file == Path("/run/papaia/security/azp-allowlist.json")
    assert settings.jwks == "https://idp.test/realms/papaia/protocol/openid-connect/certs"
    assert settings.audit is not None
    assert settings.audit.url.startswith("https://")


def test_the_password_is_read_from_its_file(tmp_path: Path) -> None:
    secret = tmp_path / "pw"
    secret.write_text("placeholder-value\n", encoding="utf-8")
    settings = PrefsSettings.from_env(BASE | {"PREFS_DB_PASSWORD_FILE": str(secret)})
    assert settings.database.password() == "placeholder-value"


@pytest.mark.parametrize(
    "env",
    [
        {"OIDC_ISSUER": "http://idp.test/realms/papaia"},
        {"OIDC_ISSUER": ""},
        BASE | {"PREFS_DB_DIALECT": "mysql"},
        BASE | {"PREFS_DB_DIALECT": "sqlite"},
        BASE | {"PREFS_DEFAULT_TIME_ZONE": "Mars/Olympus"},
        BASE | {"PREFS_DEFAULT_CHANNEL": "sms"},
        BASE | {"PREFS_LANG": "fr"},
        BASE | {"PREFS_DB_PORT": "0"},
    ],
)
def test_invalid_settings_stop_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r"."):
        PrefsSettings.from_env(env)
