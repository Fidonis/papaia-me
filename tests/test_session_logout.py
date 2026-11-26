"""The shared sign-out and the session of the area (ME-30, PLT-29, MF-42, security 1.8).

- The session cookie is signed with `ME_SESSION_SECRET` (ISB-B20); without a key of
  at least 32 bytes the area does not start.
- `/auth/backchannel-logout` takes the provider's logout token (OpenID Connect
  Back-Channel Logout 1.0) and ends every session of that provider session or person.
- A writing request from another origin is refused, whatever token it carries.

Checked against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from itertools import count
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from papaia_kit.audit.outbox import prepare_row

from app.auth import oidc as oidc_module
from app.config import Settings
from app.main import create_app
from app.routers import auth as auth_router
from conftest import PUBLIC_URL, World, audit_rows, csrf, make_settings, query, sign_in
from standins.idp import CLIENT_ID, PEOPLE
from token_checks import assert_no_token_in_url

ANNA = PEOPLE["anna"].sub
BACKCHANNEL = "/auth/backchannel-logout"

# -- session key ----------------------------------------------------------------------------

ENV = {
    "OIDC_ISSUER": "https://auth.example.test/realms/papaia",
    "ME_OIDC_CLIENT_SECRET": "x",
    "ME_PUBLIC_URL": "https://me.example.test",
}


@pytest.mark.parametrize("value", [None, "", "short-key", " " * 40])
def test_the_area_does_not_start_without_a_session_key_of_32_bytes(value: str | None) -> None:
    env = dict(ENV)
    if value is not None:
        env["ME_SESSION_SECRET"] = value
    with pytest.raises(SystemExit) as stop:
        Settings.from_env(env)
    # The line names the setting, never a value.
    assert "ME_SESSION_SECRET" in str(stop.value)
    if value:
        assert value.strip() not in str(stop.value) or not value.strip()


def test_the_session_key_is_read_and_never_shown() -> None:
    key = "k" * 32
    s = Settings.from_env({**ENV, "ME_SESSION_SECRET": key})
    assert s.session_secret == key
    assert key not in repr(s)


@pytest.mark.concept("3.3")
def test_a_session_id_without_its_signature_is_not_a_session(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    sid = client.cookies["papaia_me_session"].split(".")[0]
    client.cookies.clear()
    client.cookies.set("papaia_me_session", sid, domain="me.test")
    assert client.get("/").status_code == 303


@pytest.mark.concept("3.3")
def test_a_cookie_signed_with_another_key_is_not_a_session(world: World) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as first:
        sign_in(first, world.idp, "anna")
        cookie = first.cookies["papaia_me_session"]
        sid = cookie.split(".")[0]
        other = make_settings(world.config_dir, session_secret="another-key-" + "o" * 32)
        forged = sid + "." + create_app(other).state.sessions.sign(sid).split(".")[1]
        first.cookies.clear()
        first.cookies.set("papaia_me_session", forged, domain="me.test")
        assert first.get("/").status_code == 303
        first.cookies.set("papaia_me_session", cookie, domain="me.test")
        assert first.get("/").status_code == 200


@pytest.mark.concept("3.6")
def test_session_cookie_is_httponly_secure_samesite_and_no_token_in_the_url(
    client: TestClient, world: World
) -> None:
    """PLT-29-A2 for the area: cookie flags, no token in a URL or in script storage."""
    r = client.get("/auth/login")
    assert_no_token_in_url(r.headers["location"], issued=world.idp.issued)
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    header = r.headers["set-cookie"].lower()
    assert "httponly" in header and "secure" in header and "samesite=lax" in header
    assert world.idp.issued  # the provider issued tokens, and none of them is in the URL
    assert_no_token_in_url(r.headers["location"], issued=world.idp.issued)
    page = client.get("/").text
    assert "localStorage" not in page and "sessionStorage" not in page


def challenge_holding_eyj() -> tuple[bytes, str]:
    """32 bytes whose PKCE challenge (base64url of their verifier's SHA-256) holds `eyJ`;
    found by counting from zero, so the value is the same in every run."""
    for n in count():
        raw = n.to_bytes(32, "big")
        verifier = base64.urlsafe_b64encode(raw).rstrip(b"=")
        digest = hashlib.sha256(verifier).digest()
        challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
        if "eyJ" in challenge:
            return raw, challenge
    raise AssertionError("unreachable")


@pytest.mark.concept("3.6")
def test_no_token_in_the_url_when_state_nonce_and_challenge_hold_eyj(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The random values of the authorize URL may hold `eyJ`; that is no token (run 45633182430)."""
    state, nonce = (
        "H7rgeyJE83tWUSSTXneYRnaI2zHR-dCbUepvZQmukdw",
        "eyJub25jZSI6Im5vIHRva2VuIn0-x" * 2,
    )
    forced = iter([state, nonce])
    raw, challenge = challenge_holding_eyj()
    monkeypatch.setattr(
        auth_router, "secrets", SimpleNamespace(token_urlsafe=lambda n: next(forced))
    )
    monkeypatch.setattr(oidc_module, "os", SimpleNamespace(urandom=lambda n: raw[:n]))
    r = client.get("/auth/login")
    location = r.headers["location"]
    q = query(location)
    assert (q["state"], q["nonce"], q["code_challenge"]) == (state, nonce, challenge)
    assert location.count("eyJ") >= 3  # the former substring check fails here
    assert_no_token_in_url(location, issued=world.idp.issued)
    code, returned = world.idp.authorize(location, "anna")
    r = client.get("/auth/callback", params={"code": code, "state": returned})
    assert r.status_code == 302 and "papaia_me_session" in client.cookies
    assert_no_token_in_url(r.headers["location"], issued=world.idp.issued)


# -- back-channel sign-out ------------------------------------------------------------------


def backchannel(client: TestClient, token: str) -> int:
    r = client.post(BACKCHANNEL, data={"logout_token": token})
    assert r.headers["cache-control"] == "no-store"
    status: int = r.status_code
    return status


@pytest.mark.concept("3.3")
def test_a_logout_token_with_the_session_ends_that_session(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200
    sid = world.idp.sid_of(ANNA)
    other = TestClient(client.app, base_url=PUBLIC_URL, follow_redirects=False)
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        assert backchannel(other, world.idp.logout_token(sub=ANNA, sid=sid)) == 200
    # The browser's next page asks for a sign-in; no module receives anything more.
    seen = len(world.flow.seen)
    assert client.get("/").status_code == 303
    assert len(world.flow.seen) == seen
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "backchannel_logout"]
    assert len(rows) == 1
    prepare_row(rows[0], 1)
    assert rows[0]["result"] == "allowed" and rows[0]["effect"] == "delete"
    assert rows[0]["sub"] == ANNA
    # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
    assert sid not in caplog.text


@pytest.mark.concept("3.3")
def test_a_logout_token_with_the_person_only_ends_all_sessions_of_the_person(
    world: World,
) -> None:
    app = create_app(world.settings, transport=world.net)
    with (
        TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as a1,
        TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as a2,
        TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as b,
    ):
        sign_in(a1, world.idp, "anna")
        sign_in(a2, world.idp, "anna")
        sign_in(b, world.idp, "ben")
        assert backchannel(b, world.idp.logout_token(sub=ANNA)) == 200
        assert a1.get("/").status_code == 303
        assert a2.get("/").status_code == 303
        assert b.get("/").status_code == 200


@pytest.mark.concept("3.3")
def test_a_logout_token_of_another_provider_session_leaves_the_session(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = world.idp.logout_token(sub=ANNA, sid="0d9a4f3c-1111-4222-8333-444455556666")
    assert backchannel(client, token) == 200
    assert client.get("/").status_code == 200


@pytest.mark.concept("3.3")
def test_the_exchanged_tokens_of_the_person_are_dropped(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    keeper = client.app.state.modules.keeper  # type: ignore[attr-defined]
    forgotten: list[str] = []
    real = keeper.exchange_client.forget

    def spy(sub: str) -> None:
        forgotten.append(sub)
        real(sub)

    keeper.exchange_client.forget = spy
    assert backchannel(client, world.idp.logout_token(sub=ANNA, sid=world.idp.sid_of(ANNA))) == 200
    assert forgotten == [ANNA]


def _bad_tokens(world: World) -> dict[str, str]:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = int(time.time())
    return {
        "signature": world.idp.logout_token(sub=ANNA, signing_key=other),
        "issuer": world.idp.logout_token(sub=ANNA, iss="http://elsewhere.test/realms/papaia"),
        "audience": world.idp.logout_token(sub=ANNA, aud="papaia-flow"),
        "two_audiences": world.idp.logout_token(sub=ANNA, aud=[CLIENT_ID, "papaia-flow"]),
        "no_events": world.idp.logout_token(sub=ANNA, events=None),
        "other_event": world.idp.logout_token(sub=ANNA, events={"urn:example:other": {}}),
        "event_not_object": world.idp.logout_token(
            sub=ANNA, events={"http://schemas.openid.net/event/backchannel-logout": "x"}
        ),
        "nonce": world.idp.logout_token(sub=ANNA, nonce="n"),
        "no_sub_no_sid": world.idp.logout_token(),
        "no_jti": world.idp.logout_token(sub=ANNA, jti=None),
        "no_iat": world.idp.logout_token(sub=ANNA, iat=None),
        "expired": world.idp.logout_token(sub=ANNA, iat=now - 600, exp=now - 300),
        "old": world.idp.logout_token(sub=ANNA, iat=now - 3600, exp=now + 60),
        "long_sub": world.idp.logout_token(sub="a" * 300),
        "not_a_jwt": "not-a-token",
        "too_long": "e" * 20_000,
    }


VERIFIED = {"two_audiences", "no_events", "other_event", "event_not_object", "nonce", "old"}


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(
    "case",
    [
        "signature",
        "issuer",
        "audience",
        "two_audiences",
        "no_events",
        "other_event",
        "event_not_object",
        "nonce",
        "no_sub_no_sid",
        "no_jti",
        "no_iat",
        "expired",
        "old",
        "long_sub",
        "not_a_jwt",
        "too_long",
    ],
)
def test_a_logout_token_that_fails_a_check_ends_nothing(
    client: TestClient, world: World, case: str, caplog: pytest.LogCaptureFixture
) -> None:
    sign_in(client, world.idp, "anna")
    token = _bad_tokens(world)[case]
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        assert backchannel(client, token) == 400
    assert client.get("/").status_code == 200
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "backchannel_logout"]
    # A row names a person only when the provider's signature vouches for the token.
    if case in VERIFIED:
        assert [(r["result"], r["sub"]) for r in rows] == [("denied", ANNA)]
        prepare_row(rows[0], 1)
    else:
        assert rows == []
    # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
    assert token not in caplog.text or case == "not_a_jwt"


@pytest.mark.concept("3.3")
def test_a_logout_token_counts_once(client: TestClient, world: World) -> None:
    token = world.idp.logout_token(sub=PEOPLE["ben"].sub)
    assert backchannel(client, token) == 200
    assert backchannel(client, token) == 400


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(
    "form",
    [
        {},
        {"logout_token": ""},
        {"logout_token": "a.b.c", "extra": "1"},
    ],
)
def test_the_back_channel_takes_exactly_one_logout_token(
    client: TestClient, form: dict[str, str]
) -> None:
    assert client.post(BACKCHANNEL, data=form).status_code == 400


def test_the_back_channel_takes_a_form_only(client: TestClient, world: World) -> None:
    token = world.idp.logout_token(sub=ANNA)
    r = client.post(BACKCHANNEL, json={"logout_token": token})
    assert r.status_code == 400


# -- requests from another origin ------------------------------------------------------------


@pytest.mark.concept("3.6")
@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://me.test"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://me.test", "Sec-Fetch-Site": "cross-site"},
    ],
)
@pytest.mark.parametrize("path", ["/auth/logout", "/m/flow/notifications", "/groups/platform"])
def test_a_writing_request_from_another_origin_is_refused(
    client: TestClient,
    world: World,
    headers: dict[str, str],
    path: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client, "/m/flow/notifications")
    puts = len([s for s in world.flow.seen if s.method == "PUT"])
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        r = client.post(path, data={"csrf_token": token, "lang": "en"}, headers=headers)
    assert r.status_code == 403
    # Still signed in, nothing written, the provider session untouched.
    assert client.get("/").status_code == 200
    assert len([s for s in world.flow.seen if s.method == "PUT"]) == puts
    assert world.idp.ended == []
    rows = [r for r in audit_rows(caplog) if r.get("error_code") == "foreign_origin"]
    assert len(rows) == 1 and rows[0]["result"] == "denied"
    prepare_row(rows[0], 1)


