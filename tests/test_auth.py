"""Sign-in, server-side session, sign-out and step-up (concept 3.3, 3.6).

Checked against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.auth.oidc import ProviderUnavailableError
from app.web import sign_in_path
from conftest import World, csrf, query, sign_in
from standins.idp import CLIENT_ID, PEOPLE
from token_checks import assert_no_jwt_in_text


@pytest.mark.concept("3.3")
def test_unauthenticated_page_redirects_to_sign_in(client: TestClient) -> None:
    r = client.get("/m/flow/notifications")
    assert r.status_code == 303
    assert r.headers["location"] == "/auth/login?next=%2Fm%2Fflow%2Fnotifications"


@pytest.mark.concept("3.3")
def test_no_sign_in_address_looks_like_a_path_handed_over_in_a_parameter() -> None:
    """Proxies with the common "block exploits" rules answer such a query with 403, and the
    person never reaches the sign-in (`=/m/` of a group's page matches)."""
    rule = re.compile(r"[a-zA-Z0-9_]=/([a-z0-9_.]//?)+")
    assert rule.search("next=/m/flow/deputies")
    for path in ("/auth/login", "/auth/step-up"):
        address = sign_in_path(path, "/m/flow/deputies?from=flow:home:-", cancel="/m/x/y")
        assert not rule.search(address)
        assert query(address) == {"next": "/m/flow/deputies?from=flow:home:-", "cancel": "/m/x/y"}


@pytest.mark.concept("3.3")
def test_the_way_back_after_the_sign_in_is_the_page_asked_for(
    client: TestClient, world: World
) -> None:
    started = client.get(client.get("/m/flow/notifications").headers["location"])
    code, state = world.idp.authorize(started.headers["location"], "anna")
    done = client.get("/auth/callback", params={"code": code, "state": state})
    assert done.headers["location"] == "/m/flow/notifications"


@pytest.mark.concept("3.3")
def test_login_uses_code_flow_with_pkce_s256_state_and_nonce(client: TestClient) -> None:
    r = client.get("/auth/login")
    assert r.status_code == 302
    q = query(r.headers["location"])
    assert r.headers["location"].startswith(
        "http://idp.test/realms/papaia/protocol/openid-connect/auth?"
    )
    assert q["response_type"] == "code"
    assert q["client_id"] == CLIENT_ID
    assert q["code_challenge_method"] == "S256"
    assert len(q["code_challenge"]) == 43
    assert len(q["state"]) >= 32 and len(q["nonce"]) >= 32
    assert q["redirect_uri"] == "https://me.test/auth/callback"
    assert "openid" in q["scope"].split()


@pytest.mark.concept("3.3")
def test_sign_in_sets_only_an_opaque_session_cookie(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    cookies = dict(client.cookies.items())
    assert set(cookies) == {"papaia_me_session"}
    value = cookies["papaia_me_session"]
    # 32 random bytes and their HMAC-SHA-256, nothing that decodes to a token or claims.
    sid, mac = value.split(".")
    assert len(sid) == 43 and len(mac) == 43
    page = client.get("/").text
    for token in world.idp.refresh:
        # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
        assert token not in page and token not in value
    # No JWT anywhere in the page; the CSRF token is random base64url and may hold `eyJ`.
    assert_no_jwt_in_text(page, issued=world.idp.issued)


@pytest.mark.concept("3.6")
def test_session_cookie_is_httponly_secure_lax(client: TestClient, world: World) -> None:
    r = client.get("/auth/login")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    header = r.headers["set-cookie"].lower()
    assert "papaia_me_session=" in header
    assert "httponly" in header and "secure" in header and "samesite=lax" in header


@pytest.mark.concept("3.3")
def test_callback_returns_to_the_requested_page(client: TestClient, world: World) -> None:
    r = client.get("/auth/login", params={"next": "/m/flow/notifications"})
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.headers["location"] == "/m/flow/notifications"


@pytest.mark.concept("3.3")
@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/", "/\\evil", "x"])
def test_next_is_only_a_local_path(client: TestClient, world: World, target: str) -> None:
    r = client.get("/auth/login", params={"next": target})
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.headers["location"] == "/"


@pytest.mark.concept("3.3")
def test_callback_with_unknown_state_is_refused(client: TestClient, world: World) -> None:
    r = client.get("/auth/login")
    code, _state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": "forged"})
    assert r.status_code == 400
    assert "papaia_me_session" not in client.cookies


@pytest.mark.concept("3.3")
def test_callback_from_another_browser_is_refused(client: TestClient, world: World) -> None:
    """Login CSRF: the state is bound to the browser that started the sign-in."""
    r = client.get("/auth/login")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    client.cookies.clear()
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 400


@pytest.mark.concept("3.3")
def test_state_is_single_use(client: TestClient, world: World) -> None:
    r = client.get("/auth/login")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 302
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 400


@pytest.mark.concept("3.3")
def test_provider_error_is_shown_without_reflecting_input(client: TestClient) -> None:
    r = client.get("/auth/callback", params={"error": "<script>alert(1)</script>"})
    assert r.status_code == 400
    assert "<script>alert(1)</script>" not in r.text


@pytest.mark.concept("3.3")
def test_new_session_id_after_sign_in(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    first = client.cookies["papaia_me_session"]
    sign_in(client, world.idp, "anna")
    assert client.cookies["papaia_me_session"] != first


@pytest.mark.concept("3.3")
def test_forged_session_cookie_is_not_a_session(client: TestClient) -> None:
    client.cookies.set("papaia_me_session", "A" * 43, domain="me.test")
    assert client.get("/").status_code == 303


@pytest.mark.concept("3.6")
def test_sign_out_needs_csrf_and_ends_the_provider_session(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.post("/auth/logout").status_code == 403
    token = csrf(client)
    r = client.post("/auth/logout", data={"csrf_token": token})
    assert r.status_code == 303
    assert world.idp.ended == [PEOPLE["anna"].sub]
    assert client.get("/").status_code == 303


@pytest.mark.concept("3.3")
def test_expired_access_token_is_refreshed(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    before = set(world.idp.refresh)
    for s in client.app.state.sessions.all():  # type: ignore[attr-defined]
        s.access_expires_at = time.time() - 1
        s.module_tokens.clear()
    r = client.get("/")
    assert r.status_code == 200
    # The refresh token was used once and rotated.
    assert set(world.idp.refresh).isdisjoint(before)
    assert "Per E-Mail" in r.text or "E-Mail" in r.text


def _renew(client: TestClient) -> Any:
    """The next page needs a new token of the area."""
    for s in client.app.state.sessions.all():  # type: ignore[attr-defined]
        s.access_expires_at = time.time() - 1
        s.module_tokens.clear()
    return client.get("/")


@pytest.mark.concept("3.3", "3.6")
def test_a_renewal_without_an_id_token_keeps_the_session_and_its_sign_in_time(
    client: TestClient, world: World
) -> None:
    """Keycloak sends none once a token was exchanged for a module."""
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200 and world.idp.exchanges
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    session.auth_time -= 320
    signed_in = session.auth_time
    for turn in (1, 2):
        assert _renew(client).status_code == 200
        assert world.idp.refreshes == turn
    assert list(client.app.state.sessions.all()) == [session]  # type: ignore[attr-defined]
    # A renewal without the person never counts as a fresh sign-in.
    assert session.auth_time == signed_in


@pytest.mark.concept("3.3", "ME-34")
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"azp": "papaia-other"}, "another client"),
        ({"azp": None}, "another client"),
        ({"sub": PEOPLE["ben"].sub}, "another person"),
        ({"sid": "00000000-0000-4000-8000-000000000000"}, "another session"),
        ({"act": {"sub": "admin"}}, "taken over"),
        ({"impersonator": {"id": "admin"}}, "taken over"),
        ({"iss": "http://elsewhere.test/realms/papaia"}, "InvalidIssuerError"),
        ({"exp": 1}, "ExpiredSignatureError"),
        ("not.a.token", "malformed"),
        ("", "lacks a token"),
    ],
)
def test_a_renewal_without_an_id_token_is_checked_by_its_access_token(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture, change: Any, reason: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200 and world.idp.exchanges
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    access = change
    if isinstance(change, dict):
        claims = {**world.idp.decode_unverified(session.access_token), **change}
        access = world.idp.sign({k: v for k, v in claims.items() if v is not None})
    world.idp.renewal_change = {"access_token": access}
    with caplog.at_level("INFO"):
        r = _renew(client)
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/login")
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]
    ended = [m for m in caplog.messages if m.startswith("session ended: ")]
    assert ended and reason in ended[0]
    assert not any(t in caplog.text for t in world.idp.issued)


@pytest.mark.concept("3.3")
@pytest.mark.parametrize("kid", ["stand-in-1", "unknown"])
def test_a_renewal_signed_with_a_foreign_key_ends_the_session(
    client: TestClient, world: World, kid: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200 and world.idp.exchanges
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    claims = world.idp.decode_unverified(session.access_token)
    foreign = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forged = jwt.encode(claims, foreign, algorithm="RS256", headers={"kid": kid})
    world.idp.renewal_change = {"access_token": forged}
    assert _renew(client).status_code == 303
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]


@pytest.mark.concept("3.3", "3.6")
def test_a_fresh_sign_in_with_a_new_session_at_the_provider_can_be_renewed(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    before = session.provider_sid
    r = client.get("/auth/step-up")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 302
    assert session.provider_sid not in (None, before)
    assert _renew(client).status_code == 200


@pytest.mark.concept("3.3")
@pytest.mark.parametrize("fault", ["no connection", "HTTP 503"])
def test_a_provider_that_does_not_answer_a_renewal_does_not_end_the_session(
    client: TestClient, world: World, fault: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert "gerade nicht erreichbar" not in client.get("/m/flow/notifications").text
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    signed_in, asked, flow = session.auth_time, len(world.net.seen), len(world.flow.seen)
    if fault == "no connection":
        world.net.down.add("idp.test")
    else:
        world.idp.refresh_status = 503
    page = _renew(client)
    assert page.status_code == 200
    # No module is asked without a token.
    assert [r for r in world.net.seen[asked:] if r.url.host == "idp.test"]
    assert len(world.flow.seen) == flow
    assert list(client.app.state.sessions.all()) == [session]  # type: ignore[attr-defined]
    world.net.down.discard("idp.test")
    world.idp.refresh_status = None
    # The next page has everything again, without a new sign-in.
    assert "gerade nicht erreichbar" not in client.get("/m/flow/notifications").text
    assert session.auth_time == signed_in


def test_a_page_waits_only_once_for_a_provider_that_hangs(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200
    asked = []

    async def hangs(_token: str) -> None:
        asked.append(1)
        await asyncio.sleep(0.2)
        raise ProviderUnavailableError("timeout")

    monkeypatch.setattr("app.auth.tokens.HANGS", 0.1)
    monkeypatch.setattr(client.app.state.oidc, "refresh", hangs)  # type: ignore[attr-defined]
    assert _renew(client).status_code == 200
    assert len(asked) == 1


@pytest.mark.concept("3.3")
def test_refused_refresh_ends_the_session(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.refresh.clear()
    # The cached access token still serves until it runs out; force that.
    app_sessions = client.app.state.sessions  # type: ignore[attr-defined]
    for s in app_sessions.all():
        s.access_expires_at = time.time() - 1
        s.module_tokens.clear()
    r = client.get("/")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")


# -- step-up ----------------------------------------------------------------------


@pytest.mark.concept("3.6")
def test_step_up_asks_the_provider_for_a_fresh_sign_in(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/auth/step-up", params={"next": "/m/flow/deputies"})
    assert r.status_code == 302
    q = query(r.headers["location"])
    assert q["prompt"] == "login" and q["max_age"] == "300"


@pytest.mark.concept("3.6")
def test_step_up_that_was_not_fresh_is_refused(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.ignore_prompt_login = True
    r = client.get("/auth/step-up", params={"next": "/m/flow/deputies"})
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 403


@pytest.mark.concept("3.6")
def test_step_up_by_another_person_is_refused(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/auth/step-up", params={"next": "/m/flow/deputies"})
    code, state = world.idp.authorize(r.headers["location"], "ben")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 403
    # Anna's session does not become Ben's.
    assert "Ben Muster" not in client.get("/").text


@pytest.mark.concept("3.6")
def test_step_up_needs_a_session(client: TestClient) -> None:
    r = client.get("/auth/step-up", params={"next": "/"})
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")


@pytest.mark.concept("3.6")
def test_step_up_needs_a_sign_in_after_it_was_asked_for(client: TestClient, world: World) -> None:
    """A provider that answers with an earlier sign-in (here: one made elsewhere after
    the area's session began, but before the step-up) does not confirm anything."""
    world.idp.clock_offset = -100
    sign_in(client, world.idp, "anna")
    for s in client.app.state.sessions.all():  # type: ignore[attr-defined]
        s.auth_time -= 1000
    world.idp.clock_offset = 0
    world.idp.ignore_prompt_login = True
    r = client.get("/auth/step-up", params={"next": "/m/flow/deputies"})
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 403


@pytest.mark.concept("3.6")
def test_a_fresh_step_up_is_taken(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/auth/step-up", params={"next": "/m/flow/deputies"})
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 302
    assert r.headers["location"] == "/m/flow/deputies"


# -- sign-ins in progress -----------------------------------------------------------


@pytest.mark.concept("3.6")
def test_the_area_keeps_no_state_of_sign_ins_in_progress(client: TestClient, world: World) -> None:
    """Started sign-ins cost the area no memory, so nobody can push out the sign-in of
    another person by starting many."""
    r = client.get("/auth/login")
    first_location = r.headers["location"]
    first_cookies = dict(client.cookies)
    for _ in range(300):
        # Without the context manager: the app's clients of the first test client stay.
        other = TestClient(client.app, base_url="https://me.test", follow_redirects=False)
        other.get("/auth/login")
    sessions = client.app.state.sessions  # type: ignore[attr-defined]
    assert not getattr(sessions, "_pending", {})
    client.cookies.clear()
    for name, value in first_cookies.items():
        client.cookies.set(name, value, domain="me.test", path="/auth")
    code, state = world.idp.authorize(first_location, "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 302


@pytest.mark.concept("3.3")
def test_the_sign_in_cookie_carries_no_readable_secret(client: TestClient, world: World) -> None:
    r = client.get("/auth/login")
    q = query(r.headers["location"])
    cookies = " ".join(r.headers.get_list("set-cookie"))
    assert q["state"] not in cookies
    assert q["nonce"] not in cookies
    assert "/m/" not in cookies


@pytest.mark.concept("3.3")
def test_two_sign_ins_in_one_browser_both_complete(client: TestClient, world: World) -> None:
    first = client.get("/auth/login", params={"next": "/data"}).headers["location"]
    second = client.get("/auth/login", params={"next": "/"}).headers["location"]
    code, state = world.idp.authorize(first, "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert (r.status_code, r.headers["location"]) == (302, "/data")
    code, state = world.idp.authorize(second, "anna")
    assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 302


@pytest.mark.concept("3.3")
def test_a_changed_sign_in_cookie_is_refused(client: TestClient, world: World) -> None:
    r = client.get("/auth/login")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    for cookie in list(client.cookies.jar):
        if cookie.name.startswith("papaia_me_login"):
            tail = "BBBB" if cookie.value.endswith("AAAA") else "AAAA"
            cookie.value = cookie.value[:-4] + tail
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 400


@pytest.mark.concept("3.3")
def test_a_sign_in_older_than_ten_minutes_is_refused(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = client.get("/auth/login")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 601)
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 400
