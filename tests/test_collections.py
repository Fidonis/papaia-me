"""Collections: records with a life cycle (create, end, renew) instead of key-value.

Concept 3.1 (`kind: collection`) and 3.2 (items routes). Stand-in module only.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from conftest import World, csrf, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


def in_days(n: int) -> str:
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


@pytest.mark.concept("3.1")
def test_empty_collection_offers_a_create_form(anna: TestClient) -> None:
    page = anna.get("/m/flow/deputies").text
    assert "Keine Einträge" in page
    assert 'action="/m/flow/deputies/items"' in page
    # person is a choice from the list the module offers, never free text
    assert '<select id="deputies--delegate"' in page
    assert '<option value="p-ben"' in page
    assert 'type="date"' in page


@pytest.mark.concept("3.2")
def test_create_posts_the_values_of_the_new_item(anna: TestClient, world: World) -> None:
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(
        "/m/flow/deputies/items",
        data={
            "csrf_token": token,
            "deputies.delegate": "p-cem",
            "deputies.folder": "sales",
            "deputies.until": in_days(14),
        },
    )
    assert r.status_code == 303
    post = [s for s in world.flow.seen if s.method == "POST"][-1]
    assert post.path == "/api/v1/me/settings/deputies/items"
    assert json.loads(post.body) == {
        "values": {"delegate": "p-cem", "folder": "sales", "until": in_days(14)}
    }
    page = anna.get("/m/flow/deputies").text
    assert "Cem Yilmaz" in page and "Vertrieb" in page


@pytest.mark.concept("3.2")
def test_end_and_renew_call_the_item_operations(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "values": {"delegate": "p-ben", "folder": "all", "until": in_days(5)},
        }
    ]
    page = anna.get("/m/flow/deputies").text
    assert 'action="/m/flow/deputies/items/i1/end"' in page
    assert 'action="/m/flow/deputies/items/i1/renew"' in page
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(
        "/m/flow/deputies/items/i1/renew", data={"csrf_token": token, "deputies.until": in_days(30)}
    )
    assert r.status_code == 303
    assert world.flow.items[(ANNA, "deputies")][0]["values"]["until"] == in_days(30)
    r = anna.post("/m/flow/deputies/items/i1/end", data={"csrf_token": token})
    assert r.status_code == 303
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "ended"
    assert "Beendet" in anna.get("/m/flow/deputies").text


@pytest.mark.concept("3.2")
def test_undeclared_operation_is_refused_by_the_area(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "values": {"delegate": "p-ben"}}
    ]
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post("/m/flow/deputies/items/i1/delete", data={"csrf_token": token})
    assert r.status_code == 404
    assert not [s for s in world.flow.seen if s.path.endswith("/delete")]


@pytest.mark.concept("3.2")
@pytest.mark.parametrize("item_id", ["..", "a/b", "x" * 200, "%2e%2e"])
def test_item_ids_cannot_leave_the_items_route(
    anna: TestClient, world: World, item_id: str
) -> None:
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(f"/m/flow/deputies/items/{item_id}/end", data={"csrf_token": token})
    assert r.status_code == 404
    assert not [s for s in world.flow.seen if s.method == "POST"]


@pytest.mark.concept("3.1")
def test_item_ids_from_the_module_must_be_plain(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "../../admin", "state": "active", "values": {"delegate": "p-ben"}},
        {"id": "i2", "state": "active", "values": {"delegate": "p-cem"}},
    ]
    page = anna.get("/m/flow/deputies").text
    assert "../../admin" not in page
    assert 'action="/m/flow/deputies/items/i2/end"' in page
