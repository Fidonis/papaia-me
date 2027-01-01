"""Page states, write pattern and undo (MF-08, MF-09, MF-10, MF-21, MF-45).

ME-43 (partial operation), PLT-72 (confirm and take back), PLT-76 (patterns 3
to 5 and 8), PLT-73 (missing, stopped or forbidden target). Stand-in modules
only: `flow` and `assist` answer, `docs` is down, `files` answers 403.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from papaia_kit.ui.messages import UNDO_WINDOW_S
from papaia_kit.ui.patterns import check_example, load_patterns, parse_example
from test_contract_v2 import _probe_pages

from app.core import actions
from app.main import create_app
from app.routers import (
    auth,
    connections,
    data,
    delegations,
    documents,
    groups,
    kit,
    memory,
    notifications,
    pages,
    platform_memory,
    platform_memory_shared,
    reminders,
    welcome,
)
from conftest import PUBLIC_URL, World, csrf, hidden, sign_in, stamps
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
ROOT = Path(__file__).parents[1]
CID = re.compile(r"Kennung: <code>([0-9a-f-]{36})</code>")
NOTIFY = {
    "notifications.channels.order": ["mail", "chat", "webhook"],
    "notifications.channels": ["mail", "chat"],
    "notifications.quiet_hours": "on",
    "notifications.digest": "daily",
}


def in_days(n: int) -> str:
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


def save(client: TestClient, path: str, data: dict[str, Any]) -> Any:
    return client.post(path, data={**stamps(client, path), "_action": "save", **data})


def pattern_state(pattern: str, state: str) -> Any:
    found = next(p for p in load_patterns() if p.id == pattern)
    return found.states[state]


def visible(page: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page)))


def fragment(page: str, marker: str) -> Any:
    """The element of `page` that carries `marker`, as a kit example section."""
    start = page.rindex("<", 0, page.index(marker))
    tag = page[start + 1 : page.index(" ", start)]
    depth, pos = 0, start
    opener, closer = re.compile(rf"<{tag}[\s>]"), f"</{tag}>"
    while True:
        nxt_open = opener.search(page, pos + 1)
        nxt_close = page.index(closer, pos + 1)
        if nxt_open is not None and nxt_open.start() < nxt_close:
            depth += 1
            pos = nxt_open.start()
            continue
        if depth == 0:
            end = nxt_close + len(closer)
            break
        depth -= 1
        pos = nxt_close
    section = f'<section data-pk-example="x">{page[start:end]}</section>'
    return parse_example(section)["x"]


# -- partial operation (ME-43, MF-45) ---------------------------------------------------


@pytest.mark.concept("ME-43-A1", "MF-45")
def test_module_down_page_shows_partial_state_others_work(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.set(ANNA, "assistant", {**world.assist.get(ANNA, "assistant"), "name": "Zora"})
    world.net.delay["assist-api"] = 10.0  # a module that hangs, next to one that is down
    started = time.monotonic()
    page = visible(client.get("/").text)
    assert time.monotonic() - started < 5  # noqa: PLR2004
    for name in ("Dokumente", "Assistant"):
        # The kit's card says the module is not reachable, its body what that means.
        assert f"{name} ist gerade nicht erreichbar." in page
    assert page.count("Es werden keine Werte angezeigt.") == 2  # noqa: PLR2004
    assert "Zora" not in page
    assert "Benachrichtigungen" in page and "Einzeln" in page
    del world.net.delay["assist-api"]

    group = client.get("/m/docs/inbox").text
    assert "Dokumente ist gerade nicht erreichbar." in visible(group)
    assert "<fieldset disabled" in group
    r = client.post(
        "/m/docs/inbox",
        data={"csrf_token": csrf(client, "/m/docs/inbox"), "_action": "save", "inbox.notify": "on"},
    )
    assert r.status_code == 503  # noqa: PLR2004
    error = fragment(r.text, 'class="pk-error"')
    # "Kennung kopieren" needs a script of the kit; without one the id stays selectable text.
    problems = check_example(error, pattern_state("error", "default"), "de")
    assert problems == ["missing text copy_reference"]
    assert (
        "Dokumente ist gerade nicht erreichbar. Es wurde nichts gespeichert." in error.visible_text
    )
    assert CID.search(r.text)
    # Every other module stays fully usable.
    assert save(client, "/m/flow/notifications", NOTIFY).status_code == 303  # noqa: PLR2004


@pytest.mark.concept("ME-43-A2", "MF-09")
@pytest.mark.parametrize(
    "body",
    [b'{"contract": 1, "groups": {}, "pad": "' + b"x" * 300_000 + b'"}', b"[1, 2", b'{"x": 1}'],
    ids=["too-large", "not-json", "outside-the-contract"],
)
def test_an_invalid_answer_is_an_error_without_partial_content(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture, body: bytes
) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.set(ANNA, "assistant", {**world.assist.get(ANNA, "assistant"), "name": "Zora"})
    world.assist.raw_body = body.replace(b'groups": {}', b'groups": {"x": "Zora"}')
    with caplog.at_level(logging.INFO):
        page = client.get("/m/assist/assistant").text
    shown = visible(page)
    assert "Assistant ist gerade nicht erreichbar. Es werden keine Werte angezeigt." in shown
    assert "Zora" not in shown and "<fieldset disabled" in page
    events = [r.getMessage() for r in caplog.records if "me.module_invalid" in r.getMessage()]
    assert events == ["me.module_invalid module=assist"]
    assert client.get("/readyz").status_code == 200  # noqa: PLR2004


@pytest.mark.concept("ME-43-A3", "MF-08")
def test_a_sign_in_service_that_is_down_shows_a_page_not_a_loop(
    client: TestClient, world: World
) -> None:
    world.net.down.add("idp.test")
    r = client.get("/auth/login", params={"next": "/m/flow/notifications"})
    assert r.status_code == 503  # noqa: PLR2004
    assert "location" not in r.headers
    text = visible(r.text)
    assert "Die Anmeldung ist gerade nicht erreichbar" in text
    assert "Versuchen Sie es in einigen Minuten erneut." in text
    assert client.get("/readyz").status_code == 503  # noqa: PLR2004


@pytest.mark.concept("PLT-59-A3", "MF-08")
def test_a_group_the_person_may_not_see_is_not_found_with_the_kit_texts(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    pages = [client.get("/m/files/sharing"), client.get("/m/flow/unknown1")]
    assert [p.status_code for p in pages] == [404, 404]
    for page in pages:
        text = visible(page.text)
        assert "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen." in text
        assert "Prüfen Sie den Verweis oder fragen Sie die Person" in text
    # Same answer whether the module refused or the group does not exist (ME-32).
    assert len(CID.sub("", pages[0].text)) == len(CID.sub("", pages[1].text))


# -- classification of every write (PLT-59-A1, MF-10) -----------------------------------


@pytest.mark.concept("PLT-59-A1", "MF-10")
def test_every_writing_route_is_classified() -> None:
    listed = actions.load()
    assert {a.cls for a in listed.actions} <= set(actions.CLASSES)
    routes = {
        (method, prefix + route.path)  # type: ignore[attr-defined]
        for router, prefix in ((auth.router, ""), (data.router, ""), (kit.router, ""))
        + (
            (groups.router, ""),
            (pages.router, ""),
            (notifications.router, ""),
            (delegations.router, ""),
            (connections.router, ""),
            (documents.router, ""),
            (memory.router, ""),
            (platform_memory.router, ""),
            (platform_memory_shared.router, ""),
            (reminders.router, ""),
            (welcome.router, ""),
        )
        for route in router.routes
        for method in getattr(route, "methods", ()) or ()
        if method not in ("GET", "HEAD")
    }
    covered = {(a.method, a.path) for a in listed.actions} | {
        (e.method, e.path) for e in listed.exempt
    }
    assert routes - covered == set()
    assert covered - routes == set()
    for a in listed.actions:
        if a.cls == "umkehrbar":
            assert a.undo, a.id
        else:
            assert a.confirm in ("muster_4", "muster_5"), a.id
    # The dialogs the app shows are the ones the file names; the item operations of
    # the group pages and the delegations, the deletions on the memory page, and the
    # deletion and request of a category in 'Meine Daten'.
    final = {
        a.operation: a.confirm
        for a in listed.actions
        if a.cls != "umkehrbar"
        and not a.path.startswith(
            ("/data/", "/memory/", "/reminders/", "/integrations/", "/documents/")
        )
    }
    assert final == {**pages.CONFIRM, **delegations.CONFIRM}
    # The memory page asks before deleting one entry and before deleting all (MF-14), and
    # before anything others feel in the entries of a team or the company.
    assert {
        a.operation: a.confirm
        for a in listed.actions
        if a.cls != "umkehrbar" and a.path.startswith("/memory/")
    } == {**memory.CONFIRM, **platform_memory.CONFIRM, **platform_memory_shared.CONFIRM}
    # The linked accounts page asks before ending a module's permission (MF-16, ME-13).
    assert {
        a.operation: a.confirm
        for a in listed.actions
        if a.cls != "umkehrbar" and a.path.startswith("/integrations/")
    } == connections.CONFIRM
    # "Meine Dokumente" asks before deleting a document (#99).
    assert {
        a.operation: a.confirm
        for a in listed.actions
        if a.cls != "umkehrbar" and a.path.startswith("/documents/")
    } == documents.CONFIRM
    # The reminders page asks before calling a reminder off (MF-15, d&a 2.7).
    assert {
        a.operation: a.confirm
        for a in listed.actions
        if a.cls != "umkehrbar" and a.path.startswith("/reminders/")
    } == reminders.CONFIRM
    assert {a.operation: a.confirm for a in listed.actions if a.path.startswith("/data/")} == {
        "erase": "muster_5",
        "erasure_request": "muster_4",
    }


def test_the_classification_file_refuses_unknown_keys_and_classes(tmp_path: Path) -> None:
    raw = yaml.safe_load((ROOT / "ui" / "write-actions.yaml").read_text(encoding="utf-8"))
    raw["actions"][0]["class"] = "harmlos"
    bad = tmp_path / "a.yaml"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(actions.ActionsError):
        actions.load(bad)
    raw["actions"][0]["class"] = "umkehrbar"
    raw["actions"][0]["note"] = "extra"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(actions.ActionsError):
        actions.load(bad)


# -- saved, undo (MF-21, RE-73) ---------------------------------------------------------


@pytest.mark.concept("PLT-59-A1", "MF-21", "RE-73")
def test_saving_offers_undo_for_the_kit_window(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    assert save(client, "/m/flow/notifications", NOTIFY).status_code == 303  # noqa: PLR2004
    page = client.get("/m/flow/notifications").text
    undo = fragment(page, "data-pk-undo-ms")
    assert check_example(undo, pattern_state("confirm", "undo"), "de") == []
    assert f'data-pk-undo-ms="{UNDO_WINDOW_S * 1000}"' in page
    assert "Gespeichert." in undo.visible_text
    token = stamps(client, "/m/flow/notifications")
    r = client.post("/m/flow/notifications", data={**token, "_action": "undo"})
    assert r.status_code == 303  # noqa: PLR2004
    assert world.flow.get(ANNA, "notifications")["digest"] == "off"
    assert "Rückgängig gemacht." in client.get("/m/flow/notifications").text


@pytest.mark.concept("MF-21", "MF-09")
def test_undo_after_the_window_writes_nothing(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    save(client, "/m/flow/notifications", NOTIFY)
    later = time.time() + UNDO_WINDOW_S + 1
    monkeypatch.setattr("app.core.states.now", lambda: later)
    puts = len([s for s in world.flow.seen if s.method == "PUT"])
    page = client.get("/m/flow/notifications").text
    # After the window the line stays "Gespeichert." without the offer (MF-21 item 3).
    assert "data-pk-undo-ms" not in page and "Gespeichert." in page
    sent = {"csrf_token": hidden(page, "csrf_token"), "_etag": hidden(page, "_etag")}
    r = client.post("/m/flow/notifications", data={**sent, "_action": "undo"})
    assert r.status_code == 409  # noqa: PLR2004
    text = visible(r.text)
    assert "Rückgängig ist nicht mehr möglich, die Frist ist abgelaufen." in text
    assert "Ihre Änderung bleibt gespeichert." in text
    assert len([s for s in world.flow.seen if s.method == "PUT"]) == puts
    assert world.flow.get(ANNA, "notifications")["digest"] == "daily"


@pytest.mark.concept("MF-21", "ME-18")
def test_a_v2_write_is_taken_back_with_the_modules_undo_token(world: World) -> None:
    probe_api = _probe_pages(world)
    probe_api.issue_undo = True
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        path = "/m/papaia-probe/tasks"
        r = client.post(
            path + "/items",
            data={
                "csrf_token": csrf(client, path),
                "_idempotency": hidden(client.get(path).text, "_idempotency"),
                "tasks.label": "Bericht",
                "tasks.until": in_days(7),
            },
        )
        assert r.status_code == 303, r.text  # noqa: PLR2004
        page = client.get(path).text
        assert 'action="/undo"' in page
        undo_token = hidden(page, "undo_token")
        assert hidden(page, "module") == "papaia-probe"
        # A token this session was not handed is refused before any module call.
        token = csrf(client, path)
        calls = len(probe_api.seen)
        forged = client.post(
            "/undo", data={"csrf_token": token, "module": "papaia-probe", "undo_token": "u-x"}
        )
        assert forged.status_code == 409  # noqa: PLR2004
        assert len(probe_api.seen) == calls
        r = client.post(
            "/undo",
            data={
                "csrf_token": csrf(client, path),
                "module": "papaia-probe",
                "undo_token": undo_token,
            },
        )
        assert r.status_code == 303, r.text  # noqa: PLR2004
        assert r.headers["location"] == path
        assert probe_api.items[(ANNA, "tasks")] == []
        (call,) = [s for s in probe_api.seen if s.path == "/api/me/undo"]
        assert json.loads(call.body) == {"undo_token": undo_token}
        assert "Rückgängig gemacht." in client.get(path).text
        # Spent: the same token a second time reaches no module either.
        again = client.post(
            "/undo",
            data={
                "csrf_token": csrf(client, path),
                "module": "papaia-probe",
                "undo_token": undo_token,
            },
        )
        assert again.status_code == 409  # noqa: PLR2004


@pytest.mark.concept("MF-21")
def test_undo_refuses_unknown_fields_and_a_missing_token(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client, "/")
    assert client.post("/undo", data={"module": "flow", "undo_token": "u-1"}).status_code == 403  # noqa: PLR2004
    extra = {"csrf_token": token, "module": "flow", "undo_token": "u-1", "other": "1"}
    assert client.post("/undo", data=extra).status_code == 400  # noqa: PLR2004
    assert client.post("/undo", data={"csrf_token": token, "module": "flow"}).status_code == 400  # noqa: PLR2004


# -- confirm, receipt (PLT-59-A1/A2, PLT-62-A4, MF-10) ----------------------------------


def _deputy(world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": in_days(5)},
        }
    ]


@pytest.mark.concept("PLT-59-A1", "PLT-59-A2", "PLT-62-A4")
def test_a_final_action_asks_first_and_nothing_changes_without_confirmation(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    _deputy(world)
    token = csrf(client, "/m/flow/deputies")
    # Enter in the dialog without moving the focus sends nothing: the first post asks.
    r = client.post("/m/flow/deputies/items/i1/end", data={"csrf_token": token})
    assert r.status_code == 303  # noqa: PLR2004
    assert r.headers["location"] == "/m/flow/deputies/items/i1/end"
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "active"
    page = client.get(r.headers["location"]).text
    dialog = fragment(page, "<dialog")
    assert check_example(dialog, pattern_state("confirm", "dialog"), "de") == []
    text = dialog.visible_text
    assert "endgültig" in text and "Ben Muster" in text
    # The default focus is on "Abbrechen", which leads back without writing.
    focused = [(tag, attrs) for tag, attrs in dialog.elements if "autofocus" in attrs]
    assert [tag for tag, _attrs in focused] == ["button"]
    assert '<form method="get" action="/m/flow/deputies">' in page
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "active"

    r = client.post(
        "/m/flow/deputies/items/i1/end",
        data={"csrf_token": token, "_confirmed": "yes", "_etag": hidden(page, "_etag")},
    )
    assert r.status_code == 303  # noqa: PLR2004
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "ended"
    after = client.get("/m/flow/deputies").text
    receipt = fragment(after, "data-pk-receipt")
    assert check_example(receipt, pattern_state("confirm", "receipt"), "de") == []
    assert CID.search(after)


@pytest.mark.concept("PLT-59-A1", "PLT-62-A4", "MF-10")
def test_a_delete_names_the_object_and_focuses_cancel(world: World) -> None:
    probe_api = _probe_pages(world)
    probe_api.items[(ANNA, "tasks")] = [
        {
            "id": "t1",
            "state": "active",
            "fields": {"label": "Monatszahlen", "until": in_days(3)},
            "operations": ["update", "delete"],
        }
    ]
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        page = client.get("/m/papaia-probe/tasks/items/t1/delete").text
        dialog = fragment(page, "<dialog")
        assert check_example(dialog, pattern_state("destructive", "final"), "de") == []
        assert "„Monatszahlen“ wird endgültig gelöscht." in dialog.visible_text
        token = csrf(client, "/m/papaia-probe/tasks")
        r = client.post(
            "/m/papaia-probe/tasks/items/t1/delete",
            data={"csrf_token": token, "_confirmed": "yes", "_etag": hidden(page, "_etag")},
        )
        assert r.status_code == 303  # noqa: PLR2004
        assert probe_api.items[(ANNA, "tasks")] == []


@pytest.mark.concept("PLT-59-A1")
def test_a_confirmation_page_for_an_unknown_item_is_not_found(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    _deputy(world)
    assert client.get("/m/flow/deputies/items/i9/end").status_code == 404  # noqa: PLR2004
    assert client.get("/m/flow/deputies/items/i1/create").status_code == 404  # noqa: PLR2004
    assert client.get("/m/files/sharing/items/i1/end").status_code == 404  # noqa: PLR2004


@pytest.mark.concept("MF-09")
def test_a_rate_limited_write_names_the_minutes(world: World) -> None:
    probe_api = _probe_pages(world)
    probe_api.create_refusal = (429, "rate_limited")
    probe_api.retry_after = 120
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        path = "/m/papaia-probe/tasks"
        r = client.post(
            path + "/items",
            data={"csrf_token": csrf(client, path), "tasks.label": "B", "tasks.until": in_days(2)},
        )
    assert r.status_code == 429  # noqa: PLR2004
    text = visible(r.text)
    assert "Es wurde nichts ausgeführt." in text
    assert "Versuchen Sie es in 2 Minuten erneut." in text
