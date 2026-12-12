"""The traceability table of the MUSS criteria (`docs/traceability.md`).

Every MUSS criterion of the area has a row; no row is empty; every test the
table names exists; a test tagged with a criterion is named in its row, so the
table cannot fall behind the tests; and every row shows the passing run that
proves it on the release candidate (`scripts/check_traceability.py`, part of
`make lint`).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import check_traceability as ct
import pytest

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "docs" / "traceability.md"
SCRIPT = ROOT / "scripts" / "check_traceability.py"
CRITERION = re.compile(r"^ME-(\d{2})-A(\d+)$")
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
# Rows whose stack part needs the assistant or Flow in the stack: proven in the
# joint run of the release candidate with all modules, which follows Me's release.
STACK_ROWS = frozenset(
    {
        "ME-04-A3", "ME-05-A4", "ME-07-A3", "ME-07-A4", "ME-07-A5", "ME-07-A6", "ME-07-A8",
        "ME-14-A3", "ME-19-A3", "ME-30-A3", "ME-30-A4", "ME-31-A2", "ME-34-A3", "ME-36-A2",
        "ME-37-A2", "ME-41-A2", "ME-44-A3",
    }
)  # fmt: skip
RELEASE_DAY_ROWS = frozenset({"ME-22-A1", "ME-29-A1", "ME-29-A4"})
# The joint run of core, Me and Connect on the release candidates.
JOINT_RUN = "joint-cme-20261127T063650Z"
JOINT_PROTOCOL = "joint-cme-20261127-0736"
JOINT_REPORT = "ccc7c505d54bd176fb45d9ef2a7b0d28ec387050721498795aafa6fd48c5a2a6"
JOINT_BOM = "d5a0c9f0dccf1c55f28cf0ee0c7dd8ca2765ae79a71775af14225823fd9e22b8"
CI_RUN = "48985301242"
CI_COMMIT = "18f9d1880a896653f072c53e899207be90b3154e"

FIXTURE = """# Traceability

## Runs on the release candidate

### Module CI run

| Field | Value |
| --- | --- |
| Run id | `100` |
| Event | push to `releases/0.1.0` |
| Commit | `0123456789abcdef0123456789abcdef01234567` |
| Date | 2026-11-27 |

| Job | Result |
| --- | --- |
| Lint and repository checks | passed |
| Tests | passed |
| PostgreSQL store tests and backup check | passed |
| Image build | failed: only the upload of the report |

### Joint run

| Field | Value |
| --- | --- |
| Run id | `joint-cme-20261127T063650Z` |
| Protocol | `joint-cme-20261127-0736` |
| Date | 2026-11-27 |
| Duration | 552 s |
| Result | passed: 2 passed, 0 failed, 0 skipped, 0 open |
| Report sha256 | `ccc7c505d54bd176fb45d9ef2a7b0d28ec387050721498795aafa6fd48c5a2a6` |
| Bill of materials sha256 | `d5a0c9f0dccf1c55f28cf0ee0c7dd8ca2765ae79a71775af14225823fd9e22b8` |
| papaia | `319bc35862e75373b0938db32c2cc33ffec53f9d` |
| papaia-me | `3e5f49044e379901ff7d041e96fbcf4792e061d1` |
| papaia-connect | `120b4e7c9cd7b279ea1468840140b5b6efe1c414` |

#### Cases of the joint run

| Case | Result | Correlation id |
| --- | --- | --- |
| `install-start` | passed | `01a21bb8-f27e-7cfd-a419-9b0d46654381` |
| `me-sign-in` | passed | `01a21bba-3436-77f8-a8e5-15ee0f6e07db` |

## Criteria

