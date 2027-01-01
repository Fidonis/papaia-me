"""Token exchange per module with exactly one audience and a check of the result.

Concept 3.3: the area's own token is never passed on; for every module it asks
for a token with exactly one audience and checks it before use. Checked
against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import asyncio
import logging

import httpx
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


# -- a password entry for another module in the same browser session ------------------------

ANNA = PEOPLE["anna"].sub
FLOW_PAGE = "/m/flow/notifications"


def forget_module_tokens(client: TestClient) -> None:
    """As when they ran out: the area's own token stays."""
    for session in client.app.state.sessions.all():  # type: ignore[attr-defined]
        session.module_tokens.clear()
    client.app.state.modules.keeper.forget(ANNA)  # type: ignore[attr-defined]


@pytest.mark.concept("3.3")
def test_a_password_entry_elsewhere_leaves_the_modules_reachable(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """The sign-in time of the provider session moves between two exchanges."""
    sign_in(client, world.idp, "anna")
    assert client.get(FLOW_PAGE).status_code == 200
    forget_module_tokens(client)
    world.idp.sign_in_elsewhere(ANNA)
    exchanges, refreshes = len(world.idp.exchanges), world.idp.refreshes
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="papaia.audit"):
        r = client.get(FLOW_PAGE)
    assert r.status_code == 200
    assert "gerade nicht erreichbar" not in r.text
    asked = [e["audience"] for e in world.idp.exchanges[exchanges:]]
    assert asked[:2] == ["flow", "flow"], "refused once, then with the renewed token"
    assert world.idp.refreshes == refreshes + 1
    assert not [row for row in audit_rows(caplog) if row["event"] == "exchange_rejected"]
    # The module sees the time of the last password entry.
    grant = next(iter(world.idp.refresh.values()))
    token = [q for q in world.net.seen if q.url.host == "flow-api"][-1].headers["authorization"]
    assert jwt.decode(token[7:], options={"verify_signature": False})["auth_time"] == (
        grant.auth_time
    )


@pytest.mark.concept("3.3")
def test_requests_side_by_side_renew_the_token_once(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    keeper: TokenKeeper = client.app.state.modules.keeper  # type: ignore[attr-defined]
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    world.idp.sign_in_elsewhere(ANNA)
    refreshes = world.idp.refreshes

    async def both() -> list[str]:
        return await asyncio.gather(
            *(keeper.module_token(session, audience) for audience in ("flow", "assist-api"))
        )

    assert client.portal is not None
    assert all(client.portal.call(both))
    assert world.idp.refreshes == refreshes + 1


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(
    ("mode", "asked", "renewed"),
    [("other_auth_time", 2, 1), ("other_sid", 1, 0), ("wrong_sub", 1, 0), ("refuse", 1, 0)],
)
def test_the_exchange_is_repeated_once_and_for_the_sign_in_time_alone(  # noqa: PLR0917
    client: TestClient,
    world: World,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    asked: int,
    renewed: int,
) -> None:
    sign_in(client, world.idp, "anna")
    keeper: TokenKeeper = client.app.state.modules.keeper  # type: ignore[attr-defined]
    (session,) = client.app.state.sessions.all()  # type: ignore[attr-defined]
    world.idp.exchange_mode = mode
    exchanges, refreshes = len(world.idp.exchanges), world.idp.refreshes
    assert client.portal is not None
    caplog.clear()
    with (
        caplog.at_level(logging.INFO, logger="papaia.audit"),
        pytest.raises(ModuleTokenError),
    ):
        client.portal.call(keeper.module_token, session, "flow")
    assert len(world.idp.exchanges) - exchanges == asked
    assert world.idp.refreshes - refreshes == renewed
    rows = [row for row in audit_rows(caplog) if row["event"] == "exchange_rejected"]
    assert len(rows) == 1, "one row for one refused token"


@pytest.mark.concept("3.3")
def test_a_session_somebody_took_over_is_not_renewed_into_a_token(
    client: TestClient, world: World
) -> None:
    """ME-34-A2 holds on this way too: the renewal finds the other identity."""
    sign_in(client, world.idp, "anna")
    forget_module_tokens(client)
    world.idp.sign_in_elsewhere(ANNA, act={"sub": PEOPLE["ben"].sub})
    asked = len(world.flow.seen)
    r = client.get(FLOW_PAGE, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]
    assert len(world.flow.seen) == asked


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(("status", "stays"), [(None, True), (503, True), (400, False)])
def test_only_a_refusal_ends_the_session_when_the_renewal_fails(  # noqa: PLR0917
    client: TestClient,
    world: World,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    status: int | None,
    stays: bool,
) -> None:
    """The area's own token is still valid here, so a provider that cannot be reached (None)
    or has a fault costs the module, not the sign-in."""
    sign_in(client, world.idp, "anna")
    forget_module_tokens(client)
    world.idp.sign_in_elsewhere(ANNA)
    keeper: TokenKeeper = client.app.state.modules.keeper  # type: ignore[attr-defined]
    with monkeypatch.context() as broken:
        world.idp.refresh_status = status
        if status is None:

            async def unreachable(*_args: object, **_more: object) -> httpx.Response:
                raise httpx.ConnectError("down")

            broken.setattr(keeper.oidc.http, "post", unreachable)
        caplog.clear()
        with caplog.at_level(logging.INFO, logger="papaia.audit"):
            r = client.get(FLOW_PAGE)
    sessions = list(client.app.state.sessions.all())  # type: ignore[attr-defined]
    if not stays:
        assert (r.status_code, sessions) == (303, [])
        return
    assert r.status_code == 200
    assert "gerade nicht erreichbar" in r.text
    assert len(sessions) == 1
    reasons = [
        row["error_code"] for row in audit_rows(caplog) if row["event"] == "exchange_rejected"
    ]
    assert reasons and set(reasons) == {"auth_time_not_preserved"}
    # The provider is back, and so is the module.
    world.idp.refresh_status = None
    assert "gerade nicht erreichbar" not in client.get(FLOW_PAGE).text
