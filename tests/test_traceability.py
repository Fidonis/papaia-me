"""The traceability table of the MUSS criteria (`docs/traceability.md`).

Every MUSS criterion of the area has a row; no row is empty; every test the
table names exists; and a test tagged with a criterion is named in its row, so
the table cannot fall behind the tests.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "docs" / "traceability.md"
HEADER = "| Criterion | Proof | Tests | Note |"
PROOFS = frozenset(
    {"Module test", "Module test + joint test", "Joint test", "Release evidence", "Open"}
)
# Proofs that need a test of this repository.
WITH_TESTS = frozenset({"Module test", "Module test + joint test"})
CRITERION = re.compile(r"^ME-(\d{2})-A(\d+)$")
TEST_REF = re.compile(r"^`(tests/[a-z0-9_]+\.py)::(test_[a-z0-9_]+)`$")
# The MUSS requirements of Me and the number of criteria of the frozen list.
MUSS = {
    "ME-01": 3, "ME-02": 4, "ME-03": 4, "ME-04": 3, "ME-05": 4, "ME-06": 5, "ME-07": 7,
    "ME-09": 3, "ME-10": 5, "ME-11": 4, "ME-12": 4, "ME-13": 4, "ME-14": 5, "ME-15": 4,
    "ME-17": 2, "ME-18": 5, "ME-19": 3, "ME-20": 2, "ME-22": 3, "ME-23": 2, "ME-24": 3,
    "ME-25": 2, "ME-26": 2, "ME-27": 3, "ME-28": 4, "ME-29": 4, "ME-30": 5, "ME-31": 2,
    "ME-32": 4, "ME-33": 3, "ME-34": 4, "ME-35": 4, "ME-36": 3, "ME-37": 3, "ME-40": 3,
    "ME-41": 3, "ME-42": 5, "ME-43": 3, "ME-44": 3, "ME-45": 3, "ME-46": 3,
}  # fmt: skip
# Criteria the module specification adds to a MUSS requirement.
ADDED = frozenset(
    {"ME-03-A5", "ME-04-A4", "ME-06-A6", "ME-06-A7", "ME-07-A8", "ME-12-A5", "ME-27-A4"}
)


Row = tuple[str, str, list[str], str]


def parse(text: str) -> list[Row]:
    """The rows of the criteria table; a malformed line fails."""
    lines = text.splitlines()
    start = lines.index(HEADER) + 2
    rows: list[Row] = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        assert len(cells) == 4, line  # noqa: PLR2004
        criterion, proof, tests, note = cells
        refs = [] if tests in ("", "—") else tests.split("<br>")
        rows.append((criterion, proof, refs, note))
    return rows


def functions_of_tests() -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test_"
            ):
                yield f"tests/{path.name}", node


def tagged(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """The criteria a test names in its `concept` mark."""
    out: list[str] = []
    for deco in node.decorator_list:
        if isinstance(deco, ast.Call) and getattr(deco.func, "attr", "") == "concept":
            out += [
                a.value
                for a in deco.args
                if isinstance(a, ast.Constant)
                and isinstance(a.value, str)
                and CRITERION.match(a.value)
            ]
    return out


@pytest.fixture(scope="module")
def rows() -> list[Row]:
    return parse(TABLE.read_text(encoding="utf-8"))


def test_every_muss_criterion_has_exactly_one_row(rows: list[Row]) -> None:
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids)), "a criterion has two rows"
    expected = {f"{req}-A{n}" for req, count in MUSS.items() for n in range(1, count + 1)}
    assert expected | ADDED == set(ids)
    # In the order of the requirement list.
    keys = [tuple(int(g) for g in CRITERION.match(i).groups()) for i in ids]  # type: ignore[union-attr]
    assert keys == sorted(keys)


def empty_cells(rows: list[Row]) -> list[str]:
    """The rows whose proof is unknown or whose cells leave the proof open."""
    out: list[str] = []
    for criterion, proof, refs, note in rows:
        if proof not in PROOFS:
            out.append(f"{criterion}: unknown proof")
        elif proof in WITH_TESTS and not refs:
            out.append(f"{criterion}: {proof} names no test")
        elif proof not in WITH_TESTS and not note:
            out.append(f"{criterion}: {proof} needs a note")
        elif proof == "Module test + joint test" and "joint test" not in note:
            out.append(f"{criterion}: the note does not name the joint part")
    return out


def missing_tests(rows: list[Row]) -> list[str]:
    """The test references of the table that name no test of this repository."""
    known = {f"{path}::{node.name}" for path, node in functions_of_tests()}
    out: list[str] = []
    for criterion, _proof, refs, _note in rows:
        for ref in refs:
            match = TEST_REF.match(ref)
            if match is None or f"{match[1]}::{match[2]}" not in known:
                out.append(f"{criterion}: {ref}")
    return out


def test_no_row_is_empty(rows: list[Row]) -> None:
    assert empty_cells(rows) == []


def test_every_named_test_exists(rows: list[Row]) -> None:
    assert missing_tests(rows) == []


def test_every_tagged_test_is_named_in_its_row(rows: list[Row]) -> None:
    named = {criterion: {r.strip("`") for r in refs} for criterion, _p, refs, _n in rows}
    for path, node in functions_of_tests():
        for criterion in tagged(node):
            if criterion in named:
                assert f"{path}::{node.name}" in named[criterion], (criterion, node.name)


@pytest.mark.parametrize(
    "line",
    [
        "| ME-01-A1 | Module test |  | |",
        "| ME-01-A1 | Joint test | — |  |",
        "| ME-01-A1 | Maybe | — | later |",
    ],
)
def test_an_empty_or_unknown_cell_fails(line: str) -> None:
    text = f"{HEADER}\n| --- | --- | --- | --- |\n{line}\n"
    assert len(empty_cells(parse(text))) == 1


def test_a_test_that_does_not_exist_fails() -> None:
    text = (
        f"{HEADER}\n| --- | --- | --- | --- |\n"
        "| ME-01-A1 | Module test | `tests/test_shell_pages.py::test_nothing_like_this` | |\n"
    )
    assert missing_tests(parse(text)) == [
        "ME-01-A1: `tests/test_shell_pages.py::test_nothing_like_this`"
    ]


def test_the_test_message_is_proven_by_module_tests_and_the_joint_run(rows: list[Row]) -> None:
    """ME-07-A8: the area's and prefs' part by module tests; arrival within 60 s in
    the test mailbox and in the chat in the joint run of the release candidate."""
    row = next(r for r in rows if r[0] == "ME-07-A8")
    _criterion, proof, refs, note = row
    assert proof == "Module test + joint test"
    files = {ref.strip("`").split("::")[0] for ref in refs}
    assert {"tests/test_prefs_channel_test.py", "tests/test_notifications.py"} <= files
    assert "stack part: release-candidate joint run" in note
    assert "60 s" in note
