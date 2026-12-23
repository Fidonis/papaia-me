"""'Meine Dokumente' with files the search server extracts (#101).

When the catalog declares a `file` property for `add_personal_document`, the
page takes PDF, DOCX and ODT files as well, checks their type, magic bytes and
size and hands them to the server as they are; the server extracts the text.
Without the declaration only text files are offered, as before. Checks run
against the stand-in of the search server.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import tracemalloc
import zipfile
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_documents import (
    ANNA,
    AUDIENCE,
    HOST,
    PERSONAL,
    entry,
    listed,
    operation,
    soup,
    tools,
    upload,
    write_catalog,
)

from app.core import documents
from app.core.documents import DOCX, ODT, PDF, file_types_of
from app.core.mcp import call_tool, payload_of
from app.routers import documents as page
from conftest import World, audit_rows, sign_in
from standins.documents import StandInDocuments

TEXT_TYPES = ["text/plain", "text/markdown"]


def add_operation(media_types: list[str] | None) -> dict[str, Any]:
    """`add_personal_document` as the search server declares it with files."""
    op = operation("add_personal_document", "write")
    media: dict[str, Any] = {"type": "string"}
    if media_types is not None:
        media["enum"] = media_types
    op["input_schema"] = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "text": {"type": ["string", "null"]},
            "file": {
                "type": ["object", "null"],
                "properties": {
                    "name": {"type": "string"},
                    "content_base64": {"type": "string"},
                    "media_type": media,
                },
            },
            "document_id": {"type": ["string", "null"]},
            "title": {"type": ["string", "null"]},
            "metadata": {"type": ["object", "null"]},
        },
    }
    return op


def catalog_with_files(world: World, media_types: list[str] | None) -> None:
    operations = [add_operation(media_types), *PERSONAL[1:]]
    write_catalog(world.config_dir, entry(operations))


@pytest.fixture
def server(world: World) -> StandInDocuments:
    stand_in = StandInDocuments(world.idp, AUDIENCE)
    world.net.add(HOST, stand_in.app())
    catalog_with_files(world, [PDF, DOCX, ODT, *TEXT_TYPES])
    return stand_in


@pytest.fixture
def anna(client: TestClient, world: World, server: StandInDocuments) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


def pdf() -> bytes:
    return b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"


def _zip(parts: list[tuple[str, str]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in parts:
            archive.writestr(name, content)
    return buffer.getvalue()


def docx() -> bytes:
    return _zip([("[Content_Types].xml", "<Types/>"), ("word/document.xml", "<w:document/>")])


def odt() -> bytes:
    return _zip([("mimetype", ODT), ("content.xml", "<office:document-content/>")])


# -- the declaration decides ------------------------------------------------------------


def test_file_types_follow_the_declaration() -> None:
    assert file_types_of(add_operation([PDF, DOCX, ODT, *TEXT_TYPES])) == {PDF, DOCX, ODT}
    assert file_types_of(add_operation([PDF, "text/plain"])) == {PDF}
    # A `file` without a list of media types: every type Me offers.
    assert file_types_of(add_operation(None)) == {PDF, DOCX, ODT}
    assert file_types_of(operation("add_personal_document", "write")) == frozenset()
    assert file_types_of(None) == frozenset()


def test_the_page_offers_the_declared_files(anna: TestClient) -> None:
    doc = soup(anna.get("/documents").text)
    hint = doc.select_one("#document-file-hint").get_text(" ", strip=True)
    assert "PDF, DOCX, ODT, TXT, Markdown" in hint
    assert "liest den Text daraus" in hint
    accept = doc.select_one("#document-file")["accept"].split(",")
    assert {".pdf", ".docx", ".odt", ".txt", ".md", PDF, DOCX, ODT} <= set(accept)


def test_without_the_declaration_only_text_files_are_offered(
    client: TestClient, world: World
) -> None:
    stand_in = StandInDocuments(world.idp, AUDIENCE)
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir, entry(PERSONAL))
    sign_in(client, world.idp, "anna")
    doc = soup(client.get("/documents").text)
    assert ".pdf" not in doc.select_one("#document-file")["accept"]
    assert "noch nicht hinzufügen" in doc.select_one("#document-file-hint").get_text()
    r = upload(client, "bericht.pdf", pdf())
    assert r.status_code == 422
    assert "Nur Textdateien" in soup(r.text).select_one("#document-file-error").get_text()
    assert "add_personal_document" not in tools(stand_in)


# -- adding a file -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "build", "media_type"),
    [("bericht.pdf", pdf, PDF), ("brief.docx", docx, DOCX), ("protokoll.odt", odt, ODT)],
)
def test_a_file_goes_to_the_server_as_it_is(  # noqa: PLR0913, PLR0917
    anna: TestClient,
    server: StandInDocuments,
    caplog: pytest.LogCaptureFixture,
    name: str,
    build: Any,
    media_type: str,
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    data = build()
    r = upload(anna, name, data)
    assert (r.status_code, r.headers["location"]) == (303, "/documents")
    (add,) = [c for c in server.calls if c.tool == "add_personal_document"]
    assert (add.sub, add.aud, add.route_class) == (ANNA, AUDIENCE, "personal")
    assert set(add.arguments) == {"file", "document_id", "title", "metadata"}
    file = add.arguments["file"]
    assert (file["name"], file["media_type"]) == (name, media_type)
    assert base64.b64decode(file["content_base64"]) == data
    assert add.arguments["title"] == name
    assert add.arguments["metadata"] == {
        "source": "me",
        "file_name": name,
        "mime": media_type,
        "bytes": len(data),
    }
    assert server.files == [data]
    (row,) = [r for r in audit_rows(caplog) if r.get("operation") == "add_personal_document"]
    assert row["result"] == "allowed"
    assert name not in json.dumps(row)
    assert listed(anna) == [add.arguments["document_id"]]


def test_text_files_are_still_sent_as_text(anna: TestClient, server: StandInDocuments) -> None:
    assert upload(anna, "notizen.md", b"# Wartung\n").status_code == 303
    (add,) = [c for c in server.calls if c.tool == "add_personal_document"]
    assert add.arguments["text"] == "# Wartung\n"
    assert "file" not in add.arguments


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("bericht.pdf", b"PK\x03\x04 a zip, not a PDF"),
        ("brief.docx", b"%PDF-1.7 a PDF, not a DOCX"),
        ("brief.docx", odt()),
        ("protokoll.odt", docx()),
        ("protokoll.odt", b"PK\x03\x04broken"),
    ],
)
def test_a_file_of_another_type_is_refused_before_any_call(
    anna: TestClient, server: StandInDocuments, name: str, data: bytes
) -> None:
    r = upload(anna, name, data)
    assert r.status_code == 422
    error = soup(r.text).select_one("#document-file-error").get_text(" ", strip=True)
    assert "passt nicht zu ihrem Typ" in error
    assert "add_personal_document" not in tools(server)


def test_only_declared_file_types_are_taken(client: TestClient, world: World) -> None:
    world.net.add(HOST, StandInDocuments(world.idp, AUDIENCE).app())
    catalog_with_files(world, [PDF, *TEXT_TYPES])
    sign_in(client, world.idp, "anna")
    r = upload(client, "brief.docx", docx())
    assert r.status_code == 422
    error = soup(r.text).select_one("#document-file-error").get_text(" ", strip=True)
    assert "Nur diese Dateien lassen sich hinzufügen: PDF, TXT, Markdown." in error
    assert upload(client, "bericht.pdf", pdf()).status_code == 303


def test_an_empty_or_too_large_file_is_refused(anna: TestClient, server: StandInDocuments) -> None:
    assert upload(anna, "leer.pdf", b"").status_code == 422
    big = b"%PDF-1.7\n" + b"x" * page.MAX_FILE_BYTES
    r = upload(anna, "gross.pdf", big)
    assert r.status_code == 413
    assert "add_personal_document" not in tools(server)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("no_text", "kein Text gefunden"),
        ("unsupported_file", "beschädigt oder mit einem Kennwort geschützt"),
        ("file_too_large", "für den Suchserver zu groß"),
        ("extraction_unavailable", "kann gerade keine Dateien lesen"),
        ("extraction_failed", "kann gerade keine Dateien lesen"),
    ],
)
def test_a_file_the_server_refuses_is_explained(
    anna: TestClient,
    server: StandInDocuments,
    caplog: pytest.LogCaptureFixture,
    code: str,
    message: str,
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    server.file_error = code
    r = upload(anna, "scan.pdf", pdf())
    assert r.status_code == 502
    assert message in soup(r.text).get_text(" ", strip=True)
    assert server.collections.get(ANNA, {}) == {}
    (row,) = [r for r in audit_rows(caplog) if r.get("operation") == "add_personal_document"]
    assert (row["result"], row["error_code"]) == ("error", code)


def test_other_tool_errors_keep_the_general_class() -> None:
    def result(text: str) -> dict[str, Any]:
        return {"result": {"content": [{"type": "text", "text": text}], "isError": True}}

    assert payload_of(result("no_text: nothing found")) == (None, "no_text")
    assert payload_of(result("forbidden: not yours")) == (None, "error")
    assert payload_of(result("a free text naming report.pdf")) == (None, "error")
    assert payload_of({"result": {"isError": True}}) == (None, "error")


def packed_odt(method: int) -> bytes:
    """An ODT whose `mimetype` unpacks to 64 MiB while the archive claims 10 bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as archive:
        archive.writestr("mimetype", bytes(64 * 1024 * 1024))
    raw = bytearray(buffer.getvalue())
    at = raw.rindex(b"PK\x01\x02")
    raw[at + 24 : at + 28] = (10).to_bytes(4, "little")
    return bytes(raw)


