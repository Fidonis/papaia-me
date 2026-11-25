"""Choosing a person: search in the module, pick from the answer (contract 3.3).

A person is never typed in and the area holds no directory: the module answers
`GET {base_path}/{group}/persons?q=` with the persons the caller may name, and
the form offers them as radio buttons. Everything works without script: the
search is a button of the same form. Stand-in module only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from value_checks import assert_values_absent_in_text

from app.main import QueryFilter
from conftest import World, csrf, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


def in_days(n: int) -> str:
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


def search(anna: TestClient, q: str, **extra: str) -> object:
    token = csrf(anna, "/m/flow/deputies")
    data = {
        "csrf_token": token,
        "_action": "search:delegate",
        "deputies.delegate.q": q,
        "deputies.folder": "sales",
        "deputies.until": in_days(14),
        **extra,
    }
    return anna.post("/m/flow/deputies/items", data=data)


def person_requests(world: World) -> list[dict[str, list[str]]]:
    return [parse_qs(s.query) for s in world.flow.seen if s.path.endswith("/deputies/persons")]


@pytest.mark.concept("3.3")
def test_the_create_form_offers_a_search_instead_of_a_list(anna: TestClient, world: World) -> None:
    page = anna.get("/m/flow/deputies").text
    assert 'name="deputies.delegate.q"' in page
    assert 'name="_action" value="search:delegate"' in page
    assert '<select id="deputies--delegate"' not in page
    # Nothing is asked of the module before the person searches.
    assert person_requests(world) == []


@pytest.mark.concept("3.3")
def test_a_search_lists_the_persons_as_radio_buttons_and_keeps_the_input(
    anna: TestClient, world: World
) -> None:
    r = search(anna, "  Mu ")
    assert r.status_code == 200  # type: ignore[attr-defined]
    page = r.text  # type: ignore[attr-defined]
    assert person_requests(world) == [{"q": ["Mu"]}]
    assert 'type="radio" name="deputies.delegate" value="p-ben"' in page
    assert "Ben Muster" in page
    # What was typed stays.
    assert f'value="{in_days(14)}"' in page
    assert 'value="Mu"' in page
    # Read out to screen readers how many were found.
    assert "1 Person gefunden" in page


@pytest.mark.concept("3.3", "3.6")
def test_the_search_sends_the_query_and_nothing_that_names_the_caller(
    anna: TestClient, world: World
) -> None:
    search(anna, "be")
    seen = [s for s in world.flow.seen if s.path.endswith("/persons")][-1]
    assert seen.query == "q=be"
    assert seen.sub == ANNA  # from the token only
    assert ANNA not in seen.query


@pytest.mark.concept("3.3")
def test_names_from_the_module_are_shown_as_text(anna: TestClient) -> None:
    page = search(anna, "Fett").text  # type: ignore[attr-defined]
    assert "<b>Fett</b>" not in page
    assert "Bea &lt;b&gt;Fett&lt;/b&gt;" in page


@pytest.mark.concept("3.3")
def test_a_short_query_is_not_sent(anna: TestClient, world: World) -> None:
    r = search(anna, "b")
    assert r.status_code == 422  # type: ignore[attr-defined]
    assert "mindestens 2 Zeichen" in r.text  # type: ignore[attr-defined]
    assert person_requests(world) == []


@pytest.mark.concept("3.3")
def test_no_match_says_so(anna: TestClient) -> None:
    page = search(anna, "zz").text  # type: ignore[attr-defined]
    assert "Keine Person gefunden" in page


@pytest.mark.concept("3.3")
def test_too_many_searches_are_answered_politely(anna: TestClient, world: World) -> None:
    world.flow.search_bound = 0
    r = search(anna, "be")
    assert r.status_code == 429  # type: ignore[attr-defined]
    assert "Zu viele Suchen" in r.text  # type: ignore[attr-defined]


@pytest.mark.concept("3.3")
def test_the_chosen_person_is_sent_as_its_id(anna: TestClient, world: World) -> None:
    page = search(anna, "be").text  # type: ignore[attr-defined]
    assert 'value="p-ben"' in page
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(
        "/m/flow/deputies/items",
        data={
            "csrf_token": token,
            "deputies.delegate.q": "be",
            "deputies.delegate": "p-ben",
            "deputies.folder": "sales",
            "deputies.until": in_days(14),
        },
    )
    assert r.status_code == 303
    post = [s for s in world.flow.seen if s.method == "POST"][-1]
    assert json.loads(post.body) == {
        "delegate": "p-ben",
        "folder": "sales",
        "until": in_days(14),
    }


@pytest.mark.concept("3.3")
def test_adding_without_a_chosen_person_asks_for_one(anna: TestClient, world: World) -> None:
    token = csrf(anna, "/m/flow/deputies")
    r = anna.post(
        "/m/flow/deputies/items",
        data={"csrf_token": token, "deputies.folder": "sales", "deputies.until": in_days(3)},
    )
    assert r.status_code == 422
    assert "Bitte eine Person suchen und auswählen." in r.text
    assert not [s for s in world.flow.seen if s.method == "POST"]


@pytest.mark.concept("3.3")
def test_a_module_answer_beyond_the_contract_is_cut(
    anna: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("standins.module.PERSONS_MAX", 100)
    world.flow.people = {f"p-{i}": f"Muster {i:02d}" for i in range(40)}
    world.flow.people["p-long"] = "Muster " + "x" * 300
    page = search(anna, "Muster").text  # type: ignore[attr-defined]
    assert page.count('type="radio" name="deputies.delegate"') == 20  # noqa: PLR2004
    assert "x" * 81 not in page


@pytest.mark.concept("3.6")
def test_no_search_text_reaches_the_log(
    anna: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """A person search names who is looked for; neither the client library's request
    lines nor anything else may write it to the log."""
    caplog.set_level(logging.DEBUG)
    search(anna, "Cem Yilmaz")
    assert person_requests(world), "the search reached the module"
    leaked = [r.getMessage() for r in caplog.records if "Yilmaz" in r.getMessage()]
    assert leaked == []
    assert not any("q=" in r.getMessage() for r in caplog.records)


@pytest.mark.concept("3.6")
def test_the_access_log_of_the_server_carries_no_query_string() -> None:
    """The settings search of the area itself is a GET with `q`; the server's access
    line keeps the path and drops the query."""
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("10.0.0.1:5000", "GET", "/search?q=Cem+Yilmaz", "1.1", 200),
        None,
    )
    assert QueryFilter().filter(record)
    assert_values_absent_in_text(record.getMessage(), ("Yilmaz",), what="log line")
    assert "/search" in record.getMessage()
