"""OIDC client of the area: code flow with PKCE (S256) and nonce, refresh,
token exchange per module, and the end of the provider's session when a person
signs out here.

The area does not receive the provider's back-channel logout: a session ended
elsewhere ends here when its refresh is refused, at the latest after the access
token's lifetime (concept 3.3, ADR 0004).

The area is the confidential client `papaia-me` and works as backend for the
page (concept 3.3), following the manager's pattern (`app/auth/oidc.py`,
`app/auth/user_token.py` there). Endpoints follow the Keycloak realm layout,
like the manager does, so no discovery request is needed.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from app.config import Settings

log = logging.getLogger(__name__)

EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS = "urn:ietf:params:oauth:token-type:access_token"
# Only asymmetric algorithms; HS* and `none` are never accepted.
ALLOWED_ALGS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"})
MODULE_TOKEN_MAX_LIFETIME = 300
LEEWAY = 30
JWKS_TTL = 300


class OIDCError(Exception):
    """A step of the sign-in or of a token request failed; the text carries no token."""


class ModuleTokenError(OIDCError):
    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TokenSet:
    claims: dict[str, Any]
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_expires_at: float


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _audiences(aud: object) -> list[str]:
    if isinstance(aud, str):
        return [aud]
    if isinstance(aud, list) and all(isinstance(a, str) for a in aud):
        return list(aud)
    return []


def check_module_token(
    claims: Mapping[str, Any],
    *,
    issuer: str,
    audience: str,
    client_id: str,
    sub: str,
    now: float,
) -> None:
    """The check of every exchanged token before use (concept 3.3, risk table 10).

    Keycloak issues a token with several audiences when asked for several, so
    the area asks for exactly one and refuses anything else.
    """
    if claims.get("iss") != issuer:
        raise ModuleTokenError("unexpected issuer", "token_issuer")
    if _audiences(claims.get("aud")) != [audience]:
        raise ModuleTokenError("token must carry exactly the module's audience", "token_audience")
    if claims.get("azp") != client_id:
        raise ModuleTokenError("token was not issued to the area", "token_party")
    if claims.get("sub") != sub:
        raise ModuleTokenError("token is not for the signed-in person", "token_subject")
    exp, iat = claims.get("exp"), claims.get("iat")
    if not isinstance(exp, int | float) or not isinstance(iat, int | float):
        raise ModuleTokenError("token lacks iat or exp", "token_lifetime")
    if exp <= now:
        raise ModuleTokenError("token expired", "token_expired")
    if exp - iat > MODULE_TOKEN_MAX_LIFETIME or exp - now > MODULE_TOKEN_MAX_LIFETIME + LEEWAY:
        raise ModuleTokenError("token lives longer than 300 s", "token_lifetime")


class OIDCClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self.s = settings
        self.http = http
        base = settings.backchannel + "/protocol/openid-connect"
        self.token_endpoint = settings.token_url or base + "/token"
        self.jwks_endpoint = settings.jwks_url or base + "/certs"
        self.logout_endpoint = settings.logout_url or base + "/logout"
        self.auth_endpoint = (
            settings.auth_url or settings.issuer.rstrip("/") + "/protocol/openid-connect/auth"
        )
        self._jwks: dict[str, Any] | None = None
        self._jwks_at = 0.0
        self._lock = asyncio.Lock()

    # -- browser redirect -----------------------------------------------------------
    def authorize_url(self, state: str, challenge: str, nonce: str, *, step_up: bool) -> str:
        params = {
            "response_type": "code",
            "client_id": self.s.client_id,
            "redirect_uri": self.s.redirect_uri,
            "scope": self.s.scope,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if step_up:
            # A real sign-in even while the provider's session is open (concept 3.6).
            params["prompt"] = "login"
            params["max_age"] = "0"
        return f"{self.auth_endpoint}?{urlencode(params)}"

    # -- token endpoint ------------------------------------------------------------------
    async def _token(self, data: dict[str, str]) -> dict[str, Any]:
        data = {**data, "client_id": self.s.client_id, "client_secret": self.s.client_secret}
        try:
            r = await self.http.post(self.token_endpoint, data=data, timeout=self.s.idp_timeout)
        except httpx.HTTPError as exc:
            raise OIDCError(f"token request failed: {exc.__class__.__name__}") from exc
        if r.status_code != httpx.codes.OK:
            raise OIDCError(f"token request refused with HTTP {r.status_code}")
        try:
            body = r.json()
        except json.JSONDecodeError as exc:
            raise OIDCError("token response is not JSON") from exc
        if not isinstance(body, dict):
            raise OIDCError("token response is not an object")
        return body

    async def _token_set(self, body: dict[str, Any], *, nonce: str | None) -> TokenSet:
        id_token, access, refresh = (
            body.get("id_token"),
            body.get("access_token"),
            body.get("refresh_token"),
        )
        if not (
            isinstance(id_token, str)
            and isinstance(access, str)
            and isinstance(refresh, str)
            and id_token
            and access
            and refresh
        ):
            raise OIDCError("token response lacks a token")
        claims = await self.verify(id_token, audience=self.s.client_id)
        if claims.get("azp", self.s.client_id) != self.s.client_id:
            raise OIDCError("id_token was issued to another client")
        if nonce is not None and not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OIDCError("id_token nonce does not match")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise OIDCError("id_token lacks sub")
        expires_in = body.get("expires_in")
        lifetime = float(expires_in) if isinstance(expires_in, int | float) else 60.0
        return TokenSet(claims, access, refresh, time.time() + lifetime)

    async def exchange_code(self, code: str, verifier: str, nonce: str) -> TokenSet:
        body = await self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "code_verifier": verifier,
                "redirect_uri": self.s.redirect_uri,
            }
        )
        return await self._token_set(body, nonce=nonce)

    async def refresh(self, refresh_token: str) -> TokenSet:
        body = await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token})
        body.setdefault("refresh_token", refresh_token)
        return await self._token_set(body, nonce=None)

    async def exchange(self, subject_token: str, audience: str, sub: str) -> tuple[str, float]:
        """A checked token for exactly one module; (raw token, expiry)."""
        body = await self._token(
            {
                "grant_type": EXCHANGE,
                "subject_token": subject_token,
                "subject_token_type": ACCESS,
                "requested_token_type": ACCESS,
                # Both are needed (contract 2): the optional scope makes the audience
                # available, the parameter keeps the realm's default audiences out.
                "audience": audience,
                "scope": f"aud-{audience}",
            }
        )
        raw = body.get("access_token")
        if not isinstance(raw, str) or not raw:
            raise ModuleTokenError("exchange answered without a token", "token_missing")
        try:
            claims = await self.verify(raw, audience=audience)
        except OIDCError as exc:
            raise ModuleTokenError(str(exc), "token_invalid") from exc
        check_module_token(
            claims,
            issuer=self.s.issuer,
            audience=audience,
            client_id=self.s.client_id,
            sub=sub,
            now=time.time(),
        )
        return raw, float(claims["exp"])

    async def end_session(self, refresh_token: str) -> None:
        data = {
            "client_id": self.s.client_id,
            "client_secret": self.s.client_secret,
            "refresh_token": refresh_token,
        }
        try:
            r = await self.http.post(self.logout_endpoint, data=data, timeout=self.s.idp_timeout)
        except httpx.HTTPError as exc:
            raise OIDCError(f"logout failed: {exc.__class__.__name__}") from exc
        if r.status_code not in (200, 204, 400):
            raise OIDCError(f"logout refused with HTTP {r.status_code}")

    # -- signatures ------------------------------------------------------------------------
    async def _keys(self, *, force: bool = False) -> dict[str, Any]:
        async with self._lock:
            if force or self._jwks is None or time.monotonic() - self._jwks_at > JWKS_TTL:
                try:
                    r = await self.http.get(self.jwks_endpoint, timeout=self.s.idp_timeout)
                    r.raise_for_status()
                    self._jwks = r.json()
                    self._jwks_at = time.monotonic()
                except (httpx.HTTPError, json.JSONDecodeError) as exc:
                    raise OIDCError(f"signing keys unavailable: {exc.__class__.__name__}") from exc
            if self._jwks is None:
                raise OIDCError("signing keys unavailable")
            return self._jwks

    async def _key_for(self, kid: str) -> jwt.PyJWK:
        for force in (False, True):
            for raw in (await self._keys(force=force)).get("keys", []):
                if raw.get("kid") == kid and raw.get("use") in (None, "sig"):
                    key = jwt.PyJWK(raw)
                    if key.algorithm_name not in ALLOWED_ALGS:
                        raise OIDCError("signing algorithm not allowed")
                    return key
        raise OIDCError("signing key not found")

    async def verify(self, token: str, *, audience: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise OIDCError("malformed token") from exc
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise OIDCError("token without kid")
        key = await self._key_for(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                # The algorithm comes from the key, never from the token header.
                algorithms=[key.algorithm_name],
                audience=audience,
                issuer=self.s.issuer,
                leeway=LEEWAY,
                options={"require": ["exp", "iat", "iss", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise OIDCError(f"token rejected: {exc.__class__.__name__}") from exc
        return claims

    async def ready(self) -> bool:
        try:
            await self._keys(force=True)
        except OIDCError:
            return False
        return True
