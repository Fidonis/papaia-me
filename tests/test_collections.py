"""Collections: records with a life cycle (create, end, renew) instead of key-value.

Concept 3.1 (`kind: collection`) and 3.2 (items routes). Stand-in module only.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient

from conftest import World, csrf, hidden, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
# Ending is final: the dialog's form adds this field (MF-10, ui/write-actions.yaml).
CONFIRMED = {"_confirmed": "yes"}


END = "/m/flow/deputies/items/i1/end"


def seen(client: TestClient, path: str) -> dict[str, str]:
    """What a form of the page at `path` carries: the session's token and the entry's version."""
    page = client.get(path).text
    return {"csrf_token": hidden(page, "csrf_token"), "_etag": hidden(page, "_etag")}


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
    # A person is searched in the module and picked, never typed in (tests/test_persons.py).
    assert 'name="deputies.delegate.q"' in page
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
    # The plain fields object, as the connected modules take it.
    assert json.loads(post.body) == {"delegate": "p-cem", "folder": "sales", "until": in_days(14)}
    assert post.headers["idempotency-key"]
    page = anna.get("/m/flow/deputies").text
    assert "Cem Yilmaz" in page and "Vertrieb" in page


@pytest.mark.concept("3.2")
def test_end_and_renew_call_the_item_operations(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": in_days(5)},
        }
    ]
    page = anna.get("/m/flow/deputies").text
    assert 'action="/m/flow/deputies/items/i1/end"' in page
    assert 'action="/m/flow/deputies/items/i1/renew"' in page
    r = anna.post(
        "/m/flow/deputies/items/i1/renew",
        data={**seen(anna, "/m/flow/deputies"), "deputies.until": in_days(30)},
    )
    assert r.status_code == 303
    assert world.flow.items[(ANNA, "deputies")][0]["fields"]["until"] == in_days(30)
    r = anna.post(END, data={**seen(anna, END), **CONFIRMED})
    assert r.status_code == 303
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "ended"
    # An ended entry offers no operation any more.
    assert 'action="/m/flow/deputies/items/i1/end"' not in anna.get("/m/flow/deputies").text


@pytest.mark.concept("3.2")
def test_items_in_the_contract_shape(anna: TestClient, world: World) -> None:
    """Group answer with `count` only, items from the items route, persons as
    {id, display}, item tags as If-Match, states and allowed operations."""
    world.flow.style = "contract"
    world.flow.people = {"p-ben": "Ben Muster"}
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}},
        {
            "id": "i2",
            "state": "expired",
            "fields": {"delegate": "p-ben", "until": in_days(1)},
            "operations": [],
        },
    ]
    page = anna.get("/m/flow/deputies").text
    assert any(s.path.endswith("/deputies/items") for s in world.flow.seen if s.method == "GET")
    assert "Ben Muster" in page and "Abgelaufen" in page
    assert 'action="/m/flow/deputies/items/i2/end"' not in page
    token = csrf(anna, "/m/flow/deputies")
    tag = world.flow.item_etag(world.flow.items[(ANNA, "deputies")][0])
    r = anna.post(END, data={**seen(anna, END), **CONFIRMED})
    assert r.status_code == 303
    end = [s for s in world.flow.seen if s.method == "POST"][-1]
    assert end.headers["if-match"] == tag
    # An operation that does not fit the item's state is refused by the area.
    r = anna.post("/m/flow/deputies/items/i2/end", data={"csrf_token": token})
    assert r.status_code == 404


@pytest.mark.concept("3.2")
def test_an_operation_that_no_longer_fits_says_so(anna: TestClient, world: World) -> None:
    world.flow.style = "contract"
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}}
    ]
    world.flow.not_now.add("i1")
    r = anna.post(END, data={**seen(anna, END), **CONFIRMED})
    assert r.status_code == 409
    assert "Schon beendet." in r.text


@pytest.mark.concept("3.2")
@pytest.mark.parametrize("operation", ["end", "renew"])
def test_an_entry_that_changed_after_it_was_shown_is_left_alone(
    anna: TestClient, world: World, operation: str
) -> None:
    """The person confirms what the page showed her, not what the entry says by now."""
    item = {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}}
    world.flow.items[(ANNA, "deputies")] = [item]
    form = seen(anna, END if operation == "end" else "/m/flow/deputies")
    item["fields"] = {"delegate": "p-cem", "until": in_days(5)}  # somewhere else
    data = {**form, **CONFIRMED, "deputies.until": in_days(30)}
    r = anna.post(f"/m/flow/deputies/items/i1/{operation}", data=data)
    assert r.status_code == 409
    assert "inzwischen" in r.text and "Cem Yilmaz" in r.text
    assert (item["state"], item["fields"]) == (
        "active",
        {"delegate": "p-cem", "until": in_days(5)},
    )
    # The page shown again carries the current version.
    assert hidden(r.text, "_etag") == world.flow.item_etag(item)


@pytest.mark.concept("3.2")
def test_a_form_without_the_entrys_version_does_nothing(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}}
    ]
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(END, data={"csrf_token": token, **CONFIRMED})
    assert r.status_code == 409
    assert not [s for s in world.flow.seen if s.method == "POST"]


@pytest.mark.concept("3.2")
def test_undeclared_operation_is_refused_by_the_area(anna: TestClient, world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben"}}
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
        {"id": "../../admin", "state": "active", "fields": {"delegate": "p-ben"}},
        {"id": "i2", "state": "active", "fields": {"delegate": "p-cem"}},
    ]
    page = anna.get("/m/flow/deputies").text
    assert "../../admin" not in page
    assert 'action="/m/flow/deputies/items/i2/end"' in page
