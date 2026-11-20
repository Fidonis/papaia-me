"""Sign-in, server-side session, sign-out and step-up (concept 3.3, 3.6).

Checked against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from conftest import World, csrf, query, sign_in
from standins.idp import CLIENT_ID, PEOPLE


@pytest.mark.concept("3.3")
def test_unauthenticated_page_redirects_to_sign_in(client: TestClient) -> None:
    r = client.get("/m/flow/notifications")
    assert r.status_code == 303
    assert r.headers["location"] == "/auth/login?next=/m/flow/notifications"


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
    # 32 random bytes, nothing that decodes to a token or claims.
    assert len(value) == 43 and "." not in value
    page = client.get("/").text
    for token in world.idp.refresh:
        assert token not in page and token not in value
    assert "eyJ" not in page  # no JWT anywhere in the page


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
    assert q["prompt"] == "login" and q["max_age"] == "0"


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
