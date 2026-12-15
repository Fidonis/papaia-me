"""'Meine Daten': summary per module, streamed ZIP export, honest completeness.

Concept 3.5. Stand-in modules only.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from bs4 import BeautifulSoup, Tag
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from test_shell_pages import CONTACT, write_catalog

from app.core.export import Part, build_archive
from app.main import create_app
from conftest import PUBLIC_URL, World, export_zip, make_settings, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


def _near(page: BeautifulSoup, heading: str, name: str, *, parent: bool = False) -> Tag:
    """The element `name` after (or around) the `h2` named `heading`."""
    h2 = page.find("h2", string=heading)
    assert isinstance(h2, Tag), heading
    found = h2.find_parent(name) if parent else h2.find_next(name)
    assert isinstance(found, Tag), (heading, name)
    return found


def categories(card: Tag) -> dict[str, dict[str, str]]:
    """Per category of a module card: its table row (column header → value).

    A value the module states once below the table for every category ("Aufbewahrung: …",
    "Löschen: …") is folded back into each row under the same name as its column.
    """
    table = card.select_one("table.pk-table")
    assert isinstance(table, Tag), card.get_text()
    headers = [th.get_text(strip=True) for th in table.select("thead th")]
    lines = dict(p.get_text(" ", strip=True).split(": ", 1) for p in card.select("p[data-me-line]"))
    found: dict[str, dict[str, str]] = {}
    for tr in table.select("tbody tr"):
        cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.select("th, td")]
        found[cells[0]] = {**dict(zip(headers[1:], cells[1:], strict=True)), **lines}
    return found


def _card(page: BeautifulSoup, title: str) -> Tag:
    """The kit card of a module, by its title."""
    h3 = page.find("h3", string=title)
    assert isinstance(h3, Tag), title
    card = h3.find_parent("article")
    assert isinstance(card, Tag), title
    return card


@pytest.mark.concept("3.5")
def test_summary_shows_categories_with_counts_purpose_and_retention(
    anna: TestClient, world: World
) -> None:
    """ME-09-A1: per module the categories with count, purpose and retention."""
    world.flow.set(
        ANNA, "notifications", {"channels": ["mail"], "quiet_hours": True, "digest": "off"}
    )
    page = BeautifulSoup(anna.get("/data").text, "html.parser")
    flow = _card(page, "Abläufe")
    rows = categories(flow)
    assert list(rows["Einstellungen"])[:2] == ["Anzahl", "Wozu"]
    assert set(rows["Einstellungen"]) == {"Anzahl", "Wozu", "Aufbewahrung", "Löschen"}
    assert rows["Einstellungen"]["Anzahl"] == "1"
    assert rows["Einstellungen"]["Wozu"] == "Ihre Einstellungen."
    assert rows["Einstellungen"]["Aufbewahrung"] == "Bis Sie sie ändern."
    assert "Ansprechstelle für Datenschutz auf Antrag" in rows["Einstellungen"]["Löschen"]
    # A category without purpose or retention (contract 1) says so, never a blank value.
    assert rows["Einträge"]["Wozu"] == "nicht angegeben"
    assert rows["Einträge"]["Aufbewahrung"] == "nicht angegeben"
    assist = _card(page, "Assistant")
    assert "Sie können diese Daten selbst löschen." in assist.get_text()


@pytest.mark.concept("3.5")
def test_module_down_marks_the_overview_incomplete(anna: TestClient) -> None:
    """ME-09-A3: a stopped module is named, and the overview says it is incomplete."""
    page = BeautifulSoup(anna.get("/data").text, "html.parser")
    docs = _card(page, "Dokumente")
    assert docs["data-pk-state"] == "unavailable"
    assert docs.select_one(".pk-card-status").get_text(" ", strip=True) == (
        "Dokumente ist gerade nicht erreichbar."
    )
    assert docs.select_one(".pk-card-body").get_text(" ", strip=True) == (
        "Die Übersicht ist deshalb unvollständig."
    )


@pytest.mark.concept("3.5")
def test_services_without_overview_are_named_with_the_way_to_information(
    anna: TestClient,
) -> None:
    """ME-09-A2: every service holding personal data without an overview is named."""
    page = BeautifulSoup(anna.get("/data").text, "html.parser")
    section = _near(page, "Ohne Einzelanzeige", "section", parent=True)
    items = [" ".join(li.get_text(" ").split()) for li in section.select("li")]
    assert len(items) == 2
    assert items[0].startswith("Chat-Oberfläche – Gespräche")
    assert items[1].startswith("Anmeldedienst – Name, Passwort, Sitzungen")
    for text in items:
        assert text.endswith(
            "Diese Daten kann Mein Bereich nicht anzeigen. Auskunft erhalten Sie über "
            "Ihre Ansprechstelle."
        )


@pytest.mark.concept("3.5")
def test_the_way_to_information_names_the_installations_contact(world: World) -> None:
    write_catalog(world.config_dir)
    with TestClient(
        create_app(world.settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        page = c.get("/data").text
    assert f"Auskunft erhalten Sie über {CONTACT}." in page


def _index(archive: zipfile.ZipFile) -> dict[str, Any]:
    index: dict[str, Any] = json.loads(archive.read("index.json"))
    return index


SCHEMAS = Path(__file__).resolve().parents[1] / "docs" / "schemas"


def schema_problems(name: str, document: Any) -> list[str]:
    """Places where `document` leaves the format description docs/schemas/<name>."""
    schema = json.loads((SCHEMAS / name).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    errors = Draft202012Validator(schema).iter_errors(document)
    return sorted("/" + "/".join(map(str, e.absolute_path)) + ": " + e.message for e in errors)


def export_index_problems(index: Any) -> list[str]:
    return schema_problems("export-index.schema.json", index)


@pytest.mark.concept("ME-10-A5")
def test_the_index_of_the_archive_follows_its_format_description(
    anna: TestClient, world: World
) -> None:
    """ME-10-A5 (area side): index.json of the archive of A1 is valid against its schema."""
    archive = zipfile.ZipFile(io.BytesIO(export_zip(anna).content))
    index = _index(archive)
    assert export_index_problems(index) == []
    # Each module file the index names is in the archive; its format is the module's.
    for row in index["modules"]:
        assert (row["file"] in archive.namelist()) == (row["status"] == "ok")


@pytest.mark.concept("ME-10-A5")
def test_the_format_description_of_the_index_refuses_what_it_does_not_name() -> None:
    good = {
        "created_at": "2026-11-23T10:00:00+01:00",
        "installation": "Test",
        "complete": True,
        "modules": [
            {
                "module": "flow",
                "title": {"de": "Abläufe"},
                "contract_version": 2,
                "status": "ok",
                "file": "flow.json",
                "schema": None,
                "bytes": 10,
            }
        ],
        "not_connected": [],
    }
    assert export_index_problems(good) == []
    unknown = json.loads(json.dumps(good))
    unknown["modules"][0]["extra"] = 1
    left_out = json.loads(json.dumps(good))
    left_out["modules"][0].update(status="truncated", reason="too_large")
    assert export_index_problems(unknown) != []
    # A part that is not in the archive names no file and has a reason.
    assert export_index_problems(left_out) != []
    left_out["modules"][0].update(file=None, bytes=0)
    assert export_index_problems(left_out) == []


@pytest.mark.concept("3.5")
def test_export_is_a_streamed_zip_with_one_json_per_module(anna: TestClient, world: World) -> None:
    """ME-10-A1, and the ticket's case: a module is down, the other parts are all there."""
    r = export_zip(anna)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    disposition = r.headers["content-disposition"]
    assert re.fullmatch(
        r'attachment; filename="papaia-meine-daten-\d{4}-\d{2}-\d{2}\.zip"', disposition
    )
    assert r.headers["cache-control"] == "no-store"
    assert "content-length" not in r.headers  # streamed, not built in advance
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    names = sorted(archive.namelist())
    assert names == ["LIESMICH.txt", "assist.json", "flow.json", "index.json"]
    flow = archive.read("flow.json")
    assert json.loads(flow)["subject"] == ANNA
    index = _index(archive)
    created = datetime.fromisoformat(index["created_at"])
    assert created.tzinfo is not None
    assert index["installation"] == world.settings.installation_name
    assert index["complete"] is False
    modules = {m["module"]: m for m in index["modules"]}
    assert modules["flow"] == {
        "module": "flow",
        "title": {"de": "Abläufe", "en": "Workflows"},
        "contract_version": 1,
        "status": "ok",
        "file": "flow.json",
        "schema": None,
        "bytes": len(flow),
    }
    assert modules["assist"]["status"] == "ok"
    assert modules["docs"]["status"] == "unavailable"
    assert modules["docs"]["file"] is None and modules["docs"]["bytes"] == 0
    assert [n["id"] for n in index["not_connected"]] == ["chat", "identity"]
    readme = archive.read("LIESMICH.txt").decode()
    assert "Dokumente" in readme and "Documents" in readme
    assert "unvollständig" in readme and "incomplete" in readme
    assert "Kontakt nicht hinterlegt" in readme


