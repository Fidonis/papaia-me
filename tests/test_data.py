"""'Meine Daten': summary per module, streamed ZIP export, honest completeness.

Concept 3.5. Stand-in modules only.
"""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.responses import Response
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import PUBLIC_URL, World, make_settings, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


@pytest.mark.concept("3.5")
def test_summary_shows_categories_with_counts_per_module(anna: TestClient, world: World) -> None:
    world.flow.set(
        ANNA, "notifications", {"channels": ["mail"], "quiet_hours": True, "digest": "off"}
    )
    page = anna.get("/data").text
    assert "Abläufe" in page and "Assistenz" in page
    # Titles are required (contract 3.5): the person reads them, never table names.
    assert "Einstellungen" in page and "Einträge" in page
    assert "Löschung: auf Antrag über die Datenschutzbeauftragten" in page
    assert "Löschung: selbst im Modul" in page


@pytest.mark.concept("3.5")
def test_completeness_is_never_claimed(anna: TestClient) -> None:
    page = anna.get("/data").text
    assert "Chat-Oberfläche" in page and "Anmeldedienst" in page
    assert "nicht angeschlossen" in page
    assert "Dokumente" in page and "derzeit nicht erreichbar" in page
    assert "nicht vollständig" in page


@pytest.mark.concept("3.5")
def test_export_is_a_streamed_zip_with_one_json_per_module(anna: TestClient, world: World) -> None:
    r = anna.get("/data/export.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    assert "content-length" not in r.headers  # streamed, not built in advance
    archive = zipfile.ZipFile(io.BytesIO(r.content))
    names = sorted(archive.namelist())
    assert names == ["assist.json", "flow.json", "index.json"]
    assert json.loads(archive.read("flow.json"))["subject"] == ANNA
    index = json.loads(archive.read("index.json"))
    assert index["complete"] is False
    assert {m["module"]: m["status"] for m in index["modules"]} == {
        "flow": "included",
        "assist": "included",
        "docs": "unreachable",
    }
    assert [n["id"] for n in index["not_connected"]] == ["chat", "identity"]


@pytest.mark.concept("3.5")
def test_nothing_of_the_export_is_stored(anna: TestClient, world: World) -> None:
    anna.get("/data/export.zip")
    assert list(world.config_dir.rglob("*")) == [
        world.config_dir / "personal-settings",
        world.config_dir / "personal-settings" / "registry.yaml",
    ]


@pytest.mark.concept("3.6")
def test_oversized_module_export_is_left_out_and_said_so(world: World) -> None:
    world.flow.export_padding = 5000
    settings = make_settings(world.config_dir, max_export_bytes=2048)
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        archive = zipfile.ZipFile(io.BytesIO(c.get("/data/export.zip").content))
    index = json.loads(archive.read("index.json"))
    assert {m["module"]: m["status"] for m in index["modules"]}["flow"] == "too_large"
    assert "flow.json" not in archive.namelist()


@pytest.mark.concept("3.5")
def test_export_needs_a_session(client: TestClient) -> None:
    assert client.get("/data/export.zip").status_code == 303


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
        archive = zipfile.ZipFile(io.BytesIO(c.get("/data/export.zip").content))
        index = json.loads(archive.read("index.json"))
        assert {m["module"]: m["status"] for m in index["modules"]} == {
            "flow": "included",
            "assist": "included",
            "docs": "invalid",
        }
        assert "docs.json" not in archive.namelist()
        assert c.get("/data").status_code == 200