| Criterion | Proof | Tests | Runs | Note |
| --- | --- | --- | --- | --- |
{rows}
"""
TEST = "`tests/test_shell_pages.py::test_search_finds_a_group_by_its_title`"
ROWS = {
    "module": f"| ME-01-A2 | Module test | {TEST} | `ci:100` |  |",
    "joint": f"| ME-01-A3 | Module test + joint test | {TEST} | `ci:100`<br>`joint:me-sign-in` "
    "| Sign-in in the stack: joint test. |",
    "stack": f"| ME-03-A1 | Module test + joint test | {TEST} | `ci:100`<br>"
    "stack part: release-candidate joint run | The real assistant: joint test. |",
    "deferred": f"| ME-20-A1 | Module test + joint test | {TEST} | `ci:100`<br>"
    "deferred until Studio and Data are released | Studio and Data: joint test. "
    "Deferred until Studio and Data are released. |",
    "release": "| ME-29-A1 | Release evidence | — | release-day evidence (owner step) "
    "| Run list on the release day. |",
    "joint-only": "| ME-44-A1 | Joint test | — | `joint:install-start` | Installation. |",
    "not-in-release": "| ME-13-A1 | Not in 0.1.0 | — | — | Done at the registry. |",
}


def document(*rows: str) -> str:
    return FIXTURE.replace("{rows}", "\n".join(rows))


def findings(*rows: str) -> list[str]:
    return ct.check(document(*rows), ROOT)


@pytest.fixture(scope="module")
def table() -> str:
    return TABLE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def rows(table: str) -> list[ct.Row]:
    return ct.parse_rows(table)


def by_id(rows: list[ct.Row]) -> dict[str, ct.Row]:
    return {r.criterion: r for r in rows}


# --- The table of this repository -------------------------------------------


def test_the_table_passes_the_check(table: str) -> None:
    assert ct.check(table, ROOT) == []


def test_every_tagged_test_is_named_in_its_row(rows: list[ct.Row]) -> None:
    assert ct.untagged(rows, ROOT) == []


def test_a_tagged_test_missing_from_its_row_is_found(rows: list[ct.Row]) -> None:
    row = by_id(rows)["ME-07-A8"]
    stripped = ct.Row(row.criterion, row.proof, [], row.runs, row.note)
    assert ct.untagged([stripped], ROOT) != []


def test_every_muss_criterion_has_exactly_one_row(rows: list[ct.Row]) -> None:
    ids = [r.criterion for r in rows]
    assert len(ids) == len(set(ids)), "a criterion has two rows"
    expected = {f"{req}-A{n}" for req, count in MUSS.items() for n in range(1, count + 1)}
    assert expected | ADDED == set(ids)
    # In the order of the requirement list.
    keys = [tuple(int(g) for g in CRITERION.match(i).groups()) for i in ids]  # type: ignore[union-attr]
    assert keys == sorted(keys)


def test_no_row_is_open(rows: list[ct.Row]) -> None:
    assert {r.proof for r in rows} <= ct.PROOFS
    assert "Open" not in ct.PROOFS
    assert all(r.runs for r in rows if r.proof != ct.NOT_IN_RELEASE)


def test_the_cited_module_ci_run_is_the_one_of_the_release_candidate(table: str) -> None:
    ci = ct.parse_ci(table)
    assert (ci.run_id, ci.commit) == (CI_RUN, CI_COMMIT)
    for job in ct.TEST_JOBS:
        assert ci.jobs[job] == "passed"
    # Every job that runs on a push passed; the pull-request check does not run on a push.
    for job, result in ci.jobs.items():
        if job == "DCO, Conventional Commits and PR title":
            assert result.startswith("skipped: ")
        else:
            assert result == "passed", job


def test_the_cited_joint_run_is_the_rerun_on_the_candidates(table: str) -> None:
    joint = ct.parse_joint(table)
    assert joint.fields["Run id"] == JOINT_RUN
    assert joint.fields["Protocol"] == JOINT_PROTOCOL
    assert joint.fields["Report sha256"] == JOINT_REPORT
    assert joint.fields["Bill of materials sha256"] == JOINT_BOM
    assert joint.fields["papaia-me"].startswith("`3e5f490")
    assert joint.fields["papaia"].startswith("`319bc35")
    assert len(joint.cases) == 27


def test_the_rows_whose_stack_part_needs_the_assistant_or_flow_carry_the_marker(
    rows: list[ct.Row],
) -> None:
    rows_by_id = by_id(rows)
    for criterion in STACK_ROWS:
        assert ct.STACK in rows_by_id[criterion].runs, criterion


def test_the_branch_protection_and_the_image_pull_are_release_day_evidence(
    rows: list[ct.Row],
) -> None:
    rows_by_id = by_id(rows)
    for criterion in RELEASE_DAY_ROWS:
        row = rows_by_id[criterion]
        assert ct.RELEASE_DAY in row.runs, criterion
        # The rules file and its test are cited now.
        assert row.tests, criterion
    for criterion in ("ME-29-A1", "ME-29-A4"):
        assert (
            "`tests/test_branch_rules.py::test_the_branch_rules_require_every_job_a_pull_request_runs`"
            in rows_by_id[criterion].tests
        )


def test_the_accounts_of_the_registry_cite_the_joint_case_and_the_page_cases(
    rows: list[ct.Row],
) -> None:
    rows_by_id = by_id(rows)
    for criterion in ("ME-13-A2", "ME-13-A4"):
        row = rows_by_id[criterion]
        assert "`joint:me-connections-reads-granted`" in row.runs
        assert ct.STACK in row.runs
    assert "P31-me-lists-and-ends" in rows_by_id["ME-13-A2"].note
    assert "P31-me-foreign-person" in rows_by_id["ME-13-A4"].note
    for criterion in ("ME-13-A1", "ME-13-A3"):
        row = rows_by_id[criterion]
        assert row.proof == ct.NOT_IN_RELEASE
        assert row.runs == []


def test_the_test_message_is_proven_by_module_tests_and_the_joint_run(
    rows: list[ct.Row],
) -> None:
    """ME-07-A8: the area's and prefs' part by module tests; arrival within 60 s in
    the test mailbox and in the chat in the joint run of the release candidate."""
    row = by_id(rows)["ME-07-A8"]
    assert row.proof == "Module test + joint test"
    files = {ref.strip("`").split("::")[0] for ref in row.tests}
    assert {"tests/test_prefs_channel_test.py", "tests/test_notifications.py"} <= files
    assert f"`ci:{CI_RUN}`" in row.runs
    assert ct.STACK in row.runs
    assert "60 s" in row.note
    # The assistant's chat route is proven by the assistant's own module tests.
    assert "papaia-assist" in row.note


def test_lint_runs_the_check() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    lint = next(line for line in makefile.splitlines() if line.startswith("lint:"))
    assert " check-traceability " in lint
    assert "scripts/check_traceability.py" in makefile


# --- The check on fixtures --------------------------------------------------


def test_a_complete_fixture_passes() -> None:
    assert findings(*ROWS.values()) == []


def test_a_fixture_row_without_a_run_fails() -> None:
    row = f"| ME-01-A2 | Module test | {TEST} | — |  |"
    assert findings(row) == ["ME-01-A2: no run"]


def test_a_row_with_tests_but_without_the_module_ci_run_fails() -> None:
    row = (
        "| ME-44-A1 | Module test + joint test | "
        + TEST
        + " | `joint:install-start` | joint test |"
    )
    assert findings(row) == ["ME-44-A1: names tests but not the module CI run"]


def test_the_module_ci_run_without_a_test_fails() -> None:
    row = "| ME-44-A1 | Joint test | — | `ci:100`<br>`joint:install-start` | Installation. |"
    assert findings(row) == ["ME-44-A1: cites the module CI run but names no test"]


@pytest.mark.parametrize(
    ("runs", "finding"),
    [
        ("`ci:101`", "ME-01-A2: run `ci:101` is not the cited module CI run"),
        ("`ci:100`<br>later", "ME-01-A2: unknown run or marker 'later'"),
        ("`ci:100`<br>stack part: later", "ME-01-A2: unknown run or marker 'stack part: later'"),
        ("`ci:100`<br>`ci:100`", "ME-01-A2: run `ci:100` is cited twice"),
    ],
)
def test_an_unknown_run_or_marker_fails(runs: str, finding: str) -> None:
    assert findings(f"| ME-01-A2 | Module test | {TEST} | {runs} |  |") == [finding]


def test_a_case_outside_the_cited_run_fails() -> None:
    row = "| ME-44-A1 | Joint test | — | `joint:install-everything` | Installation. |"
    assert findings(row) == ["ME-44-A1: `joint:install-everything` is no case of the cited run"]


def test_a_joint_part_without_a_case_or_a_marker_fails() -> None:
    row = f"| ME-03-A1 | Module test + joint test | {TEST} | `ci:100` | joint test |"
    assert findings(row) == ["ME-03-A1: the joint part has no case and no marker"]


def test_a_joint_case_on_a_module_test_row_fails() -> None:
    row = f"| ME-01-A2 | Module test | {TEST} | `ci:100`<br>`joint:me-sign-in` |  |"
    assert findings(row) == ["ME-01-A2: a module test row cites a joint part"]


def test_release_evidence_needs_the_release_day_marker() -> None:
    row = "| ME-29-A1 | Release evidence | — | `joint:install-start` | Run list. |"
    assert findings(row) == [
        "ME-29-A1: release evidence without 'release-day evidence (owner step)'"
    ]


def test_the_release_day_marker_only_marks_release_evidence() -> None:
    row = f"| ME-01-A2 | Module test | {TEST} | `ci:100`<br>release-day evidence (owner step) |  |"
    assert findings(row) == ["ME-01-A2: 'release-day evidence (owner step)' on module test"]


def test_the_deferred_marker_and_the_deferred_note_go_together() -> None:
    without_note = f"| ME-20-A1 | Module test + joint test | {TEST} | `ci:100`<br>" + (
        "deferred until Studio and Data are released | Studio and Data: joint test. |"
    )
    without_marker = f"| ME-20-A1 | Module test + joint test | {TEST} | `ci:100`<br>" + (
        "stack part: release-candidate joint run | joint test. "
        "Deferred until Studio and Data are released. |"
    )
    assert findings(without_note) == ["ME-20-A1: the deferred marker and the note disagree"]
    assert findings(without_marker) == ["ME-20-A1: the deferred marker and the note disagree"]


@pytest.mark.parametrize(
    ("row", "finding"),
    [
        ("| ME-01-A1 | Open | — | — | later |", "ME-01-A1: unknown proof 'Open'"),
        (
            "| ME-01-A1 | Not in 0.1.0 | — | — | later |",
            "ME-01-A1: only ME-13-A1 and ME-13-A3 are not part of 0.1.0",
        ),
        (
            "| ME-13-A1 | Not in 0.1.0 | — | `joint:me-sign-in` | later |",
            "ME-13-A1: a criterion not part of 0.1.0 cites a run",
        ),
        ("| ME-01-A1 | Module test |  | `ci:100` | |", "ME-01-A1: Module test names no test"),
        (
            "| ME-01-A1 | Joint test | — | `joint:me-sign-in` |  |",
            "ME-01-A1: Joint test needs a note",
        ),
        (
            f"| ME-01-A1 | Module test + joint test | {TEST} "
            "| `ci:100`<br>`joint:me-sign-in` | x |",
            "ME-01-A1: the note does not name the joint part",
        ),
    ],
)
def test_an_open_empty_or_unknown_row_fails(row: str, finding: str) -> None:
    assert findings(row) == [finding]


def test_a_test_that_does_not_exist_fails() -> None:
    row = (
        "| ME-01-A2 | Module test | `tests/test_shell_pages.py::test_nothing_like_this` "
        "| `ci:100` |  |"
    )
    assert findings(row) == ["ME-01-A2: `tests/test_shell_pages.py::test_nothing_like_this`"]


def test_a_malformed_row_fails() -> None:
    assert findings("| ME-01-A2 | Module test | x |") == [
        "malformed row: | ME-01-A2 | Module test | x |"
    ]


# --- The citation -------------------------------------------------------------


def replace(old: str, new: str) -> list[str]:
    text = document(*ROWS.values())
    assert old in text
    return ct.check(text.replace(old, new), ROOT)


def test_a_failed_case_of_the_joint_run_fails() -> None:
    old = "| `me-sign-in` | passed |"
    assert replace(old, "| `me-sign-in` | failed |") == [
        "joint run: case me-sign-in did not pass",
    ]


def test_a_case_without_a_correlation_id_fails() -> None:
    old = "`01a21bba-3436-77f8-a8e5-15ee0f6e07db`"
    assert replace(old, "—") == ["joint run: case me-sign-in has no correlation id"]


@pytest.mark.parametrize(
    "result",
    [
        "passed: 3 passed, 0 failed, 0 skipped, 0 open",
        "passed: 2 passed, 1 failed, 0 skipped, 0 open",
        "failed: 2 passed, 0 failed, 0 skipped, 0 open",
        "passed: 2 passed, 0 failed, 0 skipped, 1 open",
    ],
)
def test_a_joint_result_that_is_not_a_complete_pass_of_the_cases_fails(result: str) -> None:
    old = "passed: 2 passed, 0 failed, 0 skipped, 0 open"
    assert replace(old, result) == [
        "joint run: the result is not a complete pass of the 2 listed cases"
    ]


@pytest.mark.parametrize(
    ("old", "new", "finding"),
    [
        ("| Report sha256 |", "| Report digest |", "joint run: unknown field 'Report digest'"),
        (
            "| papaia-me | `3e5f49044e379901ff7d041e96fbcf4792e061d1` |\n",
            "",
            "joint run: field 'papaia-me' is missing",
        ),
        (
            "`ccc7c505d54bd176fb45d9ef2a7b0d28ec387050721498795aafa6fd48c5a2a6`",
            "`ccc7c505`",
            "joint run: field 'Report sha256' is malformed",
        ),
        (
            "| Commit | `0123456789abcdef0123456789abcdef01234567` |\n",
            "",
            "module CI run: field 'Commit' is missing",
        ),
        (
            "| Run id | `100` |",
            "| Run id | `run-100` |",
            "module CI run: field 'Run id' is malformed",
        ),
    ],
)
def test_a_citation_with_a_missing_unknown_or_malformed_field_fails(
    old: str, new: str, finding: str
) -> None:
    assert finding in replace(old, new)


def test_a_module_ci_run_whose_tests_did_not_pass_fails() -> None:
    assert replace("| Tests | passed |", "| Tests | failed: two tests |") == [
        "module CI run: job 'Tests' did not pass",
    ]


def test_a_job_that_did_not_pass_needs_its_reason() -> None:
    old = "| Image build | failed: only the upload of the report |"
    assert replace(old, "| Image build | failed |") == [
        "module CI run: job 'Image build' has no valid result",
    ]


@pytest.mark.parametrize(
    "leak",
    [
        "/Users/someone/evidence",
        "~/evidence/report.json",
        "https://example.org/run/1",
        "10.211.249.4",
        "/home/someone/report.json",
    ],
)
def test_a_path_a_url_or_an_address_fails(leak: str) -> None:
    found = replace("## Criteria", f"See {leak}.\n\n## Criteria")
    assert any("not public-safe" in f for f in found), found


# --- The command -------------------------------------------------------------


def test_the_command_passes_on_the_table() -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False, cwd=ROOT
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "every MUSS row shows its run" in proc.stdout


def test_the_command_fails_on_a_row_without_a_run(tmp_path: Path) -> None:
    path = tmp_path / "traceability.md"
    path.write_text(document(f"| ME-01-A2 | Module test | {TEST} | — |  |"), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--file", str(path)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert proc.returncode == 1
    assert "ME-01-A2: no run" in proc.stdout


def test_the_command_refuses_a_file_over_the_limit(tmp_path: Path) -> None:
    path = tmp_path / "traceability.md"
    path.write_text("x" * (ct.MAX_BYTES + 1), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--file", str(path)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert proc.returncode == 2
