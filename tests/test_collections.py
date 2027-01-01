"""Collections: records with a life cycle (create, end, renew) instead of key-value.

Concept 3.1 (`kind: collection`) and 3.2 (items routes). Stand-in module only.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Iterator

import pytest
import yaml
from fastapi.testclient import TestClient
from test_contract_v2 import _probe_pages
from test_fresh_login import age, fresh_sign_in

from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, hidden, sign_in
from standins.idp import PEOPLE
from standins.module import StandInModule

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


# What no header can carry, or what is no version at all (RFC 9110).
NO_VERSION = ["", "é", '"é"', "abc", '"a b"', '"a"b"', '"a"\n', '"a"\r\nX: y', f'"{"a" * 251}"']


@pytest.mark.concept("3.2")
@pytest.mark.parametrize("version", NO_VERSION)
def test_a_step_with_what_is_no_version_never_reaches_the_module(
    anna: TestClient, world: World, version: str
) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}}
    ]
    form = {"csrf_token": csrf(anna, "/m/flow/deputies"), "_etag": version}
    assert anna.post(END, data={**form, **CONFIRMED}).status_code == 409
    assert not [s for s in world.flow.seen if s.method == "POST"]


@pytest.mark.concept("3.2")
@pytest.mark.parametrize("version", NO_VERSION)
def test_settings_are_saved_with_the_modules_version_where_the_form_has_none(
    anna: TestClient, world: World, version: str
) -> None:
    form = {"csrf_token": csrf(anna, "/m/flow/notifications"), "_etag": version}
    current = world.flow.etag(ANNA, "notifications")
    r = anna.post("/m/flow/notifications", data={**form, "notifications.channels": "mail"})
    assert r.status_code == 303
    (put,) = [s for s in world.flow.seen if s.method == "PUT"]
    assert put.headers["if-match"] == current


@pytest.mark.concept("3.2")
def test_an_entry_whose_version_is_none_is_sent_without_one(
    anna: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The form's word does not replace it: the module refuses a step without a version."""
    world.flow.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": in_days(5)}}
    ]
    monkeypatch.setattr(StandInModule, "item_etag", lambda *_: "ohne Anführung é")
    form = {"csrf_token": csrf(anna, "/m/flow/deputies"), "_etag": '"from-the-form"'}
    assert anna.post(END, data={**form, **CONFIRMED}).status_code != 303
    (post,) = [s for s in world.flow.seen if s.method == "POST"]
    assert "if-match" not in post.headers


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


# -- a collection of version 2 whose fields and entries differ (contract "Collections") ------

DEVICES = "/m/papaia-probe/devices"


def _title(text: str) -> dict[str, str]:
    return {"de": text, "en": text}


def _devices(world: World, *, sensitive: bool = False) -> StandInModule:
    """A module with read-only fields, no date, and operations named per entry."""
    probe_api = _probe_pages(world)
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"][-1]["groups"] = [
        {
            "id": "devices",
            "kind": "collection",
            "title": _title("Geräte"),
            "data_class": "personal",
            "sensitive": sensitive,
            "item": {
                "fields": [
                    {"key": "label", "type": "text", "max_length": 80, "title": _title("Name")},
                    {
                        "key": "status",
                        "type": "choice",
                        "editable": False,
                        "options": [{"value": "waiting", "title": _title("Wartet")}],
                        "title": _title("Stand"),
                    },
                    {
                        "key": "note",
                        "type": "text",
                        "max_length": 80,
                        "editable": False,
                        "title": _title("Hinweis"),
                    },
                    {"key": "contact", "type": "person", "editable": False, "title": _title("An")},
                ]
            },
            "operations": ["create", "renew", "end", "delete"],
        }
    ]
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    probe_api.groups, probe_api.collections = {"devices": {}}, {"devices"}
    probe_api.sensitive = {"devices"} if sensitive else set()
    return probe_api


@pytest.fixture
def probe(world: World) -> StandInModule:
    return _devices(world)


@pytest.fixture
def owner(world: World, probe: StandInModule) -> Iterator[TestClient]:
    with TestClient(
        create_app(world.settings, transport=world.net),
        base_url=PUBLIC_URL,
        follow_redirects=False,
    ) as client:
        sign_in(client, world.idp, "anna")
        yield client


@pytest.mark.concept("MF-41")
def test_a_form_never_asks_for_a_field_that_is_not_editable(
    owner: TestClient, probe: StandInModule
) -> None:
    page = owner.get(DEVICES).text
    form = page[page.index(f'action="{DEVICES}/items"') :]
    assert 'name="devices.label"' in form
    for key in ("status", "note", "contact"):
        assert f"devices.{key}" not in form
    data = {"csrf_token": hidden(page, "csrf_token"), "devices.label": "Mein Gerät"}
    # A value for one of them, sent by hand, is neither asked for nor passed on.
    r = owner.post(f"{DEVICES}/items", data={**data, "devices.status": "waiting"})
    assert r.status_code == 303
    (post,) = [s for s in probe.seen if s.method == "POST"]
    assert json.loads(post.body) == {"label": "Mein Gerät"}


