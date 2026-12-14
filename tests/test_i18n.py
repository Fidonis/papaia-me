"""German and English through gettext catalogues, German by default (concept 3.4)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.i18n.catalog import entries
from conftest import World, csrf, sign_in
from standins.idp import PEOPLE

SRC = Path(__file__).parents[1] / "src" / "app"
# `_("…")`, also with adjacent literals that Python joins ("a " "b").
_CALL = re.compile(r'\b_\(\s*((?:"(?:\\.|[^"\\])*"\s*)+)\)')
_LITERAL = re.compile(r'"((?:\\.|[^"\\])*)"')
# `ngettext("…", "…", n)` in Python and in the templates, and `ngettext_for(lang)("…", "…", n)`.
_STRINGS = r'((?:"(?:\\.|[^"\\])*"\s*)+)'
_PLURAL = re.compile(r"\bngettext(?:_for\([^)]*\))?\(\s*" + _STRINGS + r",\s*" + _STRINGS + ",")


def source_messages() -> set[str]:
    found: set[str] = set()
    for path in [*SRC.rglob("*.py"), *SRC.rglob("*.html")]:
        for match in _CALL.finditer(path.read_text(encoding="utf-8")):
            text = "".join(_LITERAL.findall(match.group(1)))
            found.add(text.replace('\\"', '"'))
        for match in _PLURAL.finditer(path.read_text(encoding="utf-8")):
            for group in match.groups():
                text = "".join(_LITERAL.findall(group))
                found.add(text.replace('\\"', '"'))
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
    assert "<h1>Übersicht</h1>" in page


@pytest.mark.concept("3.4")
def test_language_switch_changes_ui_and_declaration_texts(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client)
    r = client.post("/_kit/language", data={"pk_csrf": token, "language": "en"})
    assert r.status_code == 303
    page = client.get("/").text
    assert '<html lang="en"' in page
    assert "<h1>Overview</h1>" in page and "Notifications" in page
    assert "is currently not reachable." in page


@pytest.mark.concept("3.4")
def test_language_switch_refuses_unknown_languages(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client)
    r = client.post("/_kit/language", data={"pk_csrf": token, "language": "xx"})
    assert r.status_code == 400
    assert '<html lang="de"' in client.get("/").text


@pytest.mark.concept("3.2")
def test_token_locale_is_used_when_no_choice_was_made(world: World, client: TestClient) -> None:
    PEOPLE["ben"].locale = "en"
    try:
        sign_in(client, world.idp, "ben")
        assert '<html lang="en"' in client.get("/").text
    finally:
        PEOPLE["ben"].locale = None
