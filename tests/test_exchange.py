"""Token exchange per module with exactly one audience and a check of the result.

Concept 3.3: the area's own token is never passed on; for every module it asks
for a token with exactly one audience and checks it before use. Checked
against the stand-in identity provider, not on a live system.
"""

from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from conftest import World, sign_in
from standins.idp import CLIENT_ID


def bearer_audiences(world: World) -> dict[str, set[str]]:
    """Which audience each module's received tokens carried."""
    out: dict[str, set[str]] = {}
    for host in ("flow-api", "assist-api", "files-api", "docs-api"):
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
        "files-api": {"files"},
        "docs-api": {"docs"},  # attempted; the module is down
    }
    # Every exchange asked for exactly one audience, with its scope (contract 2).
    assert {e["audience"] for e in world.idp.exchanges} == {"flow", "assist-api", "files", "docs"}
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
    assert "derzeit nicht erreichbar" in r.text


@pytest.mark.concept("3.3")
def test_refused_exchange_shows_the_module_as_unavailable(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.idp.exchange_mode = "refuse"
    r = client.get("/")
    assert r.status_code == 200
    assert world.flow.seen == []
    assert "derzeit nicht erreichbar" in r.text
