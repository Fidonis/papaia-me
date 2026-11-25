"""Token exchange per module with exactly one audience and a check of the result.

Concept 3.3: the area's own token is never passed on; for every module it asks
for a token with exactly one audience and checks it before use. Checked
against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import asyncio
import logging

import jwt
import pytest
from fastapi.testclient import TestClient
from papaia_kit.audit.outbox import prepare_row

from app.auth.oidc import ModuleTokenError
from app.auth.tokens import TokenKeeper
from conftest import World, audit_rows, sign_in
from standins.idp import CLIENT_ID, CLIENT_SECRET, PEOPLE
from token_checks import assert_no_jwt_in_text


def bearer_audiences(world: World) -> dict[str, set[str]]:
    """Which audience each module's received tokens carried."""
    out: dict[str, set[str]] = {}
    for host in ("flow-api", "assist-api", "files-api", "docs-api", "prefs"):
        out[host] = set()
    for req in world.net.seen:
        auth = req.headers.get("authorization", "")
        if req.url.host == "idp.test" or not auth:
            continue
        payload = jwt.decode(auth[7:], options={"verify_signature": False})
        aud = payload["aud"]
        out[req.url.host].update([aud] if isinstance(aud, str) else aud)
    return out


@pytest.mark.concept("3.3")
def test_each_module_gets_a_token_with_exactly_its_own_audience(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/").status_code == 200
    assert bearer_audiences(world) == {
        "flow-api": {"flow"},
        "assist-api": {"assist-api"},
        "files-api": {"papaia-files"},
        "docs-api": {"papaia-docs"},  # attempted; the module is down
        # The overview asks `prefs` whether the welcome was seen (MF-06).
        "prefs": {"papaia-prefs"},
    }
    # Every exchange asked for exactly one audience, with its scope (contract 2).
    assert {e["audience"] for e in world.idp.exchanges} == {
        "flow",
        "assist-api",
        "papaia-files",
        "papaia-docs",
        "papaia-prefs",
    }
    assert all(e["scope"] == "aud-" + e["audience"] for e in world.idp.exchanges)


@pytest.mark.concept("3.3")
def test_the_sign_in_token_of_the_area_never_reaches_a_module(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    for req in world.net.seen:
        auth = req.headers.get("authorization", "")
        if req.url.host != "idp.test" and auth:
            payload = jwt.decode(auth[7:], options={"verify_signature": False})
            assert payload["aud"] != CLIENT_ID


@pytest.mark.concept("3.3")
def test_exchanged_tokens_are_reused_while_valid(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    first = len(world.idp.exchanges)
    client.get("/")
    client.get("/m/flow/notifications")
    # docs is down and has no reusable answer; the other three are cached.
    assert len(world.idp.exchanges) - first <= 2


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(
    "mode",
    [
        "two_audiences",
        "account_audience",
        "long_lifetime",
        "wrong_azp",
        "wrong_sub",
        "wrong_issuer",
        "bad_signature",
        "other_sid",
        "with_refresh_token",
        "unknown_member",
    ],
)
def test_an_issued_token_that_fails_the_check_is_never_used(
    client: TestClient, world: World, mode: str
) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.exchange_mode = mode
    r = client.get("/")
    assert r.status_code == 200
    # No module received any token at all.
    module_calls = [q for q in world.net.seen if q.url.host != "idp.test"]
    assert all("authorization" not in q.headers for q in module_calls)
    assert world.flow.seen == [] and world.assist.seen == []
    assert "gerade nicht erreichbar" in r.text


@pytest.mark.concept("3.3")
def test_refused_exchange_shows_the_module_as_unavailable(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.exchange_mode = "refuse"
    r = client.get("/")
    assert r.status_code == 200
    assert world.flow.seen == []
    assert "gerade nicht erreichbar" in r.text


# -- the shared exchange of the platform (ME-30, MF-42) -----------------------------------


@pytest.mark.concept("3.3")
def test_the_exchange_goes_through_the_shared_client_with_a_correlation_id(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    assert world.idp.exchanges
    # The kit's client authenticates with client_secret_basic and names the call.
    assert {e["auth"] for e in world.idp.exchanges} == {"basic"}
    assert all(e["correlation_id"] for e in world.idp.exchanges)


@pytest.mark.concept("3.3")
def test_each_issued_token_has_one_audience_lives_at_most_300_s_and_names_me(
    client: TestClient, world: World
) -> None:
    """ME-30-A1 against the stand-in: one audience, at most 300 s, `azp` papaia-me."""
    sign_in(client, world.idp, "anna")
    client.get("/")
    tokens = [
        q.headers["authorization"][7:]
        for q in world.net.seen
        if q.url.host != "idp.test" and "authorization" in q.headers
    ]
    assert tokens
    for raw in tokens:
        claims = jwt.decode(raw, options={"verify_signature": False})
        assert isinstance(claims["aud"], str)
        assert claims["exp"] - claims["iat"] <= 300
        assert claims["azp"] == CLIENT_ID
        assert claims["sub"] == PEOPLE["anna"].sub


@pytest.mark.concept("3.3")
@pytest.mark.parametrize("audience", [["flow", "assist-api"], "flow assist-api", "files"])
def test_two_audiences_or_an_unregistered_one_are_refused_before_any_request(
    client: TestClient, world: World, audience: object
) -> None:
    """ME-30-A2: Me never asks for two audiences in one exchange."""
    sign_in(client, world.idp, "anna")
    app = client.app
    sessions = app.state.sessions  # type: ignore[attr-defined]
    session = next(iter(sessions.all()))
    keeper: TokenKeeper = app.state.modules.keeper  # type: ignore[attr-defined]
    before = len(world.idp.exchanges)
    with pytest.raises(ModuleTokenError):
        asyncio.run(keeper.module_token(session, audience))  # type: ignore[arg-type]
    assert len(world.idp.exchanges) == before


@pytest.mark.concept("3.3")
def test_the_realm_stand_in_refuses_a_request_with_two_audiences(world: World) -> None:
    """The second line of ME-30-A2: the realm itself refuses two `aud-*` scopes."""
    http = TestClient(world.idp.app(), base_url="http://idp.test")
    r = http.post(
        "/realms/papaia/protocol/openid-connect/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "subject_token": "x",
            "audience": ["flow", "assist-api"],
            "scope": "aud-flow aud-assist-api",
        },
    )
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_request"


@pytest.mark.concept("3.3")
def test_a_refused_exchange_is_audited_without_a_token(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.exchange_mode = "refuse"
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        client.get("/")
    rows = audit_rows(caplog)
    refused = [r for r in rows if r["event"] == "exchange_rejected"]
    assert refused and all(r["result"] == "denied" for r in refused)
    for row in refused:
        prepare_row(row, 1)
        assert row["sub"] == PEOPLE["anna"].sub
    assert world.idp.issued
    assert_no_jwt_in_text(caplog.text, issued=world.idp.issued)
