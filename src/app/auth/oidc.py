"""OIDC client of the area: code flow with PKCE (S256) and nonce, refresh, the
check of exchanged module tokens, the end of the provider's session when a
person signs out here, and the check of the provider's logout tokens.

The exchange request itself is built by the platform's exchange client
(`app.auth.tokens`). A session ended elsewhere ends here when the provider posts
its logout token to `/auth/backchannel-logout` (OpenID Connect Back-Channel
Logout 1.0, MF-42), and at the latest when its refresh is refused.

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
import re
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from app.auth.fresh import FRESH_SECONDS
from app.config import Settings

log = logging.getLogger(__name__)

# Only asymmetric algorithms; HS* and `none` are never accepted.
ALLOWED_ALGS = frozenset({"RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "PS256"})
MODULE_TOKEN_MAX_LIFETIME = 300
LEEWAY = 30
JWKS_TTL = 300
# Back-Channel Logout 1.0, section 2.4.
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
MAX_LOGOUT_TOKEN = 16 * 1024
# A logout token older than this is refused, whatever its `exp` says.
LOGOUT_TOKEN_MAX_AGE = 300
MAX_ID = 255
MAX_SEEN_JTI = 10_000


class OIDCError(Exception):
    """A step of the sign-in or of a token request failed; the text carries no token."""


class ProviderUnavailableError(OIDCError):
    """The provider could not be reached or had a fault of its own (5xx). It refused nothing."""


class LogoutTokenError(OIDCError):
    """A logout token that fails a check; `reason` is a fixed word, `sub` set once known."""

    def __init__(self, reason: str, sub: str | None = None) -> None:
        super().__init__(f"logout token refused: {reason}")
        self.reason = reason
        self.sub = sub


@dataclass(frozen=True)
class LogoutRequest:
    sub: str | None
    sid: str | None


class ModuleTokenError(OIDCError):
    def __init__(self, message: str, code: str, error_class: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        # The kit's error class of a refused exchange (`forbidden_or_not_found` when the
        # provider does not release the audience to the area); None for the area's checks.
        self.error_class = error_class


@dataclass(frozen=True)
class TokenSet:
    claims: dict[str, Any]
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    access_expires_at: float
    # Claims of the access token, checked like the ID token but for any audience; empty when
    # it cannot be checked. Keycloak's `roles` scope writes `realm_access` into the access
    # token alone, so the person's roles for display come from here as well.
    access_claims: dict[str, Any] = field(default_factory=dict, repr=False)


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


# Seconds between the checks of the sign-out address after the start, about four minutes in all.
CHECK_PAUSES = (2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0)
# The `state` with which the provider's sign-out page leads back to the callback.
SIGNED_OUT_STATE = "signed-out"
# The endpoints of a Keycloak realm. Those of another provider cannot be guessed from one another,
# and a guess would send the refresh token to the wrong place.
_REALM_ENDPOINT = re.compile(
    r"(?P<realm>https?://[^/?#]+(?:/[^?#]*)?/realms/[^/?#]+/protocol/openid-connect)/(?:token|auth)"
)


def _realm_logout(endpoint: str | None) -> str | None:
    """The sign-out address beside another endpoint of the same Keycloak realm, or None."""
    realm = _REALM_ENDPOINT.fullmatch(endpoint or "")
    return f"{realm['realm']}/logout" if realm else None


def _runs_out(body: Mapping[str, Any]) -> float:
    """When the access token of a token response runs out."""
    expires_in = body.get("expires_in")
    return time.time() + (float(expires_in) if isinstance(expires_in, int | float) else 60.0)


class OIDCClient:
    def __init__(self, settings: Settings, http: httpx.AsyncClient) -> None:
        self.s = settings
        self.http = http
        base = settings.backchannel + "/protocol/openid-connect"
        self.token_endpoint = settings.token_url or base + "/token"
        self.jwks_endpoint = settings.jwks_url or base + "/certs"
        # The area ends the session itself, so on an address of its own network where it knows one:
        # the public one of the issuer need not be reachable from here.
        beside_token = None if settings.internal_issuer else _realm_logout(settings.token_url)
        self.logout_endpoint = settings.logout_url or beside_token or base + "/logout"
        self.auth_endpoint = (
            settings.auth_url or settings.issuer.rstrip("/") + "/protocol/openid-connect/auth"
        )
        self._jwks: dict[str, Any] | None = None
        self._jwks_at = 0.0
        self._lock = asyncio.Lock()
        # jti of taken logout tokens until their expiry: each one counts once.
        self._seen_jti: dict[str, float] = {}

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
            # A real sign-in even while the provider's session is open (concept 3.6),
            # at most as old as a sensitive operation allows (ME-33, MF-20).
            params["prompt"] = "login"
            params["max_age"] = str(FRESH_SECONDS)
        return f"{self.auth_endpoint}?{urlencode(params)}"

    # -- token endpoint ------------------------------------------------------------------
    async def _token(self, data: dict[str, str]) -> dict[str, Any]:
        data = {**data, "client_id": self.s.client_id, "client_secret": self.s.client_secret}
        try:
            r = await self.http.post(self.token_endpoint, data=data, timeout=self.s.idp_timeout)
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                f"token request failed: {exc.__class__.__name__}"
            ) from exc
        if r.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise ProviderUnavailableError(f"token request failed with HTTP {r.status_code}")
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
        return TokenSet(
            claims,
            access,
            refresh,
            _runs_out(body),
            await self._access_claims(access, claims),
        )

    async def _access_claims(self, access: str, id_claims: Mapping[str, Any]) -> dict[str, Any]:
        """The access token's claims for display (roles), or empty: signed by the provider,
        issued to the area and for the person of the ID token. It grants nothing here."""
        try:
            claims = await self.verify(access, audience=None)
        except OIDCError as exc:
            log.info("access token not read for display: %s", exc)
            return {}
        if claims.get("azp") != self.s.client_id or claims.get("sub") != id_claims.get("sub"):
            log.info("access token not read for display: another client or person")
            return {}
        return claims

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
        if body.get("id_token") is None:
            return await self._renewed_without_id_token(body)
        return await self._token_set(body, nonce=None)

    async def _renewed_without_id_token(self, body: dict[str, Any]) -> TokenSet:
        """A renewal may come without an ID token (OpenID Connect Core 1.0, 12.2); Keycloak
        leaves it out once the area has exchanged a token for a module in this session. Who the
        session belongs to is then read from the access token, with the same checks."""
        access, refresh = body.get("access_token"), body.get("refresh_token")
        if not (isinstance(access, str) and isinstance(refresh, str) and access and refresh):
            raise OIDCError("token response lacks a token")
        claims = await self.verify(access, audience=None)
        if claims.get("azp") != self.s.client_id:
            raise OIDCError("access token was issued to another client")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise OIDCError("access token lacks sub")
        return TokenSet(claims, access, refresh, _runs_out(body), claims)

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
        # Keycloak answers 204 for a session that is over already, too. A 400 `invalid_grant` says
        # that the refresh token is of no use, and the session may go on: that is no sign-out.
        if r.status_code in (httpx.codes.OK, httpx.codes.NO_CONTENT):
            return
        raise OIDCError(f"logout refused with HTTP {r.status_code}")

    async def _logout_problem(self) -> str | None:
        """What is wrong with the address of the sign-out now, or None when it answers."""
        try:
            r = await self.http.get(self.logout_endpoint, timeout=self.s.idp_timeout)
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            return exc.__class__.__name__
        if r.status_code == httpx.codes.NOT_FOUND or r.is_server_error:
            return f"HTTP {r.status_code}"
        return None

    async def check_logout_endpoint(self) -> None:
        """After the start: a warning when the address of the sign-out never answers. The provider
        may start later than the area, so it is asked again for a few minutes first, without a
        word. The warning names the host only, never the whole address."""
        host = urlsplit(self.logout_endpoint).hostname
        problem = await self._logout_problem()
        for pause in CHECK_PAUSES:
            if problem is None:
                return
            await asyncio.sleep(pause)
            problem = await self._logout_problem()
        if problem is None:
            return
        log.warning(
            "the sign-out address of the provider does not answer (host %s: %s); signing out here "
            "then leaves the session there open (ME_OIDC_LOGOUT_URL)",
            host,
            problem,
        )

    def sign_out_page(self) -> str | None:
        """Where the person ends the provider's session in the browser; None when the address is
        not known. The provider asks her first, as the address carries no token that says who
        she is. Back she comes to the one address of the area every realm has for it, the
        callback of the sign-in, with SIGNED_OUT_STATE."""
        page = _realm_logout(self.auth_endpoint)
        if page is None:
            return None
        params = {
            "client_id": self.s.client_id,
            "post_logout_redirect_uri": self.s.redirect_uri,
            "state": SIGNED_OUT_STATE,
        }
        return f"{page}?{urlencode(params)}"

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
                    raise ProviderUnavailableError(
                        f"signing keys unavailable: {exc.__class__.__name__}"
                    ) from exc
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

    async def verify(self, token: str, *, audience: str | None) -> dict[str, Any]:
        """A token signed by the provider; `audience` None skips only the audience check."""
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
                options={
                    "require": ["exp", "iat", "iss", "sub"],
                    "verify_aud": audience is not None,
                },
            )
        except jwt.PyJWTError as exc:
            raise OIDCError(f"token rejected: {exc.__class__.__name__}") from exc
        return claims

    # -- back-channel sign-out -------------------------------------------------------------
    async def logout_request(self, token: str) -> LogoutRequest:
        """Check a logout token (Back-Channel Logout 1.0, 2.6) and name what it ends.

        Signature, `iss`, `aud` (exactly this client), `iat` within 300 s, `exp`,
        `jti` not seen before, the back-channel event, no `nonce`, and `sub` or `sid`.
        """
        if not 0 < len(token) <= MAX_LOGOUT_TOKEN:
            raise LogoutTokenError("malformed")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise LogoutTokenError("malformed") from exc
        kid = header.get("kid")
        if not isinstance(kid, str):
            raise LogoutTokenError("malformed")
        try:
            key = await self._key_for(kid)
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=[key.algorithm_name],
                audience=self.s.client_id,
                issuer=self.s.issuer,
                leeway=LEEWAY,
                options={"require": ["iss", "aud", "iat", "exp", "jti"]},
            )
        except (OIDCError, jwt.PyJWTError) as exc:
            raise LogoutTokenError("not_verified") from exc
        sub, sid = claims.get("sub"), claims.get("sid")
        known = sub if isinstance(sub, str) and 0 < len(sub) <= MAX_ID else None
        # From here on the token is the provider's and addressed to this client.
        if _audiences(claims.get("aud")) != [self.s.client_id]:
            raise LogoutTokenError("audience", known)
        now = time.time()
        iat, exp, jti = claims["iat"], claims["exp"], claims["jti"]
        if not isinstance(iat, int | float) or not now - LOGOUT_TOKEN_MAX_AGE <= iat:
            raise LogoutTokenError("too_old", known)
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_EVENT), dict):
            raise LogoutTokenError("event", known)
        if "nonce" in claims:
            raise LogoutTokenError("nonce", known)
        for value in (sub, sid):
            if value is not None and (not isinstance(value, str) or not 0 < len(value) <= MAX_ID):
                raise LogoutTokenError("identifier", known)
        if sub is None and sid is None:
            raise LogoutTokenError("no_subject")
        if not isinstance(jti, str) or not 0 < len(jti) <= MAX_ID:
            raise LogoutTokenError("jti", known)
        for seen, until in list(self._seen_jti.items()):
            if until < now:
                del self._seen_jti[seen]
        if jti in self._seen_jti:
            raise LogoutTokenError("replayed", known)
        if len(self._seen_jti) >= MAX_SEEN_JTI:
            # Bounded memory: the oldest go first; they are past their age anyway soon.
            del self._seen_jti[next(iter(self._seen_jti))]
        self._seen_jti[jti] = float(exp) + LEEWAY
        return LogoutRequest(sub=sub, sid=sid)

    async def ready(self) -> bool:
        try:
            await self._keys(force=True)
        except OIDCError:
            return False
        return True