@pytest.mark.concept("MF-41")
def test_an_entry_offers_what_the_module_names_for_it(
    owner: TestClient, probe: StandInModule
) -> None:
    probe.items[(ANNA, "devices")] = [
        {
            "id": "a",
            "state": "active",
            "fields": {"label": "Eins", "status": "waiting"},
            "operations": ["renew", "delete"],
        },
        {
            "id": "b",
            "state": "ended",
            "fields": {"label": "Zwei", "note": "Nicht rechtzeitig"},
            "operations": ["delete"],
        },
        {"id": "c", "state": "ended", "fields": {"label": "Drei"}, "operations": []},
    ]
    page = owner.get(DEVICES).text
    assert "Wartet" in page and "Nicht rechtzeitig" in page
    offered = re.findall(rf'action="{DEVICES}/items/([a-c]/[a-z]+)"', page)
    assert sorted(offered) == ["a/delete", "a/renew", "b/delete"]
    # Renewing needs no date, and an ended entry can be removed.
    r = owner.post(f"{DEVICES}/items/a/renew", data=seen(owner, DEVICES))
    assert r.status_code == 303
    (post,) = [s for s in probe.seen if s.method == "POST"]
    assert (post.path, json.loads(post.body)) == ("/api/me/devices/items/a/renew", {})
    assert owner.get(f"{DEVICES}/items/b/delete").status_code == 200
    token = {"csrf_token": csrf(owner, DEVICES)}
    for refused in ("b/renew", "c/delete", "a/end"):
        assert owner.post(f"{DEVICES}/items/{refused}", data=token).status_code == 404, refused


@pytest.mark.concept("3.6")
def test_a_sensitive_collection_asks_for_the_sign_in_before_the_form(world: World) -> None:
    probe = _devices(world, sensitive=True)
    probe.items[(ANNA, "devices")] = [
        {"id": "a", "state": "active", "fields": {"label": "Eins"}, "operations": ["renew"]}
    ]
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        assert 'name="devices.label"' in client.get(DEVICES).text
        age(client, 3600)
        page = client.get(DEVICES).text
        assert 'name="devices.label"' not in page
        assert 'href="/auth/step-up?next=%2Fm%2Fpapaia-probe%2Fdevices"' in page
        # A step on an entry: the module asks, and nothing of it is kept or sent by itself.
        probe.step_up_window = 0
        r = client.post(f"{DEVICES}/items/a/renew", data=seen(client, DEVICES))
        assert r.headers["location"] == "/auth/step-up?next=%2Fm%2Fpapaia-probe%2Fdevices"
        writes = [s for s in probe.seen if s.method == "POST"]
        back = fresh_sign_in(client, world, r.headers["location"]).headers["location"]
        page = client.get(back).text
        assert "Bitte wählen Sie den Schritt noch einmal." in page
        assert 'name="devices.label" value=""' in page
        assert [s for s in probe.seen if s.method == "POST"] == writes
        # The notice stands there once.
        assert "Bitte wählen Sie den Schritt" not in client.get(DEVICES).text


# -- a group the module leaves out for this person (contract, "Read all groups") -------------


@pytest.mark.concept("MF-08")
def test_a_collection_left_out_of_the_answer_is_shown_nowhere(
    owner: TestClient, probe: StandInModule, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="app.core.modules")
    assert DEVICES in owner.get("/").text
    probe.left_out = {"devices"}
    asked = len(probe.seen)
    home = owner.get("/").text
    assert DEVICES not in home and "Geräte" not in home
    # No other group is left, so the module has no empty tile either.
    assert "papaia-probe" not in home
    assert not [s for s in probe.seen[asked:] if s.path.endswith("/items")]
    assert owner.get(DEVICES).status_code == 404
    assert owner.post(f"{DEVICES}/items", data={"csrf_token": csrf(owner)}).status_code == 404
    assert DEVICES not in owner.get("/search?q=Ger").text
    # The operator can still find a module that forgets a group.
    lines = [r.getMessage() for r in caplog.records if "left_out" in r.getMessage()]
    assert lines and set(lines) == {"me.group_left_out module papaia-probe group devices"}
    # Meant for her again, it is back.
    probe.left_out = set()
    assert DEVICES in owner.get("/").text and owner.get(DEVICES).status_code == 200


@pytest.mark.concept("MF-08")
def test_a_settings_group_left_out_of_the_answer_leaves_the_others_alone(
    anna: TestClient, world: World
) -> None:
    world.flow.left_out = {"notifications"}
    home = anna.get("/").text
    assert "/m/flow/notifications" not in home and "/m/flow/deputies" in home
    assert anna.get("/m/flow/notifications").status_code == 404
    assert anna.get("/m/flow/deputies").status_code == 200
    # Version 1 does not ask a module to name its collections in this answer.
    world.flow.left_out = {"notifications", "deputies"}
    assert anna.get("/m/flow/deputies").status_code == 200
    # A module that does not answer hides nothing.
    world.net.down.add("flow-api")
    assert "/m/flow/deputies" in anna.get("/").text
