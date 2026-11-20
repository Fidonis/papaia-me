"""German and English through gettext catalogues, German by default (concept 3.4)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.i18n.catalog import entries
from conftest import World, csrf, sign_in

SRC = Path(__file__).parents[1] / "src" / "app"
_CALL = re.compile(r"""\b_\(\s*(["'])((?:\\.|(?!\1).)*)\1\s*\)""")


def source_messages() -> set[str]:
    found: set[str] = set()
    for path in [*SRC.rglob("*.py"), *SRC.rglob("*.html")]:
        for match in _CALL.finditer(path.read_text(encoding="utf-8")):
            found.add(match.group(2).replace("\\'", "'").replace('\\"', '"'))
    return found


@pytest.mark.concept("3.4")
def test_every_message_has_a_german_translation() -> None:
    german = entries("de")
    missing = sorted(m for m in source_messages() if not german.get(m))
    assert missing == []


@pytest.mark.concept("3.4")
def test_catalogue_has_no_stale_entries() -> None:
    stale = sorted(set(entries("de")) - source_messages())
    assert stale == []


@pytest.mark.concept("3.4")
def test_german_is_the_default(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/", headers={"Accept-Language": "en"}).text
    assert '<html lang="de"' in page
    assert "Ihre Einstellungen" in page


@pytest.mark.concept("3.4")
def test_language_switch_changes_ui_and_declaration_texts(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client)
    r = client.post("/language", data={"csrf_token": token, "lang": "en", "next": "/"})
    assert r.status_code == 303
    page = client.get("/").text
    assert '<html lang="en"' in page
    assert "Your settings" in page and "Notifications" in page
    assert "currently unreachable" in page


@pytest.mark.concept("3.4")
def test_language_switch_refuses_unknown_languages(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client)
    r = client.post("/language", data={"csrf_token": token, "lang": "xx", "next": "/"})
    assert r.status_code == 303
    assert '<html lang="de"' in client.get("/").text


@pytest.mark.concept("3.2")
def test_token_locale_is_used_when_no_choice_was_made(world: World, client: TestClient) -> None:
    from standins.idp import PEOPLE

    PEOPLE["ben"].locale = "en"
    try:
        sign_in(client, world.idp, "ben")
        assert '<html lang="en"' in client.get("/").text
    finally:
        PEOPLE["ben"].locale = None