@pytest.mark.concept("3.5")
@pytest.mark.parametrize(
    ("path", "heading"),
    [("/data/export", "Alle Daten exportieren"), ("/memory/export", "Gedächtnis exportieren")],
)
def test_the_export_page_matches_its_button_and_leads_back_to_my_data(
    anna: TestClient, path: str, heading: str
) -> None:
    doc = BeautifulSoup(anna.get(path).text, "html.parser")
    h1 = doc.select_one("h1")
    assert h1 is not None and h1.get_text(strip=True) == heading
    crumbs = [li.get_text(strip=True) for li in doc.select("nav.pk-breadcrumb li")]
    assert crumbs == ["Meine Daten", heading]
    assert doc.select_one('nav.pk-breadcrumb a[href="/data"]') is not None
    if path == "/data/export":
        text = " ".join(doc.select_one("main").get_text(" ").split())
        assert "Sie erhalten ein ZIP-Archiv mit einer Datei je Modul." in text
        assert "als JSON" not in text


def test_the_hint_to_further_services_stands_above_their_list(anna: TestClient) -> None:
    assert "weitere Dienste stehen weiter unten" in anna.get("/data").text


def test_without_a_list_of_further_services_there_is_no_hint_to_it(world: World) -> None:
    """ "weitere Dienste stehen weiter unten" only when the list is there."""
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["not_connected"] = []
    path.write_text(json.dumps(raw), encoding="utf-8")
    with TestClient(
        create_app(world.settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        text = c.get("/data").text
    assert "weiter unten" not in text
    assert "Es liegt keine Liste weiterer Dienste vor" in text


def test_nothing_of_the_export_is_stored(anna: TestClient, world: World) -> None:
    export_zip(anna)
    assert list(world.config_dir.rglob("*")) == [
        world.config_dir / "personal-settings",
        world.config_dir / "personal-settings" / "registry.yaml",
    ]


@pytest.mark.concept("3.6", "ME-10-A4")
def test_oversized_module_export_is_left_out_and_said_so(world: World) -> None:
    world.flow.export_padding = 5000
    settings = make_settings(world.config_dir, max_export_bytes=2048)
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        archive = zipfile.ZipFile(io.BytesIO(export_zip(c).content))
    index = _index(archive)
    modules = {m["module"]: m for m in index["modules"]}
    assert modules["flow"]["status"] == "truncated"
    assert modules["assist"]["status"] == "ok"
    assert "flow.json" not in archive.namelist() and "assist.json" in archive.namelist()
    assert index["complete"] is False
    readme = archive.read("LIESMICH.txt").decode()
    assert "Der Export von Abläufe war größer als 2 KiB." in readme
    assert export_index_problems(index) == []


@pytest.mark.concept("3.5")
def test_export_needs_a_session(client: TestClient) -> None:
    assert client.post("/data/export.zip", data={"csrf_token": "x"}).status_code == 303


DEEP = b"[" * 100_000 + b"]" * 100_000


@pytest.mark.concept("3.6")
def test_a_deeply_nested_export_marks_that_module_invalid_and_the_rest_is_kept(
    world: World,
) -> None:
    """A module's export of 200 KB of nested brackets must not break the archive."""
    deep = FastAPI()

    @deep.get("/api/v1/me/data/export")
    async def export() -> Response:
        return Response(DEEP, media_type="application/json")

    @deep.get("/api/v1/me/data/summary")
    async def summary() -> Response:
        return Response(DEEP, media_type="application/json")

    world.net.down.discard("docs-api")
    world.net.add("docs-api", deep)
    with TestClient(
        create_app(world.settings, transport=world.net),
        base_url=PUBLIC_URL,
        follow_redirects=False,
        raise_server_exceptions=True,
    ) as c:
        sign_in(c, world.idp, "anna")
        archive = zipfile.ZipFile(io.BytesIO(export_zip(c).content))
        index = _index(archive)
        assert {m["module"]: m["status"] for m in index["modules"]} == {
            "flow": "ok",
            "assist": "ok",
            "docs": "missing",
        }
        assert "docs.json" not in archive.namelist()
        assert c.get("/data").status_code == 200


async def _given(*parts: Part) -> AsyncIterator[Part]:
    for part in parts:
        yield part


def _built(*parts: Part, not_connected: list[dict[str, Any]] | None = None) -> zipfile.ZipFile:
    async def collect() -> bytes:
        chunks = [
            c
            async for c in build_archive(
                _given(*parts),
                installation="Musterfirma",
                not_connected=not_connected or [],
                contact="Datenschutz Musterfirma",
                limit_bytes=100 * 1024 * 1024,
                now=datetime(2026, 11, 22, 9, 30, tzinfo=UTC),
            )
        ]
        return b"".join(chunks)

    return zipfile.ZipFile(io.BytesIO(asyncio.run(collect())))


@pytest.mark.concept("3.5")
def test_build_archive_is_complete_only_when_every_part_arrived() -> None:
    """The library function both export ways share (MF-31 `build_archive`)."""
    archive = _built(Part("flow", {"de": "Abläufe", "en": "Workflows"}, 2, "ok", b"{}"))
    index = _index(archive)
    assert index["complete"] is True
    assert datetime.fromisoformat(index["created_at"]) == datetime(2026, 11, 22, 9, 30, tzinfo=UTC)
    assert "unvollständig" not in archive.read("LIESMICH.txt").decode()

    archive = _built(
        Part("flow", {"de": "Abläufe", "en": "Workflows"}, 2, "ok", b"{}"),
        Part("assist", {"de": "Assistant", "en": "Assistant"}, 2, "truncated", None, "too_large"),
        Part("data", {"de": "Data", "en": "Data"}, 2, "ok", None),
    )
    index = _index(archive)
    assert index["complete"] is False
    assert [(m["module"], m["status"], m.get("reason")) for m in index["modules"]] == [
        ("flow", "ok", None),
        ("assist", "truncated", "too_large"),
        ("data", "missing", None),
    ]
    assert sorted(archive.namelist()) == ["LIESMICH.txt", "flow.json", "index.json"]
    readme = archive.read("LIESMICH.txt").decode()
    assert (
        "Der Export von Assistant war größer als 100 MiB. "
        "Fordern Sie ihn über Datenschutz Musterfirma an."
    ) in readme
    assert "The export of Assistant was larger than 100 MiB." in readme


@pytest.mark.concept("3.5")
def test_build_archive_names_the_services_that_are_not_connected() -> None:
    chat = {"id": "chat", "title": {"de": "Chat", "en": "Chat"}, "hint": {}}
    archive = _built(not_connected=[chat])
    index = _index(archive)
    assert index["complete"] is False and index["not_connected"] == [chat]
    assert "Nicht angeschlossen und nicht enthalten: Chat." in archive.read("LIESMICH.txt").decode()
