"""Stand-in identity provider with the endpoints of a Keycloak realm.

It implements what the area uses: the authorisation code flow with PKCE (S256)
and nonce, refresh, standard token exchange with one requested audience, the
signing keys, the sign-out and logout tokens for the back-channel sign-out
(OpenID Connect Back-Channel Logout 1.0). `exchange_mode` makes it misbehave
on purpose so that the area's check of every issued token can be tested.
Nothing here talks to a real provider.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

ISSUER = "http://idp.test/realms/papaia"
CLIENT_ID = "papaia-me"
CLIENT_SECRET = "stand-in-client-secret"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"


@dataclass
class Person:
    sub: str
    username: str
    name: str
    locale: str | None = None
    # Realm roles in `realm_access.roles`: Keycloak's `roles` scope puts them into the access
    # token and the exchanged ones, never into the ID token.
    roles: tuple[str, ...] = ()


PEOPLE = {
    "anna": Person("0f1e2d3c-0000-4000-8000-00000000000a", "anna", "Anna Beispiel"),
    "ben": Person("0f1e2d3c-0000-4000-8000-00000000000b", "ben", "Ben Muster"),
    # An administrator of the realm; the area treats her like every other person.
    "dora": Person(
        "0f1e2d3c-0000-4000-8000-00000000000d",
        "dora",
        "Dora Verwaltung",
        roles=("admin", "realm-admin"),
    ),
}


# The browser's session at the stand-in's login page.
SSO_COOKIE = "stand_in_session"
# Passwords of the stand-in persons at the stand-in's login page; test values only.
PASSWORDS = {"anna": "stand-in-password-anna", "ben": "stand-in-password-ben"}


@dataclass
class Grant:
    person: Person
    challenge: str
    nonce: str
    redirect_uri: str
    auth_time: int
    # The provider's session; Keycloak names it in every token as `sid`.
    sid: str = field(default_factory=lambda: str(uuid.uuid4()))
    # Claims a session taken over by an administrator carries: Keycloak's
    # impersonator mappers (`impersonator.id`, `impersonator.username`) or the
    # actor claim of RFC 8693 (`act.sub`).
    acting: dict[str, Any] = field(default_factory=dict)
    # Whether a token of this session was exchanged for a module.
    exchanged: bool = False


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
    # Audiences the realm does not release to the area (a pairing still waiting).
    refused_audiences: set[str] = field(default_factory=set)
    exchanges: list[dict[str, str]] = field(default_factory=list)
    refreshes: int = 0
    # Answer a renewal with this status instead of tokens.
    refresh_status: int | None = None
    # Members that replace the ones of a renewal's answer.
    renewal_change: dict[str, Any] = field(default_factory=dict)
    ended: list[str] = field(default_factory=list)
    ignore_prompt_login: bool = False
    clock_offset: int = 0
    # Every token and refresh token issued, so that a test can check none of them
    # is in a URL, a page or a log.
    issued: list[str] = field(default_factory=list)

    def now(self) -> int:
        return int(time.time()) + self.clock_offset

    # -- what the browser would do at the provider's login page -------------
    def authorize(
        self, location: str, username: str, *, acting: dict[str, Any] | None = None
    ) -> tuple[str, str]:
        """Sign `username` in for the authorisation request in `location`.

        `acting` adds the claims of a session another identity took over.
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
            acting=dict(acting or {}),
        )
        return code, query["state"]

    def answers_silently(self, query: str, username: str) -> bool:
        """Whether an open session of `username` answers this request without the login page."""
        asked = parse_qs(query)
        times = [g.auth_time for g in self.refresh.values() if g.person.username == username]
        if not times or asked.get("prompt") == ["login"]:
            return False
        max_age = asked.get("max_age")
        return max_age is None or self.now() - max(times) <= int(max_age[0])

    def signed_in(self, query: str, username: str) -> Response:
        """Back to the area, with a session of the browser here."""
        code, state = self.authorize(f"{ISSUER}/protocol/openid-connect/auth?{query}", username)
        back = f"{parse_qs(query)['redirect_uri'][0]}?{urlencode({'code': code, 'state': state})}"
        answer = RedirectResponse(back, 302)
        answer.set_cookie(SSO_COOKIE, username, path="/", httponly=True)
        return answer

    # -- tokens ---------------------------------------------------------------
    def sign(self, claims: dict[str, Any]) -> str:
        token = jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})
        self.issued.append(token)
        return token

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
            "sid": grant.sid,
            "preferred_username": grant.person.username,
            "name": grant.person.name,
        }
        if grant.person.locale:
            claims["locale"] = grant.person.locale
        if grant.person.roles:
            claims["realm_access"] = {"roles": list(grant.person.roles)}
        claims.update(grant.acting)
        return claims

    def _token_set(self, grant: Grant) -> dict[str, Any]:
        refresh = secrets.token_urlsafe(24)
        self.refresh[refresh] = grant
        self.issued.append(refresh)
        id_claims = self._base(grant, aud=CLIENT_ID)
        id_claims["nonce"] = grant.nonce
        # Keycloak's `roles` scope writes the realm roles into the access token alone.
        id_claims.pop("realm_access", None)
        return {
            "access_token": self.sign(self._base(grant, aud=CLIENT_ID)),
            "id_token": self.sign(id_claims),
            "refresh_token": refresh,
            "expires_in": self.access_lifetime,
            "token_type": "Bearer",
        }

    def _refreshed(self, refresh_token: str) -> Response:
        failing = self.refresh_status is not None
        grant = None if failing else self.refresh.pop(refresh_token, None)
        if grant is None:
            return JSONResponse({"error": "invalid_grant"}, self.refresh_status or 400)
        self.refreshes += 1
        answer = self._token_set(grant)
        if grant.exchanged:
            # Keycloak 26.7: after a token exchange in this session, whose scope has no
            # `openid`, a renewal brings no ID token.
            del answer["id_token"]
        return JSONResponse({**answer, **self.renewal_change})

    def exchanged(self, subject: dict[str, Any], audience: str) -> dict[str, Any]:
        grants = [g for g in self.refresh.values() if g.person.sub == subject["sub"]]
        grant = next((g for g in grants if g.sid == subject.get("sid")), grants[0])
        grant.exchanged = True
        # `auth_time` is the one of the provider session now, not of the subject token: a
        # password entry for another client of the same session moves it (Keycloak).
        claims = self._base(grant, aud=audience)
        # The exchange keeps the provider session of the subject token.
        claims["sid"] = subject.get("sid", grant.sid)
        mode = self.exchange_mode
        if mode == "other_auth_time":
            claims["auth_time"] += 1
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
        elif mode == "other_sid":
            claims["sid"] = str(uuid.uuid4())
        if mode == "bad_signature":
            other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            token = jwt.encode(claims, other, algorithm="RS256", headers={"kid": self.kid})
            self.issued.append(token)
        else:
            token = self.sign(claims)
        answer: dict[str, Any] = {
            "access_token": token,
            "expires_in": claims["exp"] - claims["iat"],
            "token_type": "Bearer",
            "issued_token_type": "urn:ietf:params:oauth:token-type:access_token",
        }
        if mode == "with_refresh_token":
            answer["refresh_token"] = secrets.token_urlsafe(24)
            self.issued.append(answer["refresh_token"])
        elif mode == "unknown_member":
            answer["granted_roles"] = ["admin"]
        return answer

    def logout_token(self, sub: str | None = None, sid: str | None = None, **change: Any) -> str:
        """A logout token as the provider posts it to the back-channel sign-out URL.

        `change` replaces or (with the value None) removes single claims; the key
        `signing_key` signs with another key."""
        now = self.now()
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 120,
            "jti": str(uuid.uuid4()),
            "events": {BACKCHANNEL_EVENT: {}},
        }
        if sub is not None:
            claims["sub"] = sub
        if sid is not None:
            claims["sid"] = sid
        key = change.pop("signing_key", self.key)
        for name, value in change.items():
            if value is None:
                claims.pop(name, None)
            else:
                claims[name] = value
        token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": self.kid})
        self.issued.append(token)
        return token

    def sign_in_elsewhere(self, sub: str, **acting: Any) -> None:
        """A password entry for another client in the same browser session."""
        for grant in self.refresh.values():
            if grant.person.sub == sub:
                grant.auth_time += 60
                grant.acting.update(acting)

    def sid_of(self, sub: str) -> str:
        """The provider session of the latest sign-in of `sub`."""
        return [g for g in self.refresh.values() if g.person.sub == sub][-1].sid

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
            request: Request,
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
            basic = request.headers.get("authorization", "")
            if basic.startswith("Basic "):
                # client_secret_basic (RFC 6749 2.3.1), as the exchange client sends it.
                pair = base64.b64decode(basic[6:]).decode()
                client_id, _, client_secret = pair.partition(":")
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
                return self._refreshed(refresh_token)
            if grant_type == EXCHANGE:
                audiences = audience or []
                scopes = [s for s in scope.split() if s.startswith("aud-")]
                self.exchanges.append(
                    {
                        "audience": ",".join(audiences),
                        "scope": scope,
                        "auth": "basic" if basic.startswith("Basic ") else "form",
                        "correlation_id": request.headers.get("x-papaia-correlation-id", ""),
                    }
                )
                if self.exchange_mode == "refuse" or self.refused_audiences & set(audiences):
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

        def login_page(query: str, failed: bool) -> HTMLResponse:
            action = html.escape(f"{base}/login-actions/authenticate?{query}")
            note = '<p role="alert">Invalid username or password.</p>' if failed else ""
            return HTMLResponse(
                f"<!doctype html><title>Sign in</title>{note}"
                f'<form id="kc-form-login" method="post" action="{action}">'
                '<input name="username" autocomplete="username">'
                '<input type="password" name="password" autocomplete="current-password">'
                '<input type="hidden" name="credentialId" value="">'
                '<button name="login" value="Sign In">Sign In</button></form>',
                401 if failed else 200,
            )

        # The login page a browser sees (the realm's form, without scripts).
        # As Keycloak does, it answers without the page while the browser has a session here, except
        # with `prompt=login` or when the sign-in is older than `max_age`.
        @app.get(base + "/auth")
        async def auth(request: Request) -> Response:
            username = request.cookies.get(SSO_COOKIE, "")
            if username not in PEOPLE or not self.answers_silently(request.url.query, username):
                return login_page(request.url.query, failed=False)
            return self.signed_in(request.url.query, username)

        @app.post(base + "/login-actions/authenticate")
        async def authenticate(
            request: Request, username: str = Form(""), password: str = Form("")
        ) -> Response:
            known = PASSWORDS.get(username)
            if known is None or not hmac.compare_digest(known, password):
                return login_page(request.url.query, failed=True)
            return self.signed_in(request.url.query, username)

        @app.post(base + "/logout")
        async def logout(refresh_token: str = Form("")) -> Response:
            grant = self.refresh.pop(refresh_token, None)
            if grant is not None:
                self.ended.append(grant.person.sub)
            return Response(status_code=204)

        return app
