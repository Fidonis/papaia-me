"""Rights rule: person A never sees data of person B (concept 8, package 13).

The area never sends a person id to a module, only a token; the module takes
the person from the token's `sub`. Sessions and cached tokens are bound to the
browser that signed in. Checked against stand-ins, not on a live system.
"""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, export_zip, sign_in
from standins.idp import PEOPLE

ANNA, BEN = PEOPLE["anna"].sub, PEOPLE["ben"].sub


@pytest.fixture
def two(world: World) -> Iterator[tuple[TestClient, TestClient]]:
    """Two browsers of two persons against one running area."""
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as a:
        b = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)
        sign_in(a, world.idp, "anna")
        sign_in(b, world.idp, "ben")
        yield a, b


@pytest.mark.concept("3.3", "3.5")
def test_no_request_to_a_module_carries_a_person_id(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    for c in (a, b):
        c.get("/")
        c.get("/m/flow/notifications")
        c.get("/m/flow/deputies")
        c.get("/data")
        export_zip(c)
        token = csrf(c, "/m/assist/assistant")
        c.post(
            "/m/assist/assistant",
            data={"csrf_token": token, "_action": "save", "assistant.name": "Fiona"},
        )
    ids = [ANNA, BEN, "anna", "ben"]
    for req in world.net.seen:
        if req.url.host == "idp.test":
            continue
        visible = (
            str(req.url)
            + req.content.decode()
            + json.dumps({k: v for k, v in req.headers.items() if k != "authorization"})
        )
        for pid in ids:
            # Kept as a substring check: a fixed person id no clock or random id can spell.
            assert pid not in visible, (req.method, str(req.url))


@pytest.mark.concept("3.3")
def test_each_person_sees_only_their_own_values(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    world.assist.set(
        ANNA,
        "assistant",
        {"name": "Annabot", "proactivity": 1, "topics": [], "focus_time": None, "holiday": None},
    )
    world.assist.set(
        BEN,
        "assistant",
        {"name": "Benbot", "proactivity": 4, "topics": [], "focus_time": None, "holiday": None},
    )
    page_a = a.get("/m/assist/assistant").text
    page_b = b.get("/m/assist/assistant").text
    assert "Annabot" in page_a and "Benbot" not in page_a
    assert "Benbot" in page_b and "Annabot" not in page_b


@pytest.mark.concept("3.3")
def test_a_save_by_a_changes_nothing_of_b(two: tuple[TestClient, TestClient], world: World) -> None:
    a, _b = two
    token = csrf(a, "/m/assist/assistant")
    a.post(
        "/m/assist/assistant",
        data={"csrf_token": token, "_action": "save", "assistant.name": "Fiona"},
    )
    assert world.assist.get(ANNA, "assistant")["name"] == "Fiona"
    assert world.assist.get(BEN, "assistant")["name"] == "Fido"
    assert all(s.sub == ANNA for s in world.assist.seen if s.method == "PUT")


@pytest.mark.concept("3.5")
def test_export_contains_only_the_own_data(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    for client, own, other in ((a, ANNA, BEN), (b, BEN, ANNA)):
        archive = zipfile.ZipFile(io.BytesIO(export_zip(client).content))
        for name in archive.namelist():
            text = archive.read(name).decode()
            # Kept as a substring check: a fixed person id no clock or random id can spell.
            assert other not in text
            if name not in ("index.json", "LIESMICH.txt"):
                assert own in text


@pytest.mark.concept("3.3")
def test_module_tokens_are_bound_to_the_session(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    a.get("/")
    b.get("/")
    sessions = list(a.app.state.sessions.all())  # type: ignore[attr-defined]
    assert len(sessions) == 2
    subs = {s.sub for s in sessions}
    assert subs == {ANNA, BEN}
    for s in sessions:
        for token in s.module_tokens.values():
            assert world.idp.decode(token.raw, token.audience)["sub"] == s.sub


@pytest.mark.concept("3.3")
def test_undo_state_of_a_is_not_usable_by_b(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    token = csrf(a, "/m/assist/assistant")
    a.post(
        "/m/assist/assistant",
        data={"csrf_token": token, "_action": "save", "assistant.name": "Fiona"},
    )
    token_b = csrf(b, "/m/assist/assistant")
    r = b.post("/m/assist/assistant", data={"csrf_token": token_b, "_action": "undo"})
    assert r.status_code == 409
    assert world.assist.get(BEN, "assistant")["name"] == "Fido"


@pytest.mark.concept("3.6")
def test_csrf_token_of_a_does_not_work_for_b(
    two: tuple[TestClient, TestClient], world: World
) -> None:
    a, b = two
    token_a = csrf(a, "/m/assist/assistant")
    r = b.post(
        "/m/assist/assistant",
        data={"csrf_token": token_a, "_action": "save", "assistant.name": "Mallory"},
    )
    assert r.status_code == 403
    assert world.assist.get(BEN, "assistant")["name"] == "Fido"
