"""Settings as the core profile `me` passes them (src/infra/me/docker-compose.yml)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings

CORE_ENV = {
    "OIDC_ISSUER": "https://auth.example.test/realms/papaia",
    "OIDC_AUTH_URL": "https://auth.example.test/realms/papaia/protocol/openid-connect/auth",
    "OIDC_TOKEN_URL": "http://keycloak:8080/realms/papaia/protocol/openid-connect/token",
    "OIDC_JWKS_URL": "http://keycloak:8080/realms/papaia/protocol/openid-connect/certs",
    "ME_OIDC_CLIENT_ID": "papaia-me",
    "ME_OIDC_CLIENT_SECRET": "x",
    "ME_SESSION_SECRET": "s" * 32,
    "ME_PUBLIC_URL": "https://papaia.example.test:8130",
    "ME_REGISTRY_FILE": "/registry/registry.yaml",
}


def test_the_core_profile_settings_are_understood() -> None:
    s = Settings.from_env(CORE_ENV)
    assert s.issuer == CORE_ENV["OIDC_ISSUER"]
    assert s.token_url == CORE_ENV["OIDC_TOKEN_URL"]
    assert s.jwks_url == CORE_ENV["OIDC_JWKS_URL"]
    assert s.registry_path == Path("/registry/registry.yaml")
    assert s.issuer_origin == "https://auth.example.test"
    assert s.redirect_uri == "https://papaia.example.test:8130/auth/callback"


def test_an_issuer_is_required() -> None:
    env = {k: v for k, v in CORE_ENV.items() if k != "OIDC_ISSUER"}
    with pytest.raises(SystemExit):
        Settings.from_env(env)


def test_prefs_address_and_default_time_zone() -> None:
    s = Settings.from_env(CORE_ENV)
    assert (s.prefs_url, s.default_time_zone) == ("http://prefs:8080", "Europe/Berlin")
    env = {
        **CORE_ENV,
        "ME_PREFS_URL": "https://prefs:8443/",
        "PREFS_DEFAULT_TIME_ZONE": "Asia/Tokyo",
    }
    s = Settings.from_env(env)
    assert (s.prefs_url, s.default_time_zone) == ("https://prefs:8443", "Asia/Tokyo")


@pytest.mark.parametrize(
    "change",
    [
        {"ME_PREFS_URL": "ftp://prefs"},
        {"ME_PREFS_URL": "http://prefs:8080/api"},
        {"ME_PREFS_URL": "http://"},
        {"ME_DEFAULT_TIME_ZONE": "Mars/Olympus_Mons"},
    ],
)
def test_a_wrong_prefs_setting_stops_the_start(change: dict[str, str]) -> None:
    with pytest.raises(SystemExit):
        Settings.from_env({**CORE_ENV, **change})
