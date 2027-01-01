"""Shell, page list, navigation and overview (MF-03, MF-04, MF-06, MF-07, MF-46, RE-71).

ME-01, ME-40, ME-41, PLT-71. The area renders every page in the kit's shell,
lists its pages in `ui/pages.yaml`, shows the modules of the catalog as tiles
and "Meine Aufgaben" through the kit's collector. All checks run against
stand-ins; the browser checks of the kit (K5) are listed in the pull request.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import papaia_kit
import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from papaia_kit import contract_dir, ui_dist_dir
from papaia_kit.catalog import content_hash
from papaia_kit.ui import normalize_shell
from papaia_kit.ui.glossary import load_glossary
from papaia_kit.ui.pages import load_part
from papaia_kit.ui.runtime import RenderedNode, check_rendered
from papaia_kit.ui.words import find_replaced

from app.core.registry import RegistryCache
from app.i18n import ngettext_for
from app.i18n.catalog import entries
from app.routers import (
    activity,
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
)
from app.shell import render_input
from app.version import read_version
from app.web import MAX_NAV_GROUPS, frame_nav
from conftest import World, audit_rows, csrf, sign_in
from standins.idp import PEOPLE

KIT_VERSION = papaia_kit.__version__

ROOT = Path(__file__).resolve().parent.parent
SHELL = contract_dir() / "shell"
INPUTS = sorted((SHELL / "inputs").glob("*.json"))
# A synthetic mark of the invented "Musterfirma": a letter on a rounded tile, two colours.
LOGO = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    b'<rect width="32" height="32" rx="7" fill="#1f4e79"/>'
    b'<path d="M8 23V9h3.2l4.8 7 4.8-7H24v14h-3.4v-8.4L16 21l-4.6-6.4V23z" fill="#ffffff"/>'
    b"</svg>"
)
ANNA_ROLES = ("flow-member", "assist-member", "user")
CONTACT = "IT-Service Musterfirma"
TASKS = [
    {
        "format": "papaia.task-item/1",
        "id": "flow:run:42:run_approval",
        "source": "flow",
        "kind": "run_approval",
        "title": {"de": "Urlaubsantrag Cem freigeben", "en": "Approve leave request Cem"},
        "href": "/runs/42",
        "due_at": "2026-11-23T09:00:00+01:00",
    },
    {
        "format": "papaia.task-item/1",
        "id": "flow:run:43:run_approval",
        "source": "flow",
        "kind": "run_approval",
        "title": {"de": "Rechnung Y prüfen", "en": "Check invoice Y"},
        "href": "/runs/43",
        "due_at": None,
    },
]


# -- catalog of the reference system --------------------------------------------------


def surface(sid: str, title: str, order: int, roles: list[str], **extra: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": sid,
        # The assistant's surface `assistant` belongs to the add-on papaia-assist.
        "provider": "papaia-assist" if sid == "assistant" else f"papaia-{sid}",
        "version": "1.0.0",
        "kind": "ui",
        "title": {"de": title, "en": title},
        "identity": ["person"],
        "trust": "platform",
        "state": extra.pop("state", "running"),
        "ui": [
            {
                "id": sid,
                "title": {"de": title, "en": "My area" if sid == "me" else title},
                "icon": "assistant" if sid == "assistant" else sid,
                "order": order,
                "public_url": f"https://{sid}.example.test/",
                "visible_for_roles": roles,
                "opens_in": "new_tab" if sid == "chat" else "same_tab",
                **extra,
            }
        ],
    }
    entry["content_hash"] = content_hash(entry)
    return entry


def rehashed(entry: dict[str, Any]) -> dict[str, Any]:
    entry = {k: v for k, v in entry.items() if k != "content_hash"}
    return {**entry, "content_hash": content_hash(entry)}


def task_source(sid: str, audience: str, host: str) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "id": sid,
        "provider": f"core:{sid.split('.', maxsplit=1)[0]}",
        "version": "1.0.0",
        "kind": "rest",
        "title": {"de": "Aufgaben", "en": "Tasks"},
        "identity": ["person"],
        "trust": "platform",
        "state": "running",
        "address": f"http://{host}:8080",
        "audience": audience,
    }
    entry["content_hash"] = content_hash(entry)
    return entry


SURFACES = {
    "chat": surface(
        "chat",
        "Chat",
        10,
        [],
        summary={
            "de": "Freies Gespräch mit dem Sprachmodell.",
            "en": "Free conversation with the language model.",
        },
    ),
    "studio": surface("studio", "Studio", 20, ["studio-member"]),
    "data": surface("data", "Data", 30, ["data-member"]),
    "flow": surface(
        "flow",
        "Flow",
        40,
        ["flow-member"],
        summary={"de": "Abläufe starten und freigeben.", "en": "Start and approve workflows."},
        example={"de": "Urlaubsantrag stellen.", "en": "Request leave."},
    ),
    "assistant": surface("assistant", "Assistant", 50, ["assist-member"]),
    "me": surface("me", "Mein Bereich", 60, []),
    "manager": surface("manager", "Manager", 90, ["papaia-admin"]),
}


def write_catalog(
    config_dir: Path,
    *,
    without: tuple[str, ...] = (),
    extra: tuple[dict[str, Any], ...] = (),
    stopped: tuple[str, ...] = (),
) -> Path:
    services = [
        rehashed({**s, "state": "stopped"}) if sid in stopped else s
        for sid, s in SURFACES.items()
        if sid not in without
    ]
    services += list(extra)
    if "flow" not in without:
        services.append(task_source("flow.tasks", "flow", "flow-tasks"))
    services.append(task_source("data.tasks", "papaia-data", "data-tasks"))
    doc = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-22T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": services,
        "models": [],
        "branding": {
            "name": "Musterfirma",
            "suffix": "Testinstallation",
            "logo_sha256": hashlib.sha256(LOGO).hexdigest(),
            "contact": {"name": CONTACT},
        },
    }
    platform = config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    (platform / "brand-logo").write_bytes(LOGO)
    path = platform / "services.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def tasks_app(seen: list[dict[str, str]]) -> FastAPI:
    app = FastAPI()

    @app.get("/api/v1/me/tasks")
    async def tasks(authorization: str = "") -> JSONResponse:
        return JSONResponse({"format": "papaia.task-item/1", "tasks": TASKS})

    @app.get("/api/v1/me/tasks/summary")
    async def summary() -> JSONResponse:
        return JSONResponse({"open": 2, "overdue": 0, "revision": "r1"})

    @app.middleware("http")
    async def record(request: Any, call_next: Any) -> Any:
        seen.append(
            {
                "path": request.url.path,
                "correlation_id": request.headers.get("x-papaia-correlation-id", ""),
                "bearer": request.headers.get("authorization", "").startswith("Bearer "),
            }
        )
        return await call_next(request)

    return app


@pytest.fixture
def anna_roles() -> Iterator[None]:
    PEOPLE["anna"].roles = ANNA_ROLES
    try:
        yield
    finally:
        PEOPLE["anna"].roles = ()


@pytest.fixture
def task_calls(world: World) -> list[dict[str, str]]:
    seen: list[dict[str, str]] = []
    world.net.add("flow-tasks", tasks_app(seen))
    world.net.down.add("data-tasks")
    return seen


@pytest.fixture
def platform(world: World, anna_roles: None, task_calls: list[dict[str, str]]) -> Path:
    return write_catalog(world.config_dir)


def page(client: TestClient, path: str) -> BeautifulSoup:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def kit_lock_version() -> str:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version: str = lock["version"]
    return version


PAGES = [
    "/",
    "/data",
    "/activity",
    "/search",
    "/help",
    "/m/flow/notifications",
    "/notifications",
]


# -- shell ------------------------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders_in_the_kit_shell(
    client: TestClient, world: World, platform: Path, path: str
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, path)
    zones = [z["data-pk-zone"] for z in doc.select("[data-pk-zone]")]
    assert zones == ["brand", "switcher", "nav", "footer", "page-header"]
    assert len(doc.find_all("h1")) == 1
    assert len(doc.find_all("main")) == 1
    assert doc.find("main")["id"] == "pk-main"
    first = doc.find(["a", "button", "input", "select", "textarea", "summary"])
    assert first is not None and "pk-skip" in (first.get("class") or [])
    assert doc.find("meta", attrs={"name": "papaia-kit"})["content"] == kit_lock_version()
    sheets = [link["href"] for link in doc.find_all("link", rel="stylesheet")]
    assert sheets[0] == f"/_kit/{KIT_VERSION}/css/papaia-kit.css"
    title = doc.find("title").get_text()
    assert title.endswith(" – Mein Bereich – Musterfirma")
    assert title.startswith(doc.find("h1").get_text(strip=True) + " – ")
    assert not doc.select("script:not([src])"), "no inline script (CSP)"


@pytest.mark.parametrize("source", INPUTS, ids=[p.stem for p in INPUTS])
def test_markup_matches_the_kit_reference_outputs(source: Path) -> None:
    # K3: the area renders every reference input as its own module through its
    # own templates; the normalised document equals the kit's expected output.
    html = render_input(json.loads(source.read_text(encoding="utf-8")))
    expected = (SHELL / "expected" / f"{source.stem}.html").read_text(encoding="utf-8")
    assert normalize_shell(html) == expected


def test_switcher_lists_exactly_the_visible_modules(
    client: TestClient, world: World, platform: Path
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/")
    entries_ = [a.get_text(" ", strip=True) for a in doc.select("details.pk-switcher li a")]
    assert entries_ == ["Chat (öffnet in neuem Tab)", "Flow", "Assistant", "Mein Bereich"]
    current = doc.select_one('details.pk-switcher a[aria-current="page"]')
    assert current is not None and current["href"] == "https://me.example.test/"
    brand = doc.select_one(".pk-brand a")
    # The start page of the area itself (kit 0.4.0, shell.md section 4).
    assert brand["href"] == "/"
    assert brand["aria-label"] == "Musterfirma Testinstallation, Übersicht"
    # WCAG 2.5.3 (label in name): the accessible name starts with the visible text.
    assert brand["aria-label"].startswith(brand.get_text(" ", strip=True) + ", ")
    assert doc.select_one("img.pk-brand-logo")["src"].startswith("/_kit/brand/logo?v=")


def test_the_frame_names_the_product_and_both_releases(
    client: TestClient, world: World, platform: Path
) -> None:
    """Kit 0.4.0, shell.md sections 13 and 14: the version line ends with the area's own
    release; an installation with a name of its own shows that name alone."""
    sign_in(client, world.idp, "anna")
    doc = page(client, "/")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    assert doc.select_one("p.pk-version").get_text(strip=True).endswith(f"Me {version}")
    assert doc.select_one(".pk-brand-product") is None


def test_the_release_comes_from_the_project_file_alone(tmp_path: Path) -> None:
    own, other = tmp_path / "own.toml", tmp_path / "other.toml"
    own.write_text('[project]\nname = "papaia-me"\nversion = "9.8.7"\n', encoding="utf-8")
    other.write_text('[project]\nname = "another"\nversion = "1.0.0"\n', encoding="utf-8")
    broken = tmp_path / "broken.toml"
    broken.write_text("[project", encoding="utf-8")
    assert read_version((tmp_path / "missing.toml", broken, other, own)) == "9.8.7"
    assert read_version((other,)) is None


def test_navigation_follows_the_frame(client: TestClient, world: World, platform: Path) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/data")
    nav = doc.select_one("nav.pk-nav")
    rows = [(a.get_text(" ", strip=True), a["href"]) for a in nav.select("a")]
    assert rows[0] == ("Übersicht", "/")
    groups = {
        h.get_text(strip=True): [
            (a.get_text(" ", strip=True), a["href"])
            for a in nav.select(f'ul[aria-labelledby="{h["id"]}"] a')
        ]
        for h in nav.select("h2")
    }
    # The area's own pages first, help included; then the settings for every module;
    # then one group per module, named by the module (#83).
    assert list(groups)[:2] == ["Mein Bereich", "Einstellungen für alle Module"]
    assert groups["Mein Bereich"] == [
        ("Meine Daten", "/data"),
        ("In meinem Namen", "/delegations"),
        ("Meine Anbindungen", "/integrations"),
        ("Aktivität", "/activity"),
        ("Suchen", "/search"),
        ("Konto", "/account"),
        ("Hilfe", "/help"),
    ]
    assert groups["Einstellungen für alle Module"] == [
        ("Sprache und Erscheinungsbild", "/groups/platform"),
        ("Benachrichtigungen", "/notifications"),
    ]
    # Named like the row above it, Flow's group carries the module's name.
    assert ("Flow-Benachrichtigungen", "/m/flow/notifications") in groups["Flow"]
    assert ("Vertretung", "/m/flow/deputies") in groups["Flow"]
    assert not [label for label, _href in rows if ": " in label]
    # Every row has a symbol of the kit's sprite: one without would hide them all in the
    # open sidebar (shell.md section 15).
    assert len(nav.select("svg[data-pk-nav-symbol]")) == len(rows)
    assert not nav.select(".pk-nav-mark")
    assert [a["href"] for a in nav.select('a[aria-current="page"]')] == ["/data"]
    account = [li.get_text(" ", strip=True) for li in doc.select("details.pk-account > ul > li")]
    assert [a.split(" ")[0] for a in account] == ["Sprache", "Mein", "Hilfe", "Abmelden"]
    crumbs = [li.get_text(strip=True) for li in doc.select("nav.pk-breadcrumb li")]
    assert crumbs == ["Übersicht", "Meine Daten"]


def test_without_a_catalog_the_frame_carries_its_own_name(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/")
    assert doc.select_one("div.pk-switcher") is not None
    assert doc.find("title").get_text().endswith(" – Mein Bereich – Fidonis AI Plattform")


# -- overview ---------------------------------------------------------------------------


def test_overview_shows_a_tile_per_visible_module_and_greys_the_others(
    client: TestClient, world: World, platform: Path
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/")
    assert doc.find("h1").get_text(strip=True) == "Übersicht"
    modules = doc.select_one('section[aria-labelledby="modules"]')
    tiles = {
        next(t.select_one("h3").stripped_strings): t for t in modules.select("li[data-me-tile]")
    }
    # Mein Bereich is the page itself and has no tile of its own.
    assert list(tiles) == ["Chat", "Flow", "Assistant", "Studio", "Data"]
    flow = tiles["Flow"]
    assert flow["data-me-tile"] == "open"
    assert flow.select_one("a")["href"] == "https://flow.example.test/"
    assert "Abläufe starten und freigeben." in flow.get_text()
    assert "Urlaubsantrag stellen." in flow.get_text()
    assert tiles["Chat"].select_one("a")["target"] == "_blank"
    for name in ("Studio", "Data"):
        tile = tiles[name]
        assert tile["data-me-tile"] == "no_access"
        assert tile.select_one("a") is None
        assert f"Zugang erhalten Sie über {CONTACT}." in tile.get_text()
    assert "Manager" not in tiles
    # Settings per module and "Meine Daten" stay below the tiles (ME-01-A1).
    # The welcome of the first visit stands above them with its own heading (MF-06).
    headings = [
        next(h.stripped_strings)
        for h in doc.select("main h2")
        if h.find_parent(class_="pk-welcome") is None
    ]
    assert headings == ["Module", "Meine Aufgaben", "Einstellungen"]
    cards = [next(h.stripped_strings) for h in doc.select("main article.pk-card h3")]
    assert "Was die Plattform über mich weiß" in cards


# An add-on's surface (the document archive): not one of the core modules.
ARCHIVE = surface(
    "archive",
    "Archiv",
    35,
    ["paperless-user"],
    summary={"de": "Dokumente ablegen und finden.", "en": "File and find documents."},
)


def overview_tiles(client: TestClient) -> dict[str, Any]:
    doc = page(client, "/")
    modules = doc.select_one('section[aria-labelledby="modules"]')
    return {
        next(t.select_one("h3").stripped_strings): t for t in modules.select("li[data-me-tile]")
    }


@pytest.mark.concept("PLT-66")
def test_an_add_on_surface_is_a_tile_for_a_person_with_its_role(
    client: TestClient, world: World, platform: Path
) -> None:
    write_catalog(world.config_dir, extra=(ARCHIVE,))
    PEOPLE["anna"].roles = (*ANNA_ROLES, "paperless-user")
    sign_in(client, world.idp, "anna")
    tiles = overview_tiles(client)
    # Open tiles by `order`: the archive (35) stands between Chat (10) and Flow (40).
    assert list(tiles) == ["Chat", "Archiv", "Flow", "Assistant", "Studio", "Data"]
    archive = tiles["Archiv"]
    assert archive["data-me-tile"] == "open"
    assert archive.select_one("a")["href"] == "https://archive.example.test/"
    assert "Dokumente ablegen und finden." in archive.get_text()


@pytest.mark.concept("PLT-66")
def test_an_add_on_surface_without_the_role_is_greyed(
    client: TestClient, world: World, platform: Path
) -> None:
    write_catalog(world.config_dir, extra=(ARCHIVE,))
    sign_in(client, world.idp, "anna")
    tiles = overview_tiles(client)
    assert list(tiles) == ["Chat", "Flow", "Assistant", "Studio", "Data", "Archiv"]
    archive = tiles["Archiv"]
    assert archive["data-me-tile"] == "no_access"
    assert archive.select_one("a") is None
    assert f"Zugang erhalten Sie über {CONTACT}." in archive.get_text()


def test_without_the_add_on_there_is_no_tile_and_no_error(
    client: TestClient, world: World, platform: Path
) -> None:
    sign_in(client, world.idp, "anna")
    assert "Archiv" not in overview_tiles(client)


@pytest.mark.concept("PLT-66")
def test_a_stopped_module_has_the_kits_stopped_tile(
    client: TestClient, world: World, platform: Path
) -> None:
    write_catalog(world.config_dir, stopped=("flow", "studio"))
    sign_in(client, world.idp, "anna")
    tiles = overview_tiles(client)
    # Anna holds the role of Flow: stopped. She lacks the role of Studio: no access.
    assert list(tiles) == ["Chat", "Assistant", "Flow", "Studio", "Data"]
    flow = tiles["Flow"]
    assert flow["data-me-tile"] == "stopped"
    assert flow.select_one("a") is None
    assert "Flow ist gerade nicht erreichbar." in flow.get_text(" ", strip=True)
    assert tiles["Studio"]["data-me-tile"] == "no_access"


def test_the_tile_builder_names_no_module() -> None:
    source = (ROOT / "src/app/routers/pages.py").read_text(encoding="utf-8")
    builder = source[source.index("def module_tiles(") : source.index("# -- help")]
    for sid in ("chat", "studio", "data", "flow", "assistant"):
        assert f'"{sid}"' not in builder


def test_a_module_left_out_of_the_catalog_disappears_without_restart(
    client: TestClient, world: World, platform: Path
) -> None:
    now = [0.0]
    client.app.state.registry = RegistryCache(  # type: ignore[attr-defined]
        world.settings.registry_path, platform, clock=lambda: now[0]
    )
    sign_in(client, world.idp, "anna")
    before = page(client, "/")
    write_catalog(world.config_dir, without=("flow",))
    now[0] += 31
    after = page(client, "/")

    def tiles(doc: BeautifulSoup) -> list[str]:
        return [
            next(h.stripped_strings) for h in doc.select('section[aria-labelledby="modules"] h3')
        ]

    def switcher(doc: BeautifulSoup) -> list[str]:
        return [a.get_text(" ", strip=True) for a in doc.select("details.pk-switcher li a")]

    assert "Flow" in tiles(before) and "Flow" not in tiles(after)
    assert [t for t in tiles(before) if t != "Flow"] == tiles(after)
    assert [s for s in switcher(before) if s != "Flow"] == switcher(after)


def _render_without(world: World, module: str, surface_id: str) -> None:
    """The installer's step after deactivating a module: catalog and registry rendered anew."""
    write_catalog(world.config_dir, without=(surface_id,))
    path = world.settings.registry_path
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"] = [m for m in raw["modules"] if m["module"] != module]
    # The core writes the registry as JSON (contract 1.3).
    path.write_text(json.dumps(raw), encoding="utf-8")


