"""Fresh sign-in for sensitive operations (ME-33 in the wording of Ä-24, MF-20).

Every export with content from data class 'personal' on, the full export and the
partial export of the memory, needs a sign-in at most 300 s old. The area checks
its own session first; the module's own check stays the control (A2). After a
fresh sign-in the started operation runs only after a second confirmation, and
only once. Checked against the stand-in provider and modules, not a live system.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_data import schema_problems

from app.auth import fresh
from app.auth.session import Session
from conftest import World, audit_rows, csrf, hidden, query, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
MEMORY = [
    {"id": "m-1", "text": "Prefers meetings after ten", "kind": "preference"},
    {"id": "m-2", "text": "Works from the main office", "kind": "fact"},
]


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    assert world.assist.memory is not None
    world.assist.memory[ANNA] = [dict(m) for m in MEMORY]
    sign_in(client, world.idp, "anna")
    return client


def sessions(client: TestClient) -> list[Session]:
    return list(client.app.state.sessions.all())  # type: ignore[attr-defined]


def age(client: TestClient, seconds: int) -> None:
    """Let the area's session be signed in `seconds` ago."""
    for s in sessions(client):
        s.auth_time = int(time.time()) - seconds


def exports(world: World) -> int:
    return sum(
        1 for m in (world.flow, world.assist) for s in m.seen if s.path.endswith("/data/export")
    )


def start(client: TestClient, path: str, **extra: str) -> Any:
    return client.post(path, data={"csrf_token": csrf(client, "/data"), **extra})


def step_up_link(page: str) -> str:
    marker = 'href="/auth/step-up?'
    begin = page.index(marker) + len('href="')
    return page[begin : page.index('"', begin)].replace("&amp;", "&")


def fresh_sign_in(client: TestClient, world: World, link: str, username: str = "anna") -> Any:
    r = client.get(link)
    assert r.status_code == 302
    code, state = world.idp.authorize(r.headers["location"], username)
    return client.get("/auth/callback", params={"code": code, "state": state})


# -- the rule --------------------------------------------------------------------


@pytest.mark.concept("3.6")
def test_the_bound_is_five_minutes() -> None:
    now = 10_000.0
    s = Session(
        id="x",
        sub=ANNA,
        name="Anna",
        created=now,
        seen=now,
        auth_time=int(now) - 300,
        refresh_token="r",
        access_token="a",
        access_expires_at=now,
    )
    assert fresh.FRESH_SECONDS == 300
    assert fresh.is_fresh(s, now)
    s.auth_time = int(now) - 301
    assert not fresh.is_fresh(s, now)
    # A sign-in time far in the future is no fresh sign-in either.
    s.auth_time = int(now) + 3600
    assert not fresh.is_fresh(s, now)


@pytest.mark.concept("3.6")
def test_both_exports_are_on_the_list() -> None:
    assert {"export_all", "export_memory"} <= set(fresh.ACTIONS)


@pytest.mark.concept("3.6")
def test_step_up_asks_for_a_sign_in_of_at_most_five_minutes(anna: TestClient, world: World) -> None:
    r = anna.get("/auth/step-up", params={"next": "/data/export"})
    q = query(r.headers["location"])
    assert q["prompt"] == "login" and q["max_age"] == "300"


# -- fresh session: no detour ----------------------------------------------------


