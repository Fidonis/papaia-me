"""Measure whether a fresh sign-in survives the token exchange of the area.

Runs against a live sign-in service (realm with the client of the area, the module
audiences as optional scopes and the one-audience policies, see the core's realm
sync). Steps:

1. sign in with the authorization code flow and PKCE (no browser: the login form is
   posted directly), exchange the access token for one audience;
2. after a pause, sign in again in the same session with ``prompt=login`` and
   ``max_age=0`` and exchange again;
3. ask for two audience scopes at once (the policy must refuse it).

Tokens are decoded without checking the signature: this is a measurement of the
claims the service issues, not a check a module would rely on. The output is a
JSON summary of claims only; no token, secret or password is printed. Session
identifiers (``jti``, ``sid``, ``session_state``) are redacted.

Usage::

    python scripts/live_auth_time.py --base-url http://127.0.0.1:PORT --realm papaia \\
        --client-id papaia-me --client-secret-file SECRET_FILE \\
        --user anna --password-file PASSWORD_FILE --audience flow \\
        --second-audience assist-api --redirect-uri http://127.0.0.1/cb
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import http.cookiejar
import json
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, override

EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
REDACTED = ("jti", "sid", "session_state")
_FORM_ACTION = re.compile(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', re.DOTALL)


class _Stop(Exception):  # noqa: N818 - the redirect that ends the sign-in, not a failure
    def __init__(self, location: str) -> None:
        super().__init__(location)
        self.location = location


class _StopAtRedirectUri(urllib.request.HTTPRedirectHandler):
    def __init__(self, redirect_uri: str) -> None:
        self.redirect_uri = redirect_uri

    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        if newurl.startswith(self.redirect_uri):
            raise _Stop(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def claims(token: str) -> dict[str, Any]:
    """The payload of a JWT, unverified, with session identifiers redacted."""
    payload = token.split(".")[1]
    data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    for key in REDACTED:
        if key in data:
            data[key] = "<redacted>"
    return data


class _LoopbackPolicy(http.cookiejar.DefaultCookiePolicy):
    """Sends cookies marked Secure over plain http too: the measurement runs against a
    throwaway service on the loopback address without TLS."""

    def return_ok_secure(self, cookie: http.cookiejar.Cookie, request: Any) -> bool:
        return True


class Session:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        if urllib.parse.urlsplit(args.base_url).scheme not in ("http", "https"):
            raise SystemExit("--base-url must be an http or https address")
        self.base = f"{args.base_url.rstrip('/')}/realms/{args.realm}/protocol/openid-connect"
        self.secret = Path(args.client_secret_file).read_text(encoding="utf-8").strip()
        self.password = Path(args.password_file).read_text(encoding="utf-8").strip()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar(policy=_LoopbackPolicy())),
            _StopAtRedirectUri(args.redirect_uri),
        )

    def sign_in(self, extra: dict[str, str]) -> dict[str, Any]:
        """Code flow with PKCE; posts the login form when the service shows one."""
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        query = {
            "client_id": self.args.client_id,
            "response_type": "code",
            "scope": "openid",
            "redirect_uri": self.args.redirect_uri,
            "state": secrets.token_urlsafe(16),
            "nonce": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            **extra,
        }
        url = f"{self.base}/auth?{urllib.parse.urlencode(query)}"
        form_posted = False
        try:
            with self.opener.open(url, timeout=20) as resp:
                page = resp.read().decode("utf-8", "replace")
            match = _FORM_ACTION.search(page)
            if match is None:
                raise SystemExit("no login form and no redirect")
            body = urllib.parse.urlencode(
                {"username": self.args.user, "password": self.password, "credentialId": ""}
            ).encode()
            form_posted = True
            with self.opener.open(html.unescape(match.group(1)), body, timeout=20) as resp:
                raise SystemExit("login did not redirect: " + str(resp.status))
        except _Stop as stop:
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(stop.location).query)
        if "code" not in params:
            raise SystemExit(f"no code in redirect: {sorted(params)}")
        tokens = self._token(
            {
                "grant_type": "authorization_code",
                "code": params["code"][0],
                "redirect_uri": self.args.redirect_uri,
                "code_verifier": verifier,
            }
        )
        return {
            "login_form_posted": form_posted,
            "access": claims(tokens["access_token"]),
            "id": claims(tokens["id_token"]),
            "_access_token": tokens["access_token"],
        }

    def _token(self, form: dict[str, str]) -> dict[str, Any]:
        form = {**form, "client_id": self.args.client_id, "client_secret": self.secret}
        # The scheme of the base URL is checked in __init__.
        req = urllib.request.Request(f"{self.base}/token", urllib.parse.urlencode(form).encode())  # noqa: S310
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310
            answer: dict[str, Any] = json.load(resp)
            return answer

    def exchange(self, subject: str, scopes: list[str], audience: str) -> dict[str, Any]:
        form = {
            "grant_type": EXCHANGE,
            "subject_token": subject,
            "subject_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "requested_token_type": "urn:ietf:params:oauth:token-type:access_token",
            "scope": " ".join(scopes),
            "audience": audience,
        }
        try:
            tokens = self._token(form)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            return {"status": exc.code, "error": json.loads(detail) if detail else None}
        access = claims(tokens["access_token"])
        return {
            "status": 200,
            "claims": access,
            "auth_time_present": "auth_time" in access,
            "lifetime_s": access.get("exp", 0) - access.get("iat", 0),
        }


def run(args: argparse.Namespace) -> dict[str, Any]:
    session = Session(args)
    first = session.sign_in({})
    first_exchange = session.exchange(
        first.pop("_access_token"), [f"aud-{args.audience}"], args.audience
    )
    time.sleep(args.pause)
    second = session.sign_in({"prompt": "login", "max_age": "0"})
    subject = second.pop("_access_token")
    second_exchange = session.exchange(subject, [f"aud-{args.audience}"], args.audience)
    result: dict[str, Any] = {
        "first_sign_in": first,
        "first_exchange": first_exchange,
        "pause_s": args.pause,
        "fresh_sign_in": second,
        "fresh_exchange": second_exchange,
        "fresh_auth_time_newer": second["id"].get("auth_time", 0) > first["id"].get("auth_time", 0),
    }
    if args.second_audience:
        result["two_audiences"] = session.exchange(
            subject, [f"aud-{args.audience}", f"aud-{args.second_audience}"], args.audience
        )
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--realm", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--client-secret-file", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--audience", required=True)
    parser.add_argument("--second-audience", default="")
    parser.add_argument("--redirect-uri", default="http://127.0.0.1/cb")
    parser.add_argument("--pause", type=float, default=3.0)
    args = parser.parse_args(argv)
    json.dump(run(args), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
