"""'Meine Dokumente': add, list, export and delete one's own documents (#99).

The search server keeps one personal collection per person and derives it from
the token alone. These checks run against a stand-in of its personal tools
(`standins.documents`), not against a live system: the area offers the page
only with the catalog's declaration, calls with the person's token for
exactly the entry's audience, names neither a person nor a collection, keeps
nothing, and lets no person reach another person's documents.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from test_a11y import check_page
from test_fresh_login import age, step_up_link

from app.core.documents import OPERATIONS, parse_document, source_of
from app.routers import documents as page
from conftest import World, audit_rows, csrf, sign_in
from standins.documents import StandInDocuments
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
AUDIENCE = "mcp-qdrant"
HOST = "qdrant-mcp"
NEVER = {"export_personal_data", "erase_personal_data"}


def operation(name: str, effect: str) -> dict[str, Any]:
    op: dict[str, Any] = {
        "name": name,
        "version": 1,
        "title": {"de": name, "en": name},
        "via": "tools",
        "effect": effect,
        "retry": "safe" if effect == "read" else "idempotent",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "data_class_max": "personal",
        "rights_check": "server",
    }
    if effect != "read":
        op["resource"] = {"type": "document", "id_field": "document_id"}
    return op


PERSONAL = [
    operation("add_personal_document", "write"),
    operation("list_personal_documents", "read"),
    operation("search_personal_documents", "read"),
    operation("export_personal_documents", "read"),
    operation("delete_personal_document", "delete"),
]


def entry(operations: list[dict[str, Any]]) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "qdrant.collections",
        "provider": "qdrant",
        "version": "0.7.0",
        "kind": "mcp",
        "state": "running",
        "trust": "platform",
        "title": {"de": "Vektorsammlungen", "en": "Vector collections"},
        "address": f"http://{HOST}:8000/mcp",
        "audience": AUDIENCE,
        "identity": ["person"],
        "standard_operations": ["describe_access", "check_access"],
        "operations": operations,
    }
    data["content_hash"] = content_hash(data)
    return data


def write_catalog(config_dir: Path, *entries: dict[str, Any]) -> None:
    platform = config_dir / "platform"
    platform.mkdir(parents=True, exist_ok=True)
    doc = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-12-18T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": list(entries),
        "models": [],
        "branding": {"name": "Musterfirma", "contact": {"name": "IT-Service Musterfirma"}},
    }
    (platform / "services.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def server(world: World) -> StandInDocuments:
    stand_in = StandInDocuments(world.idp, AUDIENCE)
    world.net.add(HOST, stand_in.app())
    write_catalog(world.config_dir, entry(PERSONAL))
    return stand_in


@pytest.fixture
def anna(client: TestClient, world: World, server: StandInDocuments) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


def soup(html: str) -> Any:
    return BeautifulSoup(html, "html.parser")


def upload(
    client: TestClient,
    name: str = "notizen.txt",
    data: bytes = b"Die Wartung der Presse ist am Montag.\n",
    **fields: str,
) -> Any:
    form = soup(client.get("/documents").text)
    values = {
        i["name"]: i.get("value", "")
        for i in form.select('form[action="/documents"] input[type="hidden"]')
    }
    values.update(fields)
    return client.post("/documents", data=values, files={"file": (name, data, "text/plain")})


def listed(client: TestClient) -> list[str]:
    doc = soup(client.get("/documents").text)
    return [li["data-document"] for li in doc.select("li[data-document]")]


def tools(server: StandInDocuments) -> list[str | None]:
    return [c.tool for c in server.calls]


# -- the catalog decides ---------------------------------------------------------------


def test_without_the_declaration_there_is_no_page_and_no_call(
    client: TestClient, world: World
) -> None:
    stand_in = StandInDocuments(world.idp, AUDIENCE)
    world.net.add(HOST, stand_in.app())
    # The search server without the personal operations of #124.
    write_catalog(world.config_dir, entry([operation("list_collections", "read")]))
    sign_in(client, world.idp, "anna")
    assert client.get("/documents").status_code == 404
    assert client.get("/documents/export").status_code == 404
    nav = soup(client.get("/data").text).select_one("nav.pk-nav")
    assert nav is not None and not nav.select('a[href="/documents"]')
    assert stand_in.calls == []


def test_the_source_needs_every_operation_and_a_person_entry() -> None:
    def catalog(*entries: dict[str, Any]) -> Any:
        doc = {
            "format": "papaia.platform-services/1",
            "generated_at": "2026-12-18T10:00:00Z",
            "addon_api": 7,
            "identity": {
                "issuer": "https://id.test/realms/papaia",
                "token_endpoint_internal": "http://keycloak:8080/t",
                "jwks_uri_internal": "http://keycloak:8080/c",
            },
            "services": list(entries),
            "models": [],
        }
        return parse_services(json.dumps(doc).encode())

    assert source_of(None) is None
    found = source_of(catalog(entry(PERSONAL)))
    assert found is not None
    assert (found.entry_id, found.audience, found.data_class) == (
        "qdrant.collections",
        AUDIENCE,
        "personal",
    )
    for missing in OPERATIONS:
        rest = [op for op in PERSONAL if op["name"] != missing]
        assert source_of(catalog(entry(rest))) is None, missing
    service_only = entry(PERSONAL)
    service_only["identity"] = ["service"]
    service_only["content_hash"] = content_hash(
        {k: v for k, v in service_only.items() if k != "content_hash"}
    )
    assert source_of(catalog(service_only)) is None


def test_the_page_names_the_data_class_and_who_sees_the_documents(anna: TestClient) -> None:
    r = anna.get("/documents")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    doc = soup(r.text)
    assert doc.select_one("[data-documents-class]").get_text(strip=True) == (
        "Personenbezogene Daten"
    )
    visibility = doc.select_one("[data-documents-visibility]").get_text(" ", strip=True)
    assert visibility.startswith("Nur Sie.")
    assert "Vektorsammlungen" in doc.select_one("main").get_text(" ", strip=True)
    nav = doc.select_one("nav.pk-nav")
    assert [a.get_text(" ", strip=True) for a in nav.select('a[href="/documents"]')] == [
        "Meine Dokumente"
    ]
    assert check_page(r.text) == []


def test_the_page_and_its_dialogs_pass_the_automated_checks(anna: TestClient) -> None:
    assert upload(anna).status_code == 303
    (did,) = listed(anna)
    for path in ("/documents", f"/documents/delete?document={did}", "/documents/export"):
        r = anna.get(path)
        assert r.status_code == 200, path
        assert check_page(r.text) == [], path


# -- adding ----------------------------------------------------------------------------


def test_a_text_file_is_added_with_the_persons_token_only(
    anna: TestClient, server: StandInDocuments, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    r = upload(anna)
    assert (r.status_code, r.headers["location"]) == (303, "/documents")
    page_after = soup(anna.get("/documents").text)
    assert "Hinzugefügt." in page_after.get_text(" ", strip=True)
    assert page_after.select_one('form[action="/documents/undo"]') is not None
    (add,) = [c for c in server.calls if c.tool == "add_personal_document"]
    assert (add.sub, add.aud, add.route_class) == (ANNA, AUDIENCE, "personal")
    # No person and no collection in the call: the server takes both from the token.
    assert set(add.arguments) == {"text", "document_id", "title", "metadata"}
    assert add.arguments["text"] == "Die Wartung der Presse ist am Montag.\n"
    assert add.arguments["title"] == "notizen.txt"
    assert add.arguments["metadata"] == {
        "source": "me",
        "file_name": "notizen.txt",
        "mime": "text/plain",
        "bytes": len(b"Die Wartung der Presse ist am Montag.\n"),
    }
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "add_personal_document"]
    assert len(rows) == 1
    assert (rows[0]["result"], rows[0]["catalog_id"], rows[0]["sub"]) == (
        "allowed",
        "qdrant.collections",
        ANNA,
    )
    assert rows[0]["correlation_id"] == add.correlation_id
    assert "Presse" not in json.dumps(rows[0])
    assert listed(anna) == [add.arguments["document_id"]]


def test_a_title_and_markdown_are_taken(anna: TestClient, server: StandInDocuments) -> None:
    r = upload(anna, "Ablauf.md", b"# Ablauf\n\n- Schritt 1\n", title="Mein Ablauf")
    assert r.status_code == 303
    (add,) = [c for c in server.calls if c.tool == "add_personal_document"]
    assert add.arguments["title"] == "Mein Ablauf"
    assert add.arguments["metadata"]["mime"] == "text/markdown"
    assert "Mein Ablauf" in soup(anna.get("/documents").text).select_one("ul.pk-list").get_text()


def test_the_same_form_sent_twice_keeps_one_document(
    anna: TestClient, server: StandInDocuments
) -> None:
    form = soup(anna.get("/documents").text)
    values = {
        i["name"]: i.get("value", "")
        for i in form.select('form[action="/documents"] input[type="hidden"]')
    }
    for _ in range(2):
        r = anna.post("/documents", data=values, files={"file": ("a.txt", b"eins", "text/plain")})
        assert r.status_code == 303
    assert len(server.collections[ANNA]) == 1


@pytest.mark.parametrize(
    ("name", "data", "status", "message"),
    [
        ("bericht.pdf", b"%PDF-1.7", 422, "Nur Textdateien"),
        ("brief.docx", b"PK\x03\x04", 422, "Nur Textdateien"),
        ("latin.txt", "Größe".encode("latin-1"), 422, "kein Text in UTF-8"),
        ("nul.txt", b"abc\x00def", 422, "Zeichen, die nicht in einen Text"),
        ("leer.txt", b"   \n", 422, "Die Datei ist leer."),
        ("gross.txt", b"a" * (page.MAX_FILE_BYTES + 1), 413, "größer als 1000 KB"),
    ],
)
def test_files_the_area_cannot_take_are_refused_before_any_call(  # noqa: PLR0913, PLR0917
    anna: TestClient, server: StandInDocuments, name: str, data: bytes, status: int, message: str
) -> None:
    r = upload(anna, name, data)
    assert r.status_code == status
    error = soup(r.text).select_one("#document-file-error")
    assert error is not None and message in error.get_text(" ", strip=True)
    assert "add_personal_document" not in tools(server)


def test_an_upload_without_the_form_token_is_refused(
    anna: TestClient, server: StandInDocuments
) -> None:
    r = anna.post("/documents", data={"csrf_token": "x"}, files={"file": ("a.txt", b"a")})
    assert r.status_code == 403
    assert "add_personal_document" not in tools(server)


def test_a_body_without_its_length_is_not_read(anna: TestClient, server: StandInDocuments) -> None:
    def chunks() -> Any:
        yield b"--x\r\n"

    r = anna.post(
        "/documents",
        content=chunks(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413
    assert "add_personal_document" not in tools(server)


def test_adding_is_taken_back_within_the_window(anna: TestClient, server: StandInDocuments) -> None:
    assert upload(anna).status_code == 303
    form = soup(anna.get("/documents").text).select_one('form[action="/documents/undo"]')
    values = {i["name"]: i.get("value", "") for i in form.select("input")}
    values.update({b["name"]: b["value"] for b in form.select("button[name]")})
    r = anna.post("/documents/undo", data=values)
    assert (r.status_code, r.headers["location"]) == (303, "/documents")
    assert server.collections[ANNA] == {}
    # Taken once: a second undo finds nothing to take back.
    assert anna.post("/documents/undo", data=values).status_code == 409


# -- rights -----------------------------------------------------------------------------


def test_a_person_never_reaches_the_documents_of_another(
    client: TestClient, world: World, server: StandInDocuments
) -> None:
    sign_in(client, world.idp, "anna")
    assert upload(client).status_code == 303
    (did,) = listed(client)
    client.cookies.clear()
    sign_in(client, world.idp, "ben")
    assert listed(client) == []
    # Anna's id in Ben's session: "Nicht gefunden", and nothing is deleted.
    assert client.get(f"/documents/delete?document={did}").status_code == 404
    r = client.post(
        "/documents/delete",
        data={"csrf_token": csrf(client, "/documents"), "_confirmed": "yes", "document": did},
    )
    assert r.status_code == 404
    assert did in server.collections[ANNA]
    assert "delete_personal_document" not in [c.tool for c in server.calls if c.sub == BEN]
    # Every call carries the person of the session and the one audience; no call names
    # a subject, and the tools that do are never used.
    assert {c.aud for c in server.calls} == {AUDIENCE}
    assert not [c for c in server.calls if c.tool in NEVER]
    assert not [c for c in server.calls if {"subject", "collection"} & set(c.arguments)]


def test_a_refused_exchange_is_a_missing_approval_not_an_outage(
    client: TestClient, world: World, server: StandInDocuments
) -> None:
    world.idp.refused_audiences.add(AUDIENCE)
    sign_in(client, world.idp, "anna")
    r = client.get("/documents")
    assert r.status_code == 200
    doc = soup(r.text)
    assert "noch nicht" in doc.select_one("#notice").get_text(" ", strip=True)
    assert doc.select_one('form[action="/documents"]') is None
    assert server.calls == []


def test_a_class_the_route_may_not_carry_is_named(
    anna: TestClient, server: StandInDocuments
) -> None:
    server.refuse = "class_exceeded"
    r = anna.get("/documents")
    assert r.status_code == 502
    assert "Datenklasse" in soup(r.text).select_one("#notice").get_text(" ", strip=True)


def test_a_server_that_is_down_is_named_and_nothing_is_offered(
    client: TestClient, world: World, server: StandInDocuments
) -> None:
    world.net.down.add(HOST)
    sign_in(client, world.idp, "anna")
    r = client.get("/documents")
    assert r.status_code == 503
    assert soup(r.text).select_one('form[action="/documents"]') is None


# -- deleting ---------------------------------------------------------------------------


def test_deleting_asks_first_and_names_the_document(
    anna: TestClient, server: StandInDocuments, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    assert upload(anna, title="Wartungsplan").status_code == 303
    (did,) = listed(anna)
    dialog = soup(anna.get(f"/documents/delete?document={did}").text).select_one("dialog")
    assert "„Wartungsplan“" in dialog.get_text(" ", strip=True)
    assert dialog.select_one("[autofocus]").get_text(strip=True) == "Abbrechen"
    token = dialog.select_one('input[name="csrf_token"]')["value"]
    # Without the confirmation nothing is sent (PLT-59-A1).
    r = anna.post("/documents/delete", data={"csrf_token": token, "document": did})
    assert r.status_code == 303 and r.headers["location"].startswith("/documents/delete?")
    assert "delete_personal_document" not in tools(server)
    r = anna.post(
        "/documents/delete", data={"csrf_token": token, "_confirmed": "yes", "document": did}
    )
    assert (r.status_code, r.headers["location"]) == (303, "/documents")
    assert server.collections[ANNA] == {}
    assert "Gelöscht." in soup(anna.get("/documents").text).get_text(" ", strip=True)
    rows = [r for r in audit_rows(caplog) if r.get("operation") == "delete_personal_document"]
    assert [(r["result"], r["effect"]) for r in rows] == [("allowed", "delete")]


def test_an_unknown_document_is_not_found(anna: TestClient) -> None:
    assert anna.get("/documents/delete?document=nope").status_code == 404
    assert anna.get("/documents/delete").status_code == 404


# -- export -----------------------------------------------------------------------------


def test_the_export_holds_every_text_and_needs_a_fresh_sign_in(
    anna: TestClient, world: World, server: StandInDocuments
) -> None:
    assert upload(anna, "a.txt", b"Erster Text").status_code == 303
    assert upload(anna, "b.md", b"Zweiter Text").status_code == 303
    age(anna, 600)
    r = anna.post("/documents/export.json", data={"csrf_token": csrf(anna, "/documents/export")})
    assert r.status_code == 200 and "attachment" not in r.headers.get("content-disposition", "")
    assert "export_personal_documents" not in tools(server)
    link = step_up_link(r.text)
    assert "next=%2Fdocuments%2Fexport" in link
    age(anna, 0)
    r = anna.post("/documents/export.json", data={"csrf_token": csrf(anna, "/documents/export")})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert "attachment" in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    document = r.json()
    assert document["format"] == "papaia-me.personal-documents/1"
    assert document["data_class"] == "personal"
    assert [d["text"] for d in document["documents"]] == ["Erster Text", "Zweiter Text"]
    # One document per call, so each answer stays within the area's bound.
    exports = [c for c in server.calls if c.tool == "export_personal_documents"]
    assert [c.arguments.get("limit") for c in exports] == [1, 1]


def test_parse_document_drops_what_does_not_fit() -> None:
    assert parse_document({"document_id": ""}) is None
    assert parse_document({"document_id": "a\nb"}) is None
    assert parse_document([]) is None
    d = parse_document(
        {
            "document_id": "x",
            "title": "  Plan\x07 A  ",
            "metadata": {"file_name": "p.txt", "bytes": -1},
            "added_at": "2026-12-18T10:00:00",
        }
    )
    assert d is not None
    assert (d.title, d.file_name, d.size, d.added_at) == ("Plan A", "p.txt", None, None)