@pytest.mark.concept("3.5", "3.6")
def test_a_fresh_session_exports_without_a_detour(anna: TestClient, world: World) -> None:
    r = start(anna, "/data/export.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "assist.json" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()


@pytest.mark.concept("3.6")
def test_the_export_is_no_longer_a_plain_link(anna: TestClient, world: World) -> None:
    """A GET can be set off by any page; it leads to the confirmation page only."""
    r = anna.get("/data/export.zip")
    assert (r.status_code, r.headers["location"]) == (303, "/data/export")
    assert exports(world) == 0
    page = anna.get("/data").text
    assert 'href="/data/export"' in page and 'href="/data/export.zip"' not in page


@pytest.mark.concept("3.6")
def test_an_export_without_the_form_token_is_refused(anna: TestClient, world: World) -> None:
    assert anna.post("/data/export.zip").status_code == 403
    assert anna.post("/memory/export.json", data={"csrf_token": "x"}).status_code == 403
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_an_export_needs_a_session(client: TestClient) -> None:
    for path in ("/data/export", "/memory/export"):
        assert client.get(path).status_code == 303
    for path in ("/data/export.zip", "/memory/export.json"):
        assert client.post(path, data={"csrf_token": "x"}).status_code == 303


# -- ME-33-A1 --------------------------------------------------------------------


@pytest.mark.concept("3.6")
@pytest.mark.parametrize(
    "case",
    [
        ("/data/export", "/data/export.zip", "Alle Daten exportieren"),
        ("/memory/export", "/memory/export.json", "Gedächtnis exportieren"),
    ],
)
def test_me_33_a1_stale_sign_in_leads_through_a_fresh_one_and_runs_once(
    anna: TestClient,
    world: World,
    caplog: pytest.LogCaptureFixture,
    case: tuple[str, str, str],
) -> None:
    confirm, run, label = case
    caplog.set_level("INFO", logger="papaia.audit")
    age(anna, 301)
    r = start(anna, run)
    # The interstitial page, not the file; no module was asked for anything.
    assert r.status_code == 200
    assert "Bestätigen Sie, dass Sie es sind" in r.text
    assert f"Für „{label}“ melden Sie sich zur Sicherheit erneut an." in r.text
    assert "Erneut anmelden" in r.text and "Abbrechen" in r.text
    assert exports(world) == 0
    link = step_up_link(r.text)
    ticket = query(query(link)["next"])["ticket"]

    r = fresh_sign_in(anna, world, link)
    assert r.status_code == 302
    assert r.headers["location"] == f"{confirm}?ticket={ticket}"
    # Back from the provider: the confirmation again, nothing has run yet.
    page = anna.get(r.headers["location"]).text
    assert hidden(page, "ticket") == ticket
    assert f'action="{run}"' in page
    assert exports(world) == 0

    r = anna.post(run, data={"csrf_token": hidden(page, "csrf_token"), "ticket": ticket})
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    ran = exports(world)
    assert ran >= 1

    # The same confirmation sent again does not run the operation a second time.
    r = anna.post(run, data={"csrf_token": hidden(page, "csrf_token"), "ticket": ticket})
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    assert exports(world) == ran
    assert "bereits ausgeführt" in anna.get("/data").text

    rows = [r for r in audit_rows(caplog) if r.get("error_code") == "step_up_required"]
    assert len(rows) == 1 and rows[0]["result"] == "denied" and rows[0]["sub"] == ANNA
    done = [r for r in audit_rows(caplog) if r["result"] == "allowed" and r["effect"] == "read"]
    assert len(done) == 1


@pytest.mark.concept("3.6")
def test_me_33_a1_the_memory_export_holds_only_the_memory(anna: TestClient, world: World) -> None:
    r = start(anna, "/memory/export.json")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers["cache-control"] == "no-store"
    assert "gedaechtnis-" in r.headers["content-disposition"]
    body = json.loads(r.content)
    assert body["category"] == "memory_entries"
    assert [m["module"] for m in body["modules"]] == ["assist"]
    assert body["modules"][0]["status"] == "included"
    assert body["modules"][0]["entries"] == MEMORY
    # The other parts of the module's export are not in it.
    assert "person_settings" not in r.text and "Fido" not in r.text


@pytest.mark.concept("ME-10-A5")
def test_the_memory_export_follows_its_format_description(anna: TestClient) -> None:
    """ME-10-A5 (area side): the area's second export file is valid against its schema."""
    r = start(anna, "/memory/export.json")
    assert r.status_code == 200
    assert schema_problems("memory-export.schema.json", json.loads(r.content)) == []


@pytest.mark.concept("3.6")
def test_a_ticket_fits_only_its_own_operation(anna: TestClient, world: World) -> None:
    age(anna, 400)
    link = step_up_link(start(anna, "/memory/export.json").text)
    ticket = query(query(link)["next"])["ticket"]
    fresh_sign_in(anna, world, link)
    r = start(anna, "/data/export.zip", ticket=ticket)
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_an_overlong_ticket_is_refused(anna: TestClient, world: World) -> None:
    r = start(anna, "/data/export.zip", ticket="a" * 200)
    assert r.status_code == 403
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_an_unknown_form_field_is_refused(anna: TestClient, world: World) -> None:
    r = start(anna, "/data/export.zip", modules="flow")
    assert r.status_code in (400, 403)
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_a_malformed_ticket_runs_nothing(anna: TestClient, world: World) -> None:
    r = start(anna, "/data/export.zip", ticket="<script>alert(1)</script>")
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_a_ticket_of_another_session_runs_nothing(
    anna: TestClient, world: World, client: TestClient
) -> None:
    age(anna, 400)
    link = step_up_link(start(anna, "/data/export.zip").text)
    ticket = query(query(link)["next"])["ticket"]
    other = TestClient(client.app, base_url="https://me.test", follow_redirects=False)
    sign_in(other, world.idp, "ben")
    r = start(other, "/data/export.zip", ticket=ticket)
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_a_step_up_that_is_not_fresh_runs_nothing(anna: TestClient, world: World) -> None:
    age(anna, 400)
    for grant in world.idp.refresh.values():
        grant.auth_time -= 400
    link = step_up_link(start(anna, "/data/export.zip").text)
    world.idp.ignore_prompt_login = True
    r = fresh_sign_in(anna, world, link)
    assert r.status_code == 403
    ticket = query(query(link)["next"])["ticket"]
    # Still stale: the confirmation leads to the interstitial page again.
    r = start(anna, "/data/export.zip", ticket=ticket)
    assert "Bestätigen Sie, dass Sie es sind" in r.text
    assert exports(world) == 0


# -- ME-33-A2 (the area's part) ----------------------------------------------------


@pytest.mark.concept("3.6")
def test_me_33_a2_a_module_refusing_a_stale_token_is_not_bypassed(
    anna: TestClient, world: World
) -> None:
    """The area's own check is a convenience: when the module finds the token's
    `auth_time` too old, nothing of it is delivered and the person is led through
    a fresh sign-in."""
    world.assist.fresh_export = True
    for grant in world.idp.refresh.values():
        grant.auth_time -= 400
    for s in sessions(anna):
        # The area still believes its sign-in fresh; the module tokens carry the old one.
        s.access_expires_at = time.time() - 1
        s.module_tokens.clear()
    r = start(anna, "/memory/export.json")
    assert r.status_code == 200
    assert "Bestätigen Sie, dass Sie es sind" in r.text
    assert "main office" not in r.text
    refused = [s for s in world.assist.seen if s.path.endswith("/data/export")]
    assert refused  # the module was asked and refused

    r = start(anna, "/data/export.zip")
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    index = json.loads(archive.read("index.json"))
    assist = {m["module"]: m for m in index["modules"]}["assist"]
    assert (assist["status"], assist["reason"]) == ("unavailable", "step_up_required")
    assert "assist.json" not in archive.namelist()


@pytest.mark.concept("3.6")
def test_me_33_a2_the_fresh_sign_in_reaches_the_module_token(
    anna: TestClient, world: World
) -> None:
    """`auth_time` of the fresh sign-in survives the exchange (MN-05)."""
    world.assist.fresh_export = True
    age(anna, 400)
    for grant in world.idp.refresh.values():
        grant.auth_time -= 400
    link = step_up_link(start(anna, "/memory/export.json").text)
    location = fresh_sign_in(anna, world, link).headers["location"]
    page = anna.get(location).text
    r = anna.post(
        "/memory/export.json",
        data={"csrf_token": hidden(page, "csrf_token"), "ticket": hidden(page, "ticket")},
    )
    assert r.status_code == 200
    assert json.loads(r.content)["modules"][0]["entries"] == MEMORY


# -- ME-33-A3 --------------------------------------------------------------------


@pytest.mark.concept("3.6")
def test_me_33_a3_cancel_on_the_interstitial_page_returns_to_the_start(
    anna: TestClient, world: World
) -> None:
    age(anna, 400)
    page = start(anna, "/data/export.zip").text
    assert 'href="/data">Abbrechen</a>' in page
    assert anna.get("/data").status_code == 200
    assert exports(world) == 0


@pytest.mark.concept("3.6")
def test_me_33_a3_cancel_at_the_provider_changes_nothing(anna: TestClient, world: World) -> None:
    age(anna, 400)
    before = [(s.id, s.auth_time, s.access_token) for s in sessions(anna)]
    link = step_up_link(start(anna, "/memory/export.json").text)
    r = anna.get(link)
    state = query(r.headers["location"])["state"]
    r = anna.get("/auth/callback", params={"error": "access_denied", "state": state})
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    assert [(s.id, s.auth_time, s.access_token) for s in sessions(anna)] == before
    page = anna.get("/data").text
    assert "Es wurde nichts ausgeführt" in page
    assert exports(world) == 0
    # The sign-in in progress is gone with the cancel.
    assert not [c for c in anna.cookies.jar if c.name.startswith("papaia_me_login")]


@pytest.mark.concept("3.6")
def test_cancel_names_only_a_local_page(anna: TestClient, world: World) -> None:
    r = anna.get("/auth/step-up", params={"next": "/data/export", "cancel": "https://evil.test/"})
    state = query(r.headers["location"])["state"]
    r = anna.get("/auth/callback", params={"error": "access_denied", "state": state})
    assert (r.status_code, r.headers["location"]) == (303, "/")