def _overview(doc: BeautifulSoup) -> dict[str, Any]:
    return {
        "tiles": [
            next(h.stripped_strings) for h in doc.select('section[aria-labelledby="modules"] h3')
        ],
        "switcher": [a.get_text(" ", strip=True) for a in doc.select("details.pk-switcher li a")],
        "nav": [(a.get_text(" ", strip=True), a["href"]) for a in doc.select("nav.pk-nav a")],
        # Every settings card with its whole markup: "unchanged" means the same card.
        "cards": {
            str(card["aria-labelledby"]): str(card)
            for card in doc.select('section[aria-labelledby="settings"] article.pk-card')
        },
    }


@pytest.mark.concept("ME-01-A2")
def test_me_01_a2_a_module_removed_and_rendered_again_leaves_me_and_the_rest_unchanged(
    client: TestClient, world: World, platform: Path
) -> None:
    """ME-01-A2: deactivated through the installer and rendered again, the module is gone
    from every place of the overview; all other modules show as before, and the running
    area needed no restart, no new build and no change of its own settings."""
    app_settings = client.app.state.settings  # type: ignore[attr-defined]
    now = [0.0]
    client.app.state.registry = RegistryCache(  # type: ignore[attr-defined]
        world.settings.registry_path, platform, clock=lambda: now[0]
    )
    sign_in(client, world.idp, "anna")
    before = _overview(page(client, "/"))
    assert "Flow" in before["tiles"] and "Flow" in before["switcher"]
    assert any(href.startswith("/m/flow/") for _label, href in before["nav"])
    assert any(key.startswith("tile-flow") for key in before["cards"])
    assert client.get("/m/flow/notifications").status_code == 200

    _render_without(world, "flow", "flow")
    now[0] += 31
    after = _overview(page(client, "/"))

    assert "Flow" not in after["tiles"] and "Flow" not in after["switcher"]
    assert not [href for _label, href in after["nav"] if href.startswith("/m/flow/")]
    assert not [key for key in after["cards"] if key.startswith("tile-flow")]
    assert client.get("/m/flow/notifications").status_code == 404
    data = page(client, "/data")
    assert data.find("h3", string="Flow") is None
    # All the others are unchanged, card for card.
    assert after["tiles"] == [t for t in before["tiles"] if t != "Flow"]
    assert after["switcher"] == [s for s in before["switcher"] if s != "Flow"]
    assert after["nav"] == [r for r in before["nav"] if not r[1].startswith("/m/flow/")]
    # "Was die Plattform über mich weiß" counts the modules with settings: one less now.
    assert "Einstellungen aus 3 Modulen." in before["cards"].pop("tile-data")
    assert "Einstellungen aus 2 Modulen." in after["cards"].pop("tile-data")
    assert after["cards"] == {
        k: v for k, v in before["cards"].items() if not k.startswith("tile-flow")
    }
    assert client.get("/m/assist/assistant").status_code == 200
    # The same running area, with the settings it started with (frozen).
    assert client.app.state.settings is app_settings  # type: ignore[attr-defined]


