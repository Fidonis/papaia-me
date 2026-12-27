"""The search in one's own documents on the page 'Meine Dokumente' (#106).

Checked against a stand-in of the search server, which matches words instead of
meanings; the ranking itself is the server's and not the subject of these tests.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_a11y import check_page
from test_documents import ANNA, AUDIENCE, BEN, HOST, PERSONAL, entry, soup, upload, write_catalog

from app.core.documents import MAX_PASSAGE, MAX_PASSAGES, MAX_QUERY, findings_of
from app.core.mcp import message_of
from conftest import World, audit_rows, csrf, sign_in
from standins.documents import StandInDocuments

FORM = 'form[action="/documents/search"]'
MARKER = "retrieved-data-" + "ab" * 16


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


def ask(client: TestClient, query: str, **fields: str) -> Any:
    data = {"csrf_token": csrf(client, "/documents"), "q": query, **fields}
    return client.post("/documents/search", data=data)


def searches(server: StandInDocuments) -> list[Any]:
    return [c for c in server.calls if c.tool == "search_personal_documents"]


def hit(did: str, text: str, title: str = "Plan") -> dict[str, Any]:
    fenced = f"<{MARKER}>\n{text}\n</{MARKER}>"
    return {"id": did, "score": 1, "payload": {"document_id": did, "title": title, "text": fenced}}


def answer(*hits: Any) -> dict[str, Any]:
    return {"results": list(hits), "count": len(hits), "fence": {"marker": MARKER, "note": ""}}


def test_a_document_is_found_with_its_passage(anna: TestClient, server: StandInDocuments) -> None:
    assert upload(anna, title="Wartungsplan").status_code == 303
    r = ask(anna, "  wartung der   presse ")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    doc = soup(r.text)
    (row,) = doc.select("li[data-found]")
    assert row.select_one(".pk-list-primary").get_text(strip=True) == "Wartungsplan"
    assert "Hinzugefügt am" in row.get_text(" ", strip=True)
    # Without the fence that marks stored text for a model.
    passage = row.select_one("[data-passage]").get_text(strip=True)
    assert passage == "Die Wartung der Presse ist am Montag."
    assert "retrieved-data" not in r.text
    assert doc.select_one("#documents-q")["value"] == "wartung der presse"
    assert check_page(r.text) == []
    (call,) = searches(server)
    assert (call.sub, call.aud, call.route_class) == (ANNA, AUDIENCE, "personal")
    assert set(call.arguments) == {"query", "limit"}


def test_the_search_finds_only_documents_of_the_signed_in_person(
    client: TestClient, world: World, server: StandInDocuments
) -> None:
    sign_in(client, world.idp, "anna")
    assert upload(client).status_code == 303
    client.cookies.clear()
    sign_in(client, world.idp, "ben")
    r = ask(client, "presse")
    assert r.status_code == 200
    doc = soup(r.text)
    assert doc.select("li[data-found]") == []
    assert "In Ihren Dokumenten wurde nichts gefunden." in doc.get_text(" ", strip=True)
    assert check_page(r.text) == []
    assert [c.sub for c in searches(server)] == [BEN]


@pytest.mark.parametrize(
    ("query", "message"),
    [("   ", "Bitte geben Sie ein"), ("a" * (MAX_QUERY + 1), f"Höchstens {MAX_QUERY} Zeichen")],
)
def test_an_empty_or_too_long_query_is_not_sent(
    anna: TestClient, server: StandInDocuments, query: str, message: str
) -> None:
    r = ask(anna, query)
    assert r.status_code == 422
    assert message in soup(r.text).select_one("#documents-q-error").get_text(" ", strip=True)
    assert check_page(r.text) == []
    assert searches(server) == []


def test_without_the_declaration_there_is_no_search(
    client: TestClient, world: World, server: StandInDocuments
) -> None:
    rest = [op for op in PERSONAL if op["name"] != "search_personal_documents"]
    write_catalog(world.config_dir, entry(rest))
    sign_in(client, world.idp, "anna")
    r = client.get("/documents")
    assert r.status_code == 200
    doc = soup(r.text)
    assert doc.select_one(FORM) is None
    assert doc.select_one('form[action="/documents"]') is not None
    assert ask(client, "presse").status_code == 404
    assert client.get("/documents/search").status_code == 404
    assert searches(server) == []


def test_neither_query_nor_passage_reaches_a_log(
    anna: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert upload(anna, data=b"Der Zugang heisst Seerose.").status_code == 303
    caplog.clear()
    caplog.set_level(logging.DEBUG)
    r = ask(anna, "seerose")
    assert "Seerose" in r.text
    assert "seerose" not in str(r.url).lower()
    assert "seerose" not in caplog.text.lower()
    assert "seerose" not in json.dumps(audit_rows(caplog)).lower()


def test_the_address_of_a_result_leads_back_to_the_list(anna: TestClient) -> None:
    r = anna.get("/documents/search")
    assert (r.status_code, r.headers["location"]) == (303, "/documents")


def test_a_search_without_the_form_token_or_with_other_fields_is_refused(
    anna: TestClient, server: StandInDocuments
) -> None:
    assert anna.post("/documents/search", data={"q": "presse"}).status_code == 403
    assert ask(anna, "presse", subject="x").status_code == 400
    assert searches(server) == []


def test_a_server_that_is_down_is_named_and_the_query_stays(
    anna: TestClient, world: World, server: StandInDocuments
) -> None:
    token = csrf(anna, "/documents")
    world.net.down.add(HOST)
    r = anna.post("/documents/search", data={"csrf_token": token, "q": "presse"})
    assert r.status_code == 503
    doc = soup(r.text)
    assert doc.select_one("#notice") is not None
    assert "nichts gefunden" not in doc.get_text(" ", strip=True)
    assert doc.select_one("#documents-q")["value"] == "presse"


def test_a_refused_class_is_named(anna: TestClient, server: StandInDocuments) -> None:
    token = csrf(anna, "/documents")
    server.refuse = "class_exceeded"
    r = anna.post("/documents/search", data={"csrf_token": token, "q": "presse"})
    assert r.status_code == 502
    assert "Datenklasse" in soup(r.text).select_one("#notice").get_text(" ", strip=True)


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_an_event_stream_is_not_cut_inside_a_passage(separator: str) -> None:
    message = {"jsonrpc": "2.0", "id": 2, "result": {"text": f"eins{separator}zwei"}}
    body = f"event: message\r\ndata: {json.dumps(message, ensure_ascii=False)}\r\n\r\n"
    assert message_of("text/event-stream", body.encode(), 2) == message


def test_stored_text_is_shown_escaped(anna: TestClient) -> None:
    assert upload(anna, data=b"presse <script>alert(1)</script>").status_code == 303
    r = ask(anna, "presse")
    assert "<script>alert(1)" not in r.text
    passage = soup(r.text).select_one("[data-passage]").get_text(strip=True)
    assert passage == "presse <script>alert(1)</script>"


def test_passages_are_grouped_bounded_and_keep_the_order() -> None:
    found = findings_of(
        answer(
            hit("a", "eins"),
            hit("b", "x" * (MAX_PASSAGE + 50), "Lang"),
            *(hit("a", t) for t in ("eins", "zwei", "drei", "vier")),
        )
    )
    assert [f.document.id for f in found.documents] == ["a", "b"]
    assert found.documents[0].passages == ["eins", "zwei", "drei"]
    assert len(found.documents[0].passages) == MAX_PASSAGES
    assert found.documents[1].passages == ["x" * MAX_PASSAGE + "…"]


def test_an_answer_that_does_not_fit_is_dropped() -> None:
    assert findings_of({}).status == "invalid"
    found = findings_of(answer(None, {"payload": 1}, hit("", "x"), hit("a", " "), hit("c", "da")))
    assert [f.document.id for f in found.documents] == ["c"]
    # A marker of another shape is no marker: the text stays as it came.
    odd = {
        "results": [{"payload": {"document_id": "a", "text": "<p>\nq"}}],
        "fence": {"marker": "p"},
    }
    assert findings_of(odd).documents[0].passages == ["<p> q"]
