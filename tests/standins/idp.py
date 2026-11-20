"""Stand-in identity provider with the endpoints of a Keycloak realm.

It implements what the area uses: the authorisation code flow with PKCE (S256)
and nonce, refresh, standard token exchange with one requested audience, the
signing keys and the back-channel sign-out. `exchange_mode` makes it misbehave
on purpose so that the area's check of every issued token can be tested.
Nothing here talks to a real provider.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Response
from fastapi.responses import JSONResponse

ISSUER = "http://idp.test/realms/papaia"
CLIENT_ID = "papaia-me"
CLIENT_SECRET = "stand-in-client-secret"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"


@dataclass
class Person:
    sub: str
    username: str
    name: str
    locale: str | None = None


PEOPLE = {
    "anna": Person("0f1e2d3c-0000-4000-8000-00000000000a", "anna", "Anna Beispiel"),
    "ben": Person("0f1e2d3c-0000-4000-8000-00000000000b", "ben", "Ben Muster"),
}


@dataclass
class Grant:
    person: Person
    challenge: str
    nonce: str
    redirect_uri: str
    auth_time: int


@dataclass
class IdP:
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "stand-in-1"
    codes: dict[str, Grant] = field(default_factory=dict)
    refresh: dict[str, Grant] = field(default_factory=dict)
    access_lifetime: int = 300
    exchange_mode: str = "ok"
    exchanges: list[dict[str, str]] = field(default_factory=list)
    ended: list[str] = field(default_factory=list)
    ignore_prompt_login: bool = False
    clock_offset: int = 0

    def now(self) -> int:
        return int(time.time()) + self.clock_offset

    # -- what the browser would do at the provider's login page -------------
    def authorize(self, location: str, username: str) -> tuple[str, str]:
        """Sign `username` in for the authorisation request in `location`.

        Returns (code, state) as the provider would put them on the redirect.
        """
        query = {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}
        assert query["response_type"] == "code"
        assert query["client_id"] == CLIENT_ID
        assert query["code_challenge_method"] == "S256"
        person = PEOPLE[username]
        previous = [g for g in self.refresh.values() if g.person.sub == person.sub]
        fresh = query.get("prompt") == "login" and not self.ignore_prompt_login
        if previous and not fresh:
            auth_time = max(g.auth_time for g in previous)
        else:
            auth_time = self.now()
            if previous and auth_time <= max(g.auth_time for g in previous):
                auth_time = max(g.auth_time for g in previous) + 1
        code = secrets.token_urlsafe(16)
        self.codes[code] = Grant(
            person=person,
            challenge=query["code_challenge"],
            nonce=query.get("nonce", ""),
            redirect_uri=query["redirect_uri"],
            auth_time=auth_time,
        )
        return code, query["state"]

    # -- tokens ---------------------------------------------------------------
    def sign(self, claims: dict[str, Any]) -> str:
        return jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})

    def _base(self, grant: Grant, *, aud: str | list[str], azp: str = CLIENT_ID) -> dict[str, Any]:
        now = self.now()
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "sub": grant.person.sub,
            "aud": aud,
            "azp": azp,
            "iat": now,
            "exp": now + self.access_lifetime,
            "auth_time": grant.auth_time,
            "preferred_username": grant.person.username,
            "name": grant.person.name,
        }
        if grant.person.locale:
            claims["locale"] = grant.person.locale
        return claims

    def _token_set(self, grant: Grant) -> dict[str, Any]:
        refresh = secrets.token_urlsafe(24)
        self.refresh[refresh] = grant
        id_claims = self._base(grant, aud=CLIENT_ID)
        id_claims["nonce"] = grant.nonce
        return {
            "access_token": self.sign(self._base(grant, aud=CLIENT_ID)),
            "id_token": self.sign(id_claims),
            "refresh_token": refresh,
            "expires_in": self.access_lifetime,
            "token_type": "Bearer",
        }

    def exchanged(self, subject: dict[str, Any], audience: str) -> dict[str, Any]:
        grant = next(g for g in self.refresh.values() if g.person.sub == subject["sub"])
        claims = self._base(grant, aud=audience)
        claims["auth_time"] = subject.get("auth_time", grant.auth_time)
        mode = self.exchange_mode
        if mode == "two_audiences":
            claims["aud"] = [audience, "other-module"]
        elif mode == "account_audience":
            claims["aud"] = [audience, "account"]
        elif mode == "long_lifetime":
            claims["exp"] = claims["iat"] + 3600
        elif mode == "wrong_azp":
            claims["azp"] = "someone-else"
        elif mode == "wrong_sub":
            claims["sub"] = PEOPLE["ben"].sub if claims["sub"] != PEOPLE["ben"].sub else "x"
        elif mode == "wrong_issuer":
            claims["iss"] = "http://elsewhere.test/realms/papaia"
        if mode == "bad_signature":
            other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            token = jwt.encode(claims, other, algorithm="RS256", headers={"kid": self.kid})
        else:
            token = self.sign(claims)
        return {
            "access_token": token,
            "expires_in": claims["exp"] - claims["iat"],
            "token_type": "Bearer",
            "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
        }

    def jwks(self) -> dict[str, Any]:
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        public.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return {"keys": [public]}

    def decode_unverified(self, token: str) -> dict[str, Any]:
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
        return claims

    def decode(self, token: str, audience: str) -> dict[str, Any]:
        claims: dict[str, Any] = jwt.decode(
            token, self.key.public_key(), algorithms=["RS256"], audience=audience, issuer=ISSUER
        )
        return claims

    # -- the ASGI app ---------------------------------------------------------
    def app(self) -> FastAPI:
        app = FastAPI()
        base = urlsplit(ISSUER).path + "/protocol/openid-connect"

        @app.get(base + "/certs")
        async def certs() -> dict[str, Any]:
            return self.jwks()

        @app.post(base + "/token")
        async def token(  # noqa: PLR0911, PLR0917 - the form fields of the token endpoint
            grant_type: str = Form(...),
            client_id: str = Form(""),
            client_secret: str = Form(""),
            code: str = Form(""),
            code_verifier: str = Form(""),
            redirect_uri: str = Form(""),
            refresh_token: str = Form(""),
            subject_token: str = Form(""),
            audience: list[str] | None = Form(None),  # noqa: B008 - FastAPI form list
            scope: str = Form(""),
        ) -> Response:
            if client_id != CLIENT_ID or client_secret != CLIENT_SECRET:
                return JSONResponse({"error": "invalid_client"}, 401)
            if grant_type == "authorization_code":
                grant = self.codes.pop(code, None)
                if grant is None or grant.redirect_uri != redirect_uri:
                    return JSONResponse({"error": "invalid_grant"}, 400)
                digest = hashlib.sha256(code_verifier.encode()).digest()
                challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
                if challenge != grant.challenge:
                    return JSONResponse({"error": "invalid_grant", "reason": "pkce"}, 400)
                return JSONResponse(self._token_set(grant))
            if grant_type == "refresh_token":
                grant = self.refresh.pop(refresh_token, None)
                if grant is None:
                    return JSONResponse({"error": "invalid_grant"}, 400)
                return JSONResponse(self._token_set(grant))
            if grant_type == EXCHANGE:
                audiences = audience or []
                scopes = [s for s in scope.split() if s.startswith("aud-")]
                self.exchanges.append({"audience": ",".join(audiences), "scope": scope})
                if self.exchange_mode == "refuse":
                    return JSONResponse({"error": "access_denied"}, 403)
                # Realm policies papaia-one-audience-*: two managed audience scopes are refused.
                if len(scopes) > 1 or len(audiences) > 1:
                    return JSONResponse(
                        {"error": "invalid_request", "error_description": "Request not allowed"},
                        400,
                    )
                # The audience is only available through its optional scope.
                granted = [s.removeprefix("aud-") for s in scopes]
                if audiences and audiences[0] not in granted:
                    return JSONResponse({"error": "invalid_target"}, 400)
                if not granted:
                    return JSONResponse({"error": "invalid_target"}, 400)
                try:
                    subject = self.decode(subject_token, CLIENT_ID)
                except jwt.PyJWTError:
                    return JSONResponse({"error": "invalid_token"}, 400)
                answer = self.exchanged(subject, granted[0])
                if not audiences:
                    # Without the audience parameter the realm adds the audiences of
                    # its default scopes (account for a person with default roles).
                    claims = self.decode_unverified(answer["access_token"])
                    claims["aud"] = [granted[0], "account"]
                    answer["access_token"] = self.sign(claims)
                return JSONResponse(answer)
            return JSONResponse({"error": "unsupported_grant_type"}, 400)

        @app.post(base + "/logout")
        async def logout(refresh_token: str = Form("")) -> Response:
            grant = self.refresh.pop(refresh_token, None)
            if grant is not None:
                self.ended.append(grant.person.sub)
            return Response(status_code=204)

        return app
