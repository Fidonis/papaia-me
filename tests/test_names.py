"""One display name per module, texts from the catalog and no placeholder (ME-40, ME-01).

With a platform catalog, every page names a module the way its tile does: the
title of the module's surface in the catalog (glossary, fixed module names).
The module's own declaration title is only used where the catalog has no
surface for it. Tiles take their sentence from the catalog; Mein Bereich has no
tile for itself; an unreachable module is a card in the kit's notice pattern;
services without a single view read "<service> – <data>" with a sentence of
their own. Checked against the stand-ins of the tests.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from test_shell_pages import ANNA_ROLES, SURFACES, page, tasks_app, write_catalog

from app.core.registry import load_registry
from app.main import create_app
from conftest import FIXTURES, PUBLIC_URL, World, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


@pytest.fixture
def catalog(world: World) -> Iterator[Path]:
    """The catalog of the reference system and Anna with her module roles."""
    PEOPLE["anna"].roles = ANNA_ROLES
    world.net.add("flow-tasks", tasks_app([]))
    world.net.down.add("data-tasks")
    try:
        yield write_catalog(world.config_dir)
    finally:
        PEOPLE["anna"].roles = ()


@pytest.fixture
def anna(client: TestClient, world: World, catalog: Path) -> TestClient:
    world.prefs.set(ANNA, welcome_seen={"me": "2026-11-20T08:00:00Z"})
    sign_in(client, world.idp, "anna")
    return client


def tiles(doc: BeautifulSoup) -> dict[str, Tag]:
    found = doc.select('main section[aria-labelledby="modules"] ul.pk-tiles > li.pk-tile')
    return {t.select_one(".pk-tile-name").get_text(" ", strip=True): t for t in found}  # type: ignore[union-attr]


def cards(doc: BeautifulSoup) -> dict[str, Tag]:
    found = doc.select('main section[aria-labelledby="settings"] article.pk-card')
    return {c.select_one("h3").get_text(strip=True): c for c in found}  # type: ignore[union-attr]


def text(node: Tag) -> str:
    return " ".join(node.get_text(" ", strip=True).split())


# -- one name per module ---------------------------------------------------------------


@pytest.mark.concept("ME-01-A1", "MF-01")
def test_tile_card_navigation_and_data_page_use_the_catalog_name(anna: TestClient) -> None:
    doc = page(anna, "/")
    assert "Flow" in tiles(doc)
    notify = cards(doc)["Benachrichtigungen"]
    assert notify.select_one(".pk-card-foot").get_text(strip=True) == "Flow"  # type: ignore[union-attr]
    # The navigation names the module once, as the heading of its settings.
    groups = {
        h.get_text(strip=True): [a.get_text(" ", strip=True) for a in ul.select("a")]
        for h in doc.select("nav.pk-nav h2")
        if (ul := doc.select_one(f'nav.pk-nav ul[aria-labelledby="{h["id"]}"]')) is not None
    }
    assert "Flow-Benachrichtigungen" in groups["Flow"]
    assert "Abläufe" not in groups
    data = page(anna, "/data")
    titles = [h.get_text(strip=True) for h in data.select("main article.pk-card h3")]
    assert "Flow" in titles and "Abläufe" not in titles
    group = page(anna, "/m/flow/notifications")
    crumbs = [li.get_text(strip=True) for li in group.select("nav.pk-breadcrumb li")]
    assert "Abläufe" not in " ".join(crumbs)


def test_without_a_catalog_surface_the_declared_title_stays() -> None:
    """A module the catalog shows no surface for keeps the title of its declaration."""
    catalog = parse_services(
        json.dumps(
            {
                "format": "papaia.platform-services/1",
                "generated_at": "2026-11-22T10:00:00Z",
                "addon_api": 7,
                "identity": {
                    "issuer": "https://id.test/realms/papaia",
                    "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
                    "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
                },
                "services": [SURFACES["flow"], SURFACES["chat"]],
                "models": [],
            }
        ).encode()
    )
    registry = load_registry(FIXTURES / "registry.yaml", catalog)
    titles = {m.module: m.title for m in registry.modules}
    assert titles["flow"] == {"de": "Flow", "en": "Flow"}
    assert titles["docs"] == {"de": "Dokumente", "en": "Documents"}
    assert titles["assist"] == {"de": "Assistant", "en": "Assistant"}
    others = {n.id: n.title for n in registry.not_connected}
    assert others["chat"] == {"de": "Chat", "en": "Chat"}
    assert others["identity"] == {"de": "Anmeldedienst", "en": "Sign-in service"}
    # Without a catalog every module keeps its declared title.
    plain = load_registry(FIXTURES / "registry.yaml")
    assert {m.module: m.title["de"] for m in plain.modules}["flow"] == "Abläufe"


# -- tiles -------------------------------------------------------------------------------


@pytest.mark.concept("MF-01")
def test_my_area_has_no_tile_for_itself(anna: TestClient) -> None:
    names = list(tiles(page(anna, "/")))
    assert "Mein Bereich" not in names
    assert names == ["Chat (öffnet in neuem Tab)", "Flow", "Assistant", "Studio", "Data"]


def _with_description(config_dir: Path) -> None:
    """The reference catalog with a description on the assistant's entry and none on
    its surface, so the tile has to take the entry's text."""
    path = config_dir / "platform" / "services.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    for i, entry in enumerate(doc["services"]):
        if entry["id"] == "assistant":
            changed: dict[str, Any] = copy.deepcopy(entry)
            changed["description"] = {
                "de": "Mails sortieren und Termine finden.",
                "en": "Sort mail and find slots.",
            }
            del changed["content_hash"]
            changed["content_hash"] = content_hash(changed)
            doc["services"][i] = changed
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_tile_sentences_come_from_the_catalog_and_are_never_placeholders(
    anna: TestClient,
) -> None:
    by_name = tiles(page(anna, "/"))
    assert by_name["Flow"].select_one(".pk-tile-purpose").get_text(strip=True) == (  # type: ignore[union-attr]
        "Abläufe starten und freigeben."
    )
    for tile in by_name.values():
        assert not text(tile).startswith("Öffnet"), text(tile)
        assert "Öffnet " not in text(tile)