@pytest.mark.concept("3.6")
@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://me.test"},
        {"Sec-Fetch-Site": "same-origin"},
        {"Origin": "https://me.test", "Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
        {},
    ],
)
def test_a_writing_request_from_the_area_itself_is_taken(
    client: TestClient, world: World, headers: dict[str, str]
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/auth/logout", data={"csrf_token": csrf(client)}, headers=headers)
    assert r.status_code == 303
    assert world.idp.ended == [ANNA]


@pytest.mark.concept("3.6")
def test_the_csrf_token_is_still_required_from_the_own_origin(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/auth/logout", headers={"Origin": "https://me.test"})
    assert r.status_code == 403
    assert client.get("/").status_code == 200


@pytest.mark.concept("3.6")
def test_the_back_channel_is_not_bound_to_the_browser_origin(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = world.idp.logout_token(sub=ANNA, sid=world.idp.sid_of(ANNA))
    r = client.post(
        BACKCHANNEL, data={"logout_token": token}, headers={"Origin": "http://idp.test"}
    )
    assert r.status_code == 200


# -- own sign-out ----------------------------------------------------------------------------


@pytest.mark.concept("3.6")
def test_sign_out_drops_the_exchanged_tokens_and_is_audited(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    keeper = client.app.state.modules.keeper  # type: ignore[attr-defined]
    forgotten: list[str] = []
    keeper.exchange_client.forget = forgotten.append
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        r = client.post("/auth/logout", data={"csrf_token": csrf(client)})
    assert r.status_code == 303
    assert forgotten == [ANNA]
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "logout"]
    assert len(rows) == 1
    prepare_row(rows[0], 1)
    assert rows[0]["sub"] == ANNA and rows[0]["effect"] == "delete"