def test_my_tasks_come_from_the_kit_collector_with_one_count(
    client: TestClient, world: World, platform: Path, task_calls: list[dict[str, str]]
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/")
    block = doc.select_one('section[aria-labelledby="tasks"]')
    assert block.select_one("[data-me-count]").get_text(strip=True) == "2"
    links = [(a.get_text(strip=True), a["href"]) for a in block.select("li a")]
    assert links == [
        ("Urlaubsantrag Cem freigeben", "https://flow.example.test/runs/42"),
        ("Rechnung Y prüfen", "https://flow.example.test/runs/43"),
    ]
    hint = block.select_one('[role="status"]').get_text(" ", strip=True)
    assert hint == (
        "Data ist gerade nicht erreichbar. Aufgaben aus Data sind gerade nicht abrufbar."
    )
    # One exchange per source for exactly its audience, the two routes, nothing else.
    assert [c["path"] for c in task_calls] == ["/api/v1/me/tasks", "/api/v1/me/tasks/summary"]
    assert all(c["bearer"] and c["correlation_id"] for c in task_calls)
    audiences = [e["audience"] for e in world.idp.exchanges]
    assert "flow" in audiences and "papaia-data" in audiences


def test_a_module_without_the_persons_role_is_not_asked_for_tasks(
    client: TestClient, world: World, platform: Path, task_calls: list[dict[str, str]]
) -> None:
    """Data's surface needs `data-member`, which Anna does not hold: no exchange for its
    audience, no call and no "not reachable" line; Flow's tasks are there as always."""
    doc = json.loads(platform.read_text(encoding="utf-8"))
    doc["services"] = [
        rehashed({**s, "provider": "papaia-data"}) if s["id"] == "data.tasks" else s
        for s in doc["services"]
    ]
    platform.write_text(json.dumps(doc), encoding="utf-8")
    sign_in(client, world.idp, "anna")
    block = page(client, "/").select_one('section[aria-labelledby="tasks"]')
    assert block.select_one("[data-me-count]").get_text(strip=True) == "2"
    assert block.select_one('[role="status"]') is None
    assert task_calls
    assert "papaia-data" not in [e["audience"] for e in world.idp.exchanges]


def test_under_kritis_a_source_without_https_is_not_asked(
    client: TestClient, world: World, platform: Path, task_calls: list[dict[str, str]]
) -> None:
    """The exchanged token of the person never travels in clear text under `kritis`."""
    sign_in(client, world.idp, "anna")
    state = client.app.state  # type: ignore[attr-defined]
    state.settings = dataclasses.replace(state.settings, security_profile="kritis")
    block = page(client, "/").select_one('section[aria-labelledby="tasks"]')
    assert block.select_one("[data-me-count]").get_text(strip=True) == "0"
    hint = block.select_one('[role="status"]').get_text(" ", strip=True)
    assert "Aufgaben aus Flow sind gerade nicht abrufbar." in hint
    assert task_calls == []


def test_without_task_sources_the_block_says_so(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    block = page(client, "/").select_one('section[aria-labelledby="tasks"]')
    assert block.select_one("[data-me-count]").get_text(strip=True) == "0"
    assert "Keine offenen Aufgaben." in block.get_text()


def _with_unknown_field_type(world: World) -> None:
    """Flow's notifications group gets a field of a type the area has no form for."""
    path = world.settings.registry_path
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    flow = next(m for m in raw["modules"] if m["module"] == "flow")
    flow["groups"][0]["settings"].append(
        {"key": "colour", "type": "colour_picker", "title": {"de": "Farbe", "en": "Colour"}}
    )
    path.write_text(json.dumps(raw), encoding="utf-8")


@pytest.mark.concept("ME-17-A2")
def test_an_unknown_field_type_shows_the_group_read_only_with_a_link_into_the_add_on(
    client: TestClient, world: World, platform: Path
) -> None:
    _with_unknown_field_type(world)
    sign_in(client, world.idp, "anna")
    doc = page(client, "/m/flow/notifications")
    fieldset = doc.select_one("fieldset#group-notifications")
    assert fieldset is not None and fieldset.has_attr("disabled")
    note = doc.select_one("#foreign-type")
    assert note is not None and note.get("role") == "status"
    assert "nur angezeigt" in note.get_text()
    link = note.find("a")
    assert link is not None and link["href"] == "https://flow.example.test/"
    assert link.get_text(strip=True) == "Flow öffnen"
    # Saving is refused on the server as well; the module is not called.
    r = client.post(
        "/m/flow/notifications",
        data={"csrf_token": csrf(client, "/m/flow/notifications"), "_action": "save"},
    )
    assert r.status_code != 303  # noqa: PLR2004
    assert not [s for s in world.flow.seen if s.method == "PUT"]
    # The other groups of the module and of the other modules stay usable.
    for path, group in (("/m/flow/deputies", "deputies"), ("/m/assist/assistant", "assistant")):
        other = page(client, path)
        assert other.select_one("#foreign-type") is None
        assert not other.select_one(f"fieldset#group-{group}").has_attr("disabled")


@pytest.mark.concept("ME-17-A2")
def test_without_a_surface_of_the_module_the_note_names_it_without_a_link(
    client: TestClient, world: World, platform: Path
) -> None:
    write_catalog(world.config_dir, without=("flow",))
    _with_unknown_field_type(world)
    sign_in(client, world.idp, "anna")
    note = page(client, "/m/flow/notifications").select_one("#foreign-type")
    assert note is not None and note.find("a") is None
    assert "in Abläufe" in note.get_text()


def test_search_finds_a_group_by_its_title(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/search?q=Vertretung")
    hrefs = [a["href"] for a in doc.select("main li a")]
    assert "/m/flow/deputies" in hrefs


# -- help, sign-out, terms ---------------------------------------------------------------

HELP_TERMS = (
    "gedaechtnis",
    "erinnerung",
    "benachrichtigungskanal",
    "anbindung",
    "zugangskonto",
    "vollmacht",
    "vertretung",
    "aktivitaet",
    "aufgabe",
)


@pytest.mark.parametrize("lang", ["de", "en"])
def test_help_lists_the_terms_of_the_glossary(
    client: TestClient, world: World, platform: Path, lang: str
) -> None:
    sign_in(client, world.idp, "anna")
    client.post("/_kit/language", data={"pk_csrf": token(client), "language": lang})
    doc = page(client, "/help")
    glossary = load_glossary()
    terms = {
        dt.get_text(strip=True): dt.find_next_sibling("dd").get_text(strip=True)
        for dt in doc.select("main dl dt")
    }
    for term_id in HELP_TERMS:
        part = glossary.by_id[term_id].lang(lang)
        assert terms[part.term] == part.definition
    assert CONTACT in doc.get_text()
    assert doc.find("h1").get_text(strip=True) == (
        "Hilfe zu Mein Bereich" if lang == "de" else "Help for My area"
    )


def test_sign_out_ends_on_the_kit_page(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/auth/logout", data={"pk_csrf": token(client)})
    assert r.status_code == 303
    assert r.headers["location"] == "/_kit/signed-out"
    doc = page(client, "/_kit/signed-out")
    assert doc.find("h1").get_text(strip=True) == "Abgemeldet"
    assert "Schließen Sie das Browserfenster" in doc.get_text()
    old = client.get("/auth/signed-out")
    assert old.status_code == 308
    assert old.headers["location"] == "/_kit/signed-out"


def test_texts_of_the_area_use_the_glossary_words() -> None:
    # ME-40-A1/A2 (W1): no replaced word in the catalogue of the area, in either language.
    findings = []
    for source, german in entries("de").items():
        for text, lang in ((german, "de"), (source, "en")):
            for hit in find_replaced(text, "text", (lang,), address=lang == "de"):
                findings.append((lang, text[:60], hit.match))
    assert findings == []


@pytest.mark.parametrize("lang", ["de", "en"])
def test_frame_words_are_those_of_the_glossary(
    client: TestClient, world: World, platform: Path, lang: str
) -> None:
    # ME-40-A2 (L2): the mandatory places read like the glossary.
    sign_in(client, world.idp, "anna")
    client.post("/_kit/language", data={"pk_csrf": token(client), "language": lang})
    doc = page(client, "/")
    nodes = [
        RenderedNode(
            doc.select_one('details.pk-account a[href="https://me.example.test/"]').get_text(
                strip=True
            ),
            "mein_bereich",
        ),
        RenderedNode(
            doc.select_one('details.pk-account a[href="/help"]').get_text(strip=True), "hilfe"
        ),
        RenderedNode(doc.select_one(".pk-language summary").get_text(strip=True), "sprache"),
        RenderedNode(doc.select_one("nav.pk-nav a").get_text(strip=True), "uebersicht"),
        RenderedNode(doc.select_one("nav.pk-nav").get("aria-label", ""), "module_title"),
    ]
    # The area's own rows; group titles are the modules' texts and checked there.
    nodes += [RenderedNode(h.get_text(strip=True)) for h in doc.select("nav.pk-nav h2")]
    nodes += [
        RenderedNode(a.get_text(" ", strip=True))
        for a in doc.select("nav.pk-nav a")
        if not a["href"].startswith("/m/")
    ]
    assert check_rendered(nodes, lang, module="me") == []


@pytest.mark.parametrize("path", PAGES)
def test_english_pages_show_no_german_text_and_german_pages_no_english(
    client: TestClient, world: World, platform: Path, path: str
) -> None:
    # ME-40-A3: no text of the interface appears in the other language or as a key.
    german = {en: de for en, de in entries("de").items() if en != de}
    sign_in(client, world.idp, "anna")
    shown: dict[str, set[str]] = {}
    for lang in ("de", "en"):
        client.post("/_kit/language", data={"pk_csrf": token(client), "language": lang})
        doc = page(client, path)
        shown[lang] = {s.strip() for s in doc.stripped_strings}
    assert not shown["de"] & set(german), "English source text on a German page"
    assert not shown["en"] & set(german.values()), "German text on an English page"


# -- kit routes and assets ---------------------------------------------------------------


def token(client: TestClient) -> str:
    doc = BeautifulSoup(client.get("/").text, "html.parser")
    return str(doc.select_one('input[name="pk_csrf"]')["value"])


def test_appearance_sidebar_and_language_are_set_through_the_kit_forms(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    sign_in(client, world.idp, "anna")
    csrf = token(client)
    back = {"referer": "https://me.test/data"}
    r = client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"}, headers=back)
    assert (r.status_code, r.headers["location"]) == (303, "/data")
    r = client.post("/_kit/sidebar", data={"pk_csrf": csrf, "sidebar": "collapsed"})
    assert (r.status_code, r.headers["location"]) == (303, "/")
    r = client.post("/_kit/language", data={"pk_csrf": csrf, "language": "en"})
    assert r.status_code == 303
    doc = page(client, "/")
    assert doc.find("html")["data-theme"] == "dark"
    assert doc.find("html")["lang"] == "en"
    assert doc.select_one(".pk-shell")["data-pk-sidebar"] == "collapsed"
    operations = [row["operation"] for row in audit_rows(caplog) if row.get("result") == "allowed"]
    assert {"appearance", "sidebar", "language"} <= set(operations)
    client.post("/_kit/language", data={"pk_csrf": csrf, "language": "browser"})
    assert page(client, "/").find("html")["lang"] == "de"


@pytest.mark.parametrize(
    ("route", "data"),
    [
        ("/_kit/appearance", {"appearance": "purple"}),
        ("/_kit/sidebar", {"sidebar": "wide"}),
        ("/_kit/language", {"language": "fr"}),
        ("/_kit/language", {"language": "en", "extra": "x"}),
    ],
)
def test_kit_forms_refuse_unknown_values(
    client: TestClient, world: World, route: str, data: dict[str, str]
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post(route, data={"pk_csrf": token(client), **data})
    assert r.status_code == 400


@pytest.mark.parametrize("route", ["/_kit/appearance", "/_kit/sidebar", "/_kit/language"])
def test_kit_forms_need_the_form_token_and_a_session(
    client: TestClient, world: World, route: str
) -> None:
    value = {"/_kit/appearance": "dark", "/_kit/sidebar": "collapsed", "/_kit/language": "en"}
    name = route.rsplit("/", 1)[1]
    r = client.post(route, data={name: value[route]})
    assert r.status_code == 303 and r.headers["location"].startswith("/auth/login")
    sign_in(client, world.idp, "anna")
    r = client.post(route, data={"pk_csrf": "wrong-token-0000000000", name: value[route]})
    assert r.status_code == 403


def test_a_foreign_referer_is_not_followed(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post(
        "/_kit/sidebar",
        data={"pk_csrf": token(client), "sidebar": "pinned"},
        headers={"referer": "https://evil.test/x"},
    )
    assert r.headers["location"] == "/"


def test_kit_assets_come_from_the_vendored_kit(client: TestClient) -> None:
    for name in ("css/papaia-kit.css", "js/shell.js", "icons/sprite.svg"):
        r = client.get(f"/_kit/{KIT_VERSION}/{name}")
        assert r.status_code == 200, name
        assert r.content == (ui_dist_dir() / name).read_bytes()
    font = next((ui_dist_dir() / "fonts").glob("*.woff2"))
    assert client.get(f"/_kit/{KIT_VERSION}/fonts/{font.name}").status_code == 200
    for bad in (
        "/_kit/0.0.1/css/papaia-kit.css",
        f"/_kit/{KIT_VERSION}/keycloak/papaia/theme.properties",
        f"/_kit/{KIT_VERSION}/css/..%2F..%2FSHA256SUMS",
        f"/_kit/{KIT_VERSION}/css/missing.css",
    ):
        assert client.get(bad).status_code == 404, bad


def test_the_logo_is_served_only_with_its_digest(client: TestClient, world: World) -> None:
    platform = write_catalog(world.config_dir)
    r = client.get("/_kit/brand/logo")
    assert r.status_code == 200
    assert r.content == LOGO
    assert r.headers["content-type"].startswith("image/svg+xml")
    (platform.parent / "brand-logo").write_bytes(LOGO + b" ")
    assert client.get("/_kit/brand/logo").status_code == 404


# -- design values and page list ---------------------------------------------------------

COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|rgba|hsl|hsla|oklch)\(")


def test_the_area_keeps_no_copy_of_the_design_values() -> None:
    # ME-41-A1: colours, fonts, radii and borders come from the kit's stylesheet.
    own = [p for p in (ROOT / "src").rglob("*") if p.suffix in {".css", ".woff2", ".woff"}]
    assert [p.name for p in own if p.suffix != ".css"] == []
    for sheet in own:
        text = sheet.read_text(encoding="utf-8")
        assert not COLOUR.search(text), sheet
        assert "@font-face" not in text
        for prop in ("font-family", "border-radius", "color", "background"):
            for value in re.findall(rf"(?<![\w-]){prop}\s*:\s*([^;]+);", text):
                assert value.strip().startswith(("var(--pk-", "inherit", "transparent", "none")), (
                    sheet,
                    prop,
                    value,
                )


def shape(path: str) -> str:
    return re.sub(r"\{[a-z_]+\}", "{}", path)


def test_pages_yaml_is_a_valid_part_of_the_page_list() -> None:
    part = load_part((ROOT / "ui" / "pages.yaml").read_bytes())
    assert part["module"] == "me"
    known = {
        shape(r.path)
        for m in (
            activity,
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
        )
        for r in m.router.routes
        if hasattr(r, "path")
    }
    paths = [row["path"] for row in part["pages"] if "path" in row]
    assert {"/", "/help", "/search", "/data", "/_kit/signed-out"} <= set(paths)
    for path in paths:
        if path == "/_kit/specimen":
            # The specimen page and its contract come with the kit's UI
            # conformance; the kit requires the row in every part.
            continue
        assert shape(path) in known, path
    for way in part["leitweg"]:
        for step in way["steps"]:
            assert step["path"] in paths


def test_module_groups_beyond_the_frames_limit_share_the_last_group() -> None:
    modules = [
        SimpleNamespace(
            module=f"m{i}",
            title={"de": f"Modul {i}", "en": f"Module {i}"},
            groups=[
                SimpleNamespace(
                    id="g", title={"de": "Gruppe", "en": "Group"}, collection=False, role=None
                )
            ],
        )
        for i in range(15)
    ]
    request = SimpleNamespace(url=SimpleNamespace(path="/"))
    session = SimpleNamespace(hidden_modules=set(), hidden_groups=set())
    nav = frame_nav(request, SimpleNamespace(modules=modules), session, "de")
    groups = nav["groups"]
    assert len(groups) == MAX_NAV_GROUPS
    assert [g["label"] for g in groups[2:-1]] == [f"Modul {i}" for i in range(9)]
    assert groups[-1]["label"] == "Weitere Einstellungen der Module"
    assert [i["label"] for i in groups[-1]["items"]] == [f"Modul {i}: Gruppe" for i in range(9, 15)]


@pytest.mark.parametrize(
    ("n", "german"), [(1, "Einstellungen aus 1 Modul."), (2, "Einstellungen aus 2 Modulen.")]
)
def test_counts_have_their_plural_form(n: int, german: str) -> None:
    text = ngettext_for("de")("Settings from %(n)s module.", "Settings from %(n)s modules.", n)
    assert text % {"n": n} == german
    english = ngettext_for("en")("Settings from %(n)s module.", "Settings from %(n)s modules.", n)
    assert english % {"n": n} == (
        "Settings from 1 module." if n == 1 else "Settings from 2 modules."
    )


MAIN_PAGES = ["/", "/data", "/delegations", "/integrations", "/activity", "/search", "/account"]


@pytest.mark.parametrize("path", MAIN_PAGES)
def test_each_main_page_has_a_lead_and_an_explanation_with_the_words(
    client: TestClient, world: World, platform: Path, path: str
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, path)
    assert len(doc.select("main p.pk-lead")) == 1
    explain = doc.select_one("main [data-me-explain]")
    assert explain is not None
    assert explain.select_one('a[href="/help#help-terms"]') is not None
    # The words the link leads to are on the help page under that id.
    assert page(client, "/help").select_one("#help-terms") is not None


@pytest.mark.parametrize(
    "path", ["/help", "/m/flow/notifications", "/notifications", "/groups/platform"]
)
def test_other_pages_open_with_the_kits_lead(
    client: TestClient, world: World, platform: Path, path: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert len(page(client, path).select("main p.pk-lead")) == 1


def test_language_and_appearance_has_no_hidden_focusable_button(
    client: TestClient, world: World, platform: Path
) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/groups/platform")
    assert doc.select('main [aria-hidden="true"]:is(button, a, input)') == []
    # Enter in a field still saves: "Save" is the form's first submit button.
    form = doc.select_one('main form[action^="/groups/platform"]')
    first = form.select_one("button")
    assert first["value"] == "save" and first.get_text(strip=True) == "Speichern"
