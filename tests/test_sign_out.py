"""Signing out: the address of the provider, and what the person is told (3.6, MF-03).

Nobody reads "signed out" while the session at the provider may go on. Checked against the
stand-in provider; the answers it gives are the ones of Keycloak 26.7."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.auth.oidc import CHECK_PAUSES, OIDCClient
from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, make_settings, query, sign_in
from standins.idp import PEOPLE

REALM = "/realms/papaia/protocol/openid-connect"
INSIDE, PUBLIC = "https://keycloak:8443", "https://id.example.test"
HERE = "/_kit/signed-out?only=here"


def _client(
    tmp_path: Path, answer: Callable[[httpx.Request], httpx.Response], **s: object
) -> OIDCClient:
    settings = make_settings(tmp_path, **{"issuer": PUBLIC + "/realms/papaia", **s})
    return OIDCClient(settings, httpx.AsyncClient(transport=httpx.MockTransport(answer)))


@pytest.mark.parametrize(
    ("settings", "address"),
    [
        (
            {
                "logout_url": "https://set.test/out",
                "internal_issuer": "https://in.test/realms/papaia",
            },
            "https://set.test/out",
        ),
        (
            {
                "internal_issuer": "https://in.test/realms/papaia",
                "token_url": f"{INSIDE}{REALM}/token",
            },
            f"https://in.test{REALM}/logout",
        ),
        ({"token_url": f"{INSIDE}{REALM}/token"}, f"{INSIDE}{REALM}/logout"),
        ({"token_url": f"{INSIDE}/auth{REALM}/token"}, f"{INSIDE}/auth{REALM}/logout"),
        # Another provider, or an address that only looks like it: nothing is guessed from it.
        ({"token_url": f"{INSIDE}/oauth2/token"}, f"{PUBLIC}{REALM}/logout"),
        ({"token_url": f"{INSIDE}{REALM}/token/"}, f"{PUBLIC}{REALM}/logout"),
        ({"token_url": f"{INSIDE}{REALM}/token?x=1"}, f"{PUBLIC}{REALM}/logout"),
        ({"token_url": f"{INSIDE}/x?y={REALM}/token"}, f"{PUBLIC}{REALM}/logout"),
        ({}, f"{PUBLIC}{REALM}/logout"),
    ],
)
def test_the_address_of_the_sign_out(
    tmp_path: Path, settings: dict[str, object], address: str
) -> None:
    client = _client(tmp_path, lambda r: httpx.Response(204), **settings)
    assert client.logout_endpoint == address


def _sign_out(client: TestClient) -> httpx.Response:
    r: httpx.Response = client.post("/auth/logout", data={"csrf_token": csrf(client)})
    return r


@pytest.mark.concept("3.6", "MF-03")
@pytest.mark.parametrize(
    "answer",
    [
        None,
        httpx.Response(400, json={"error": "invalid_grant"}),
        httpx.Response(400, json={"error": "invalid_client"}),
        httpx.Response(401),
        httpx.Response(302, headers={"location": "https://elsewhere.test"}),
        httpx.Response(503),
    ],
)
def test_without_the_word_of_the_provider_nobody_is_told_signed_out(
    client: TestClient,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answer: httpx.Response | None,
) -> None:
    sign_in(client, world.idp, "anna")
    oidc = client.app.state.oidc  # type: ignore[attr-defined]

    async def post(url: str, **_kw: object) -> httpx.Response:
        assert url == oidc.logout_endpoint
        if answer is None:
            raise httpx.ConnectError("no route")
        return answer

    token = csrf(client)
    monkeypatch.setattr(oidc, "http", SimpleNamespace(post=post))
    caplog.set_level("INFO")
    caplog.clear()
    r = client.post("/auth/logout", data={"csrf_token": token})
    assert (r.status_code, r.headers["location"]) == (303, HERE)
    # The area's own session has ended all the same.
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]
    (row,) = [x for x in audit_rows(caplog) if x.get("operation") == "logout"]
    assert (row["result"], row["error_code"]) == ("error", "provider_sign_out_failed")
    doc = BeautifulSoup(client.get(HERE).text, "html.parser")
    assert "Sie sind in papaia Me abgemeldet." in doc.text and "besteht vielleicht noch" in doc.text
    heading = doc.find("h1")
    assert heading is not None and heading.text.strip() == "Abmeldung nicht vollständig"
    button = doc.find("a", string="Dort auch abmelden")
    assert button is not None
    href = str(button["href"])
    assert href.startswith(f"http://idp.test{REALM}/logout?")
    # No token, and the address to come back to is the one every realm knows of the area.
    assert query(href) == {
        "client_id": "papaia-me",
        "post_logout_redirect_uri": "https://me.test/auth/callback",
        "state": "signed-out",
    }


@pytest.mark.concept("3.6", "MF-03")
def test_back_from_the_sign_out_at_the_provider(client: TestClient) -> None:
    r = client.get("/auth/callback?state=signed-out")
    assert (r.status_code, r.headers["location"]) == (303, "/_kit/signed-out")
    for other in ("state=signed-out&code=x", "state=signed-out&error=access_denied", "state=x"):
        assert client.get(f"/auth/callback?{other}").status_code == 400


@pytest.mark.concept("3.6", "MF-03")
def test_a_foreign_link_does_not_tell_a_signed_in_person_that_she_is_signed_out(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/auth/callback?state=signed-out")
    assert (r.status_code, r.headers["location"]) == (303, "/")
    assert client.get("/").status_code == 200


@pytest.mark.concept("3.6")
def test_a_sign_out_the_provider_confirmed(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    sign_in(client, world.idp, "anna")
    caplog.set_level("INFO")
    caplog.clear()
    assert _sign_out(client).headers["location"] == "/_kit/signed-out"
    assert world.idp.ended == [PEOPLE["anna"].sub]
    (row,) = [x for x in audit_rows(caplog) if x.get("operation") == "logout"]
    assert row["result"] == "allowed" and "error_code" not in row


@pytest.mark.concept("3.6")
def test_without_a_session_here_the_one_at_the_provider_is_not_known(client: TestClient) -> None:
    assert client.post("/auth/logout").headers["location"] == HERE


def test_without_a_known_sign_out_page_there_is_no_button(tmp_path: Path) -> None:
    other = _client(
        tmp_path, lambda r: httpx.Response(204), auth_url="https://login.other.test/authorize"
    )
    assert other.sign_out_page() is None


def _checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *answers: int
) -> tuple[int, list[float]]:
    """(requests, pauses) of the check after the start. The provider gives `answers` one after
    the other and then the last one again; 0 is no connection."""
    asked: list[httpx.Request] = []
    pauses: list[float] = []

    def answer(request: httpx.Request) -> httpx.Response:
        status = answers[min(len(asked), len(answers) - 1)]
        asked.append(request)
        if not status:
            raise httpx.ConnectError("no route")
        return httpx.Response(status)

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr("app.auth.oidc.asyncio.sleep", sleep)
    client = _client(tmp_path, answer, logout_url="https://user:geheim@in.test/out?key=geheim")
    asyncio.run(client.check_logout_endpoint())
    return len(asked), pauses


@pytest.mark.parametrize(
    ("answers", "asked"),
    [((200,), 1), ((400,), 1), ((405,), 1), ((0, 0, 200), 3), ((0, 503, 404, 405), 4)],
)
def test_a_provider_that_starts_later_than_the_area_gives_no_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    answers: tuple[int, ...],
    asked: int,
) -> None:
    assert _checked(tmp_path, monkeypatch, *answers)[0] == asked
    assert "sign-out address" not in caplog.text
    # Also when only the very last check is answered.
    last = (*[0] * len(CHECK_PAUSES), 200)
    assert _checked(tmp_path, monkeypatch, *last)[0] == len(CHECK_PAUSES) + 1
    assert "sign-out address" not in caplog.text


@pytest.mark.parametrize("status", [0, 404, 502])
def test_an_address_that_never_answers_gives_one_warning_without_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    asked, pauses = _checked(tmp_path, monkeypatch, status)
    assert asked == len(pauses) + 1
    assert pauses == sorted(set(pauses)) and 120 <= sum(pauses) <= 600
    warnings = [m for m in caplog.messages if "sign-out address" in m]
    assert len(warnings) == 1 and "host in.test" in warnings[0]
    assert "geheim" not in caplog.text


def test_the_check_neither_delays_the_start_nor_outlives_the_service(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """It still waits for the provider here, in a pause or in a request without an answer."""
    for hangs in (0.0, 30.0):
        world.net.down.add("idp.test")
        world.net.delay["idp.test"] = hangs
        began = time.monotonic()
        with TestClient(create_app(world.settings, transport=world.net), base_url=PUBLIC_URL) as c:
            assert c.get("/healthz").status_code == 200
        assert time.monotonic() - began < 2 + 3  # the first pause is 2 s, the request 5 s
    assert "sign-out address" not in caplog.text
    assert "never retrieved" not in caplog.text and "was destroyed" not in caplog.text