def test_a_tile_without_a_summary_takes_the_description_of_its_entry(
    catalog: Path, world: World
) -> None:
    _with_description(world.config_dir)
    world.prefs.set(ANNA, welcome_seen={"me": "2026-11-20T08:00:00Z"})
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        by_name = tiles(page(client, "/"))
    assert by_name["Assistant"].select_one(".pk-tile-purpose").get_text(strip=True) == (  # type: ignore[union-attr]
        "Mails sortieren und Termine finden."
    )


def test_a_tile_without_any_catalog_text_says_so_instead_of_a_placeholder(
    anna: TestClient,
) -> None:
    purpose = tiles(page(anna, "/"))["Assistant"].select_one(".pk-tile-purpose")
    assert purpose is not None
    assert purpose.get_text(strip=True) == "Für dieses Modul ist keine Beschreibung hinterlegt."


# -- unreachable card --------------------------------------------------------------------


@pytest.mark.concept("MF-45")
def test_an_unreachable_module_card_follows_the_kit_notice_pattern(anna: TestClient) -> None:
    card = cards(page(anna, "/"))["Dokumente"]
    assert card["data-pk-state"] == "unavailable"
    status = card.select_one(".pk-card-status")
    assert status is not None and text(status) == "Dokumente ist gerade nicht erreichbar."
    body = card.select_one(".pk-card-body")
    assert body is not None
    # The consequence as one paragraph, no list inside the card.
    assert not body.select("ul, ol, li")
    assert text(body) == "Es werden keine Werte angezeigt. Es wurde nichts geändert."
    # The way on is the card's one action, to the module's groups.
    action = card.select_one(".pk-card-head a.pk-btn")
    assert action is not None
    assert (action.get_text(strip=True), action["href"]) == ("Ansehen", "/groups/docs")
    assert anna.get("/groups/docs").status_code == 200


# -- services without a single view -------------------------------------------------------


@pytest.mark.concept("ME-09-A1", "MF-30")
def test_services_without_single_view_read_service_dash_data_and_a_sentence(
    anna: TestClient,
) -> None:
    doc = page(anna, "/data")
    others = doc.select_one('main section[aria-labelledby="data-others"] ul.pk-list')
    assert others is not None
    rows = others.select("li.pk-list-row")
    primary = [r.select_one(".pk-list-primary").get_text(strip=True) for r in rows]  # type: ignore[union-attr]
    assert primary == ["Chat – Gespräche", "Anmeldedienst – Name, Passwort, Sitzungen"]
    for row in rows:
        meta = row.select_one(".pk-list-meta")
        assert meta is not None and meta.get_text(strip=True).startswith(
            "Diese Daten kann Mein Bereich nicht anzeigen."
        )
        assert text(row).count(":") == 0


def test_a_card_without_values_says_why_not_that_it_is_read_only(
    anna: TestClient, world: World
) -> None:
    """A group the module sent no values for is not "shown read-only": the card says so,
    as the group's page does."""
    world.flow.extra_groups = {"notifications": None}
    card = cards(page(anna, "/"))["Benachrichtigungen"]
    assert "Das Modul hat für diese Gruppe keine Werte gesendet." in text(card)
    assert "nur angezeigt" not in text(card)
    action = card.select_one("a")
    assert action is not None and action.get_text(strip=True) == "Ansehen"