@pytest.mark.parametrize("method", [zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2])
def test_a_packed_mimetype_entry_is_never_unpacked(method: int) -> None:
    data = packed_odt(method)
    assert len(data) < page.MAX_FILE_BYTES
    tracemalloc.start()
    try:
        assert page._matches(data, ODT) is False
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * 1024 * 1024


def _patched_odt(offset: int, value: int) -> bytes:
    """An ODT with one two-byte field of the `mimetype` entry of the directory changed."""
    raw = bytearray(odt())
    at = raw.index(b"PK\x01\x02")
    raw[at + offset : at + offset + 2] = value.to_bytes(2, "little")
    return bytes(raw)


@pytest.mark.parametrize(
    "data",
    [_patched_odt(8, 0x1), _patched_odt(10, 99)],
    ids=["encrypted", "unknown-compression"],
)
def test_an_unreadable_archive_entry_is_refused_not_a_server_error(
    anna: TestClient, server: StandInDocuments, data: bytes
) -> None:
    r = upload(anna, "protokoll.odt", data)
    assert r.status_code == 422
    assert "add_personal_document" not in tools(server)


def test_adding_waits_longer_than_the_http_default(
    anna: TestClient, server: StandInDocuments, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: dict[str, object] = {}

    async def spy(*args: Any, **kwargs: Any) -> Any:
        waits[args[3]] = kwargs.get("wait")
        return await call_tool(*args, **kwargs)

    monkeypatch.setattr("app.core.documents.call_tool", spy)
    assert upload(anna, "bericht.pdf", pdf()).status_code == 303
    assert waits["add_personal_document"] == documents.ADD_TIMEOUT


@pytest.mark.parametrize(("given", "expected"), [(180.0, 180.0), (None, 5.0)])
def test_the_wait_reaches_every_request_of_a_tool_call(
    given: float | None, expected: float
) -> None:
    seen: list[float] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        sent = json.loads(request.content)
        if "id" not in sent:
            return httpx.Response(202)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": sent["id"], "result": {}})

    async def call() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
            await call_tool(
                http,
                "http://search.test/mcp",
                "token",
                "list_personal_documents",
                {},
                correlation_id="c",
                max_bytes=10_000,
                wait=given,
            )

    asyncio.run(call())
    assert seen == [expected] * 3


def test_a_chunked_body_is_not_read(anna: TestClient, server: StandInDocuments) -> None:
    form = soup(anna.get("/documents").text)
    token = form.select_one('form[action="/documents"] input[name="csrf_token"]')["value"]
    r = anna.post(
        "/documents",
        data={"csrf_token": token},
        files={"file": ("notizen.txt", b"Montag.\n", "text/plain")},
        headers={"transfer-encoding": "chunked"},
    )
    assert r.status_code == 413
    assert "add_personal_document" not in tools(server)
