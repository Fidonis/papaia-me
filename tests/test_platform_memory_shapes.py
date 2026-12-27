"""The answers of the memory service are read into fixed shapes or refused as a whole."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from app.core import platform_memory as pm
from app.core.modules import WriteResult
from standins.idp import IdP
from standins.platform_memory import (
    Own,
    PlatformMemory,
    Refused,
    SharedEntry,
    Suggested,
    Team,
)

ME = "p-anna"
TEAM = Team("t-1", "Vertrieb", "/vertrieb")


@pytest.fixture(scope="module")
def answers() -> dict[str, dict[str, Any]]:
    m = PlatformMemory(IdP())
    m.own[ME] = [Own("Eins.", "rule")]
    m.teams, m.members, m.editors = [TEAM], {ME: [TEAM.id]}, {TEAM.id: {ME}}
    m.versions = [SharedEntry(TEAM.id, "Zwei.")]
    m.suggestions = [Suggested(TEAM.id, ME, "Drei.")]

    def ask(path: str, **query: str) -> dict[str, Any]:
        return m.answer("GET", path, query, None, {"sub": ME}, None)[1]

    entry = m.versions[0].id
    return {
        "overview": ask("/api/me"),
        "preview": ask("/api/me/preview", module="chat"),
        "items": ask("/api/me/memory/items"),
        "mine": ask("/api/shared/mine"),
        "scope": ask("/api/shared/scopes/t-1"),
        "history": ask(f"/api/shared/scopes/t-1/entries/{entry}/history"),
    }


READERS = {
    "overview": pm._overview,
    "preview": pm._preview,
    "items": pm._items,
    "mine": pm._mine,
    "scope": lambda body: pm._scope(body, pm.Team("t-1", "Vertrieb", "/vertrieb")),
    "history": lambda body: [pm._version(v) for v in body["versions"]],
}


@pytest.mark.parametrize("name", sorted(READERS))
def test_an_answer_as_documented_is_read(name: str, answers: dict[str, dict[str, Any]]) -> None:
    assert READERS[name](answers[name])  # type: ignore[no-untyped-call]


BROKEN: list[tuple[str, tuple[Any, ...], Any]] = [
    ("overview", ("contract",), 3),
    ("overview", ("groups", "learning", "values", "learning"), "always"),
    ("overview", ("groups", "learning", "values", "enabled"), "yes"),
    ("overview", ("groups", "learning", "values", "modules_off"), ["mail"]),
    ("overview", ("groups", "memory", "count"), -1),
    ("overview", ("groups", "memory", "count"), True),
    ("overview", ("groups", "memory", "etag"), 'x"\r\nX-Evil: 1'),
    ("overview", ("groups", "proposals"), None),
    ("preview", ("entries", 0, "level"), "ward"),
    ("preview", ("entries", 0, "kind"), "order"),
    ("preview", ("entries", 0, "binding"), 1),
    ("preview", ("entries", 0, "text"), None),
    ("preview", ("entries", 0, "text"), "x" * 5000),
    ("preview", ("entries",), {"0": {}}),
    ("preview", ("left_out",), None),
    ("items", ("items", 0, "id"), "../../x"),
    ("items", ("items", 0, "etag"), "bare"),
    ("items", ("items", 0, "fields", "scope"), "everything"),
    ("items", ("items", 0, "fields", "origin", "created_by"), "module"),
    ("items", ("items", 0, "fields", "origin", "created_at"), "yesterday"),
    ("items", ("items", 0, "operations"), "update"),
    ("items", ("items", 0, "fields", "expires"), "2027-02-30"),
    ("items", ("items", 0, "fields", "expires"), "bald"),
    ("items", ("items", 0, "fields", "instead_of"), 7),
    ("items", ("next_page_token",), "a b"),
    ("mine", ("installation", "learning"), "no"),
    ("mine", ("company", "on"), None),
    ("mine", ("teams", 0, "id"), "a/b"),
    ("mine", ("teams", 0, "entries", 0, "data_class"), "secret"),
    ("mine", ("suggestions", 0, "source"), "robot"),
    ("mine", ("suggestions", 0, "entry_id"), "x"),
    ("scope", ("limits", "entries"), None),
    ("scope", ("four_eyes",), "true"),
    ("history", ("versions", 0, "withdrawn"), None),
]


@pytest.mark.parametrize(
    ("valid", "text"),
    [(pm.valid_id, "3f0c7a52-1111-4000-8000-000000000001"), (pm.valid_scope, "company")],
)
def test_nothing_with_a_line_break_becomes_part_of_an_address(
    valid: Callable[[str], bool], text: str
) -> None:
    assert valid(text)
    assert not valid(text + "\n")


@pytest.mark.parametrize(("name", "place", "value"), BROKEN)
def test_one_value_outside_its_shape_refuses_the_whole_answer(
    name: str, place: tuple[Any, ...], value: Any, answers: dict[str, dict[str, Any]]
) -> None:
    body = copy.deepcopy(answers[name])
    node: Any = body
    for step in place[:-1]:
        node = node[step]
    node[place[-1]] = value
    with pytest.raises(pm.ShapeError) as refused:
        READERS[name](body)  # type: ignore[no-untyped-call]
    # The error names the place, never the value.
    assert not isinstance(value, str) or value not in str(refused.value)


def test_a_list_beyond_its_bound_is_refused(answers: dict[str, dict[str, Any]]) -> None:
    body = copy.deepcopy(answers["preview"])
    body["entries"] *= pm.MAX_ROWS + 1
    with pytest.raises(pm.ShapeError):
        pm._preview(body)


def test_hidden_characters_of_an_answer_are_not_shown(answers: dict[str, dict[str, Any]]) -> None:
    body = copy.deepcopy(answers["preview"])
    body["entries"][0]["text"] = "a" + chr(0x202E) + "b" + chr(0x200B) + "c\nd"
    assert pm._preview(body).entries[0].text == "abc d"


@pytest.mark.parametrize(
    ("raw", "line"),
    [
        ("a\r\nb", "a b"),
        ("a\n\n\tb", "a b"),
        (" a ", "a"),
        ("a  b", "a  b"),
        ("a\u200bb", "a\u200bb"),
    ],
)
def test_a_typed_text_becomes_one_line_and_hides_nothing(raw: str, line: str) -> None:
    assert pm.one_line(raw) == line


def test_a_write_without_a_readable_entry_offers_no_way_back() -> None:
    assert pm.item_of(WriteResult("ok")) is None
    assert pm.item_of(WriteResult("ok", item={"id": "x"})) is None


@pytest.mark.parametrize(
    ("path", "known", "above"),
    [
        ("/vertrieb", [], ""),
        ("/vertrieb/innen", [("/vertrieb", "Vertrieb")], "Vertrieb"),
        ("/a/b/c", [("/a", "Alpha")], "Alpha › b"),
    ],
)
def test_the_groups_above_a_team_are_named(
    path: str, known: list[tuple[str, str]], above: str
) -> None:
    team = pm.Team("t", "T", path)
    assert team.above([pm.Team(p, name, p) for p, name in known]) == above


def test_the_stand_in_refuses_as_the_service_does() -> None:
    m = PlatformMemory(IdP())
    path = "/api/me/memory/items"
    claims = {"sub": ME}
    with pytest.raises(Refused) as full:
        m.max_entries = 0
        m.answer("POST", path, {}, {"text": "x"}, claims, None)
    assert (full.value.status, full.value.more["module_code"]) == (422, "memory.full")
    m.max_entries = 100
    _status, made = m.answer("POST", path, {}, {"text": "x"}, claims, None)
    change = f"{path}/{made['item']['id']}/update"
    for etag, status in ((None, 428), ('"old"', 412)):
        with pytest.raises(Refused) as refused:
            m.answer("POST", change, {}, {}, claims, etag)
        assert refused.value.status == status
