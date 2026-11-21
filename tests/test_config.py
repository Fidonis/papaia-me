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
