"""Every MUSS criterion of Me shows a passing run on the release candidate.

`docs/traceability.md` cites two runs and lists one row per criterion:

- the module CI run of the release candidate (`ci:<run id>` in a row): the
  run id, event, commit and date, and the result of every job; the jobs that
  run the tests (lint, tests, PostgreSQL) must have passed, every other job
  that did not pass states why;
- the joint run of core, Me and connections on the release candidates
  (`joint:<case>` in a row): run id, protocol, date, duration, result, the
  sha256 of the report and of the bill of materials and the candidate
  commits; the result is a complete pass of exactly the listed cases, each
  with its correlation id.

A row passes when it names the tests of its proof, cites the module CI run
for them, and covers its stack part by a case of the joint run or by one of
exactly three markers:

- `stack part: release-candidate joint run`: the stack part needs the
  assistant or Flow in the stack and is proven in the joint run of the
  release candidate with all modules;
- `release-day evidence (owner step)`: release evidence shown on the release
  day (only on rows proven by release evidence);
- `deferred until Studio and Data are released`: the part that needs Studio
  or Data (only on rows whose note says so).

A row without any run fails; so do an unknown proof or marker, a run or case
that is not the cited one, a named test that does not exist, and any path,
URL or address in the document. Only ME-13-A1 and ME-13-A3 may be marked as
not part of 0.1.0 (owner decision): they cite no run.

Usage: uv run python scripts/check_traceability.py [--file FILE]
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TABLE = "docs/traceability.md"
MAX_BYTES = 512 * 1024
MAX_CELL = 4000

HEADER = "| Criterion | Proof | Tests | Runs | Note |"
CI_HEADING = "### Module CI run"
JOINT_HEADING = "### Joint run"
JOBS_HEADER = "| Job | Result |"
CASES_HEADER = "| Case | Result | Correlation id |"

NOT_IN_RELEASE = "Not in 0.1.0"
PROOFS = frozenset(
    {
        "Module test",
        "Module test + joint test",
        "Joint test",
        "Release evidence",
        NOT_IN_RELEASE,
    }
)
# Proofs that need a test of this repository.
WITH_TESTS = frozenset({"Module test", "Module test + joint test"})
# Proofs with a part in the stack.
WITH_JOINT = frozenset({"Module test + joint test", "Joint test"})
# Adding and deleting an account is done at the connection registry, not in the
# area (owner decision of 24.11.2026).
NOT_IN_RELEASE_ROWS = frozenset({"ME-13-A1", "ME-13-A3"})

STACK = "stack part: release-candidate joint run"
RELEASE_DAY = "release-day evidence (owner step)"
DEFERRED = "deferred until Studio and Data are released"
MARKERS = (STACK, RELEASE_DAY, DEFERRED)
DEFERRED_NOTE = "Deferred until Studio and Data are released"

# The jobs of the module CI that run the tests a row names.
TEST_JOBS = ("Lint and repository checks", "Tests", "PostgreSQL store tests and backup check")

CRITERION = re.compile(r"^ME-\d{2}-A\d{1,2}$")
TEST_REF = re.compile(r"^`(tests/[a-z0-9_]+\.py)::(test_[a-z0-9_]+)`$")
CI_REF = re.compile(r"^`ci:([0-9]{1,20})`$")
JOINT_REF = re.compile(r"^`joint:([a-z0-9][a-z0-9-]{0,79})`$")
TICKED = re.compile(r"^`([^`]{1,200})`$")
COMMIT = re.compile(r"^`([0-9a-f]{40})`( \([^()|]{1,80}\))?$")
SHA256 = re.compile(r"^`([0-9a-f]{64})`$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UUID = re.compile(r"^`[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}`$")
JOB_RESULT = re.compile(r"^(passed|(failed|skipped): .{3,})$")
JOINT_RESULT = re.compile(r"^passed: (\d{1,4}) passed, 0 failed, 0 skipped, 0 open(; .{1,200})?$")

CI_FIELDS = {
    "Run id": re.compile(r"^`([0-9]{1,20})`$"),
    "Event": re.compile(r"^.{3,200}$"),
    "Commit": COMMIT,
    "Date": DATE,
}
JOINT_FIELDS = {
    "Run id": re.compile(r"^`(joint-[a-z]{1,20}-\d{8}T\d{6}Z)`$"),
    "Protocol": re.compile(r"^`(joint-[a-z]{1,20}-\d{8}-\d{4})`$"),
    "Date": DATE,
    "Duration": re.compile(r"^\d{1,6} s$"),
    "Result": re.compile(r"^.{3,300}$"),
    "Report sha256": SHA256,
    "Bill of materials sha256": SHA256,
    "papaia": COMMIT,
    "papaia-me": COMMIT,
    "papaia-connections": COMMIT,
}
# A citation stays public-safe: no path of a host, no URL, no address.
NOT_PUBLIC = (
    re.compile(r"/Users/|/home/|/root/|/private/|/tmp/"),
    re.compile(r"(^|[\s`(])~/"),
    re.compile(r"://"),
    re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b"),
)


class FormatError(ValueError):
    """The document cannot be read as the expected tables."""


@dataclass(frozen=True)
class Row:
    criterion: str
    proof: str
    tests: list[str]
    runs: list[str]
    note: str


@dataclass
class CiRun:
    fields: dict[str, str]
    jobs: dict[str, str]
    findings: list[str] = field(default_factory=list)

    @property
    def run_id(self) -> str:
        return _unticked(self.fields.get("Run id", ""))

    @property
    def commit(self) -> str:
        return _unticked(self.fields.get("Commit", "").split(" ")[0])


@dataclass
class JointRun:
    fields: dict[str, str]
    cases: dict[str, tuple[str, str]]
    findings: list[str] = field(default_factory=list)


def _unticked(value: str) -> str:
    match = TICKED.match(value)
    return match[1] if match else value


def _cells(line: str, width: int) -> list[str]:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    if len(cells) != width or any(len(c) > MAX_CELL for c in cells):
        raise FormatError(f"malformed row: {line.strip()}")
    return cells


def _table(lines: list[str], start: int, width: int) -> list[list[str]]:
    """The rows of the table whose header is at `start` (separator skipped)."""
    if start + 1 >= len(lines) or not lines[start + 1].startswith("| ---"):
        raise FormatError(f"table without separator: {lines[start]}")
    out: list[list[str]] = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        out.append(_cells(line, width))
    return out


def _index(lines: list[str], text: str, start: int = 0) -> int:
    try:
        return lines.index(text, start)
    except ValueError:
        raise FormatError(f"missing: {text}") from None


def _split(cell: str) -> list[str]:
    return [] if cell in ("", "—") else [p.strip() for p in cell.split("<br>")]


def parse_rows(text: str) -> list[Row]:
    """The rows of the criteria table; a malformed line raises FormatError."""
    lines = text.splitlines()
    rows: list[Row] = []
    for criterion, proof, tests, runs, note in _table(lines, _index(lines, HEADER), 5):
        if not CRITERION.match(criterion):
            raise FormatError(f"malformed criterion: {criterion}")
        rows.append(Row(criterion, proof, _split(tests), _split(runs), note))
    return rows


def _fields(
    rows: list[list[str]], expected: dict[str, re.Pattern[str]], label: str
) -> tuple[dict[str, str], list[str]]:
    fields: dict[str, str] = {}
    findings: list[str] = []
    for name, value in rows:
        if name not in expected:
            findings.append(f"{label}: unknown field '{name}'")
        elif name in fields:
            findings.append(f"{label}: field '{name}' appears twice")
        else:
            fields[name] = value
            if not expected[name].match(value):
                findings.append(f"{label}: field '{name}' is malformed")
    findings += [f"{label}: field '{n}' is missing" for n in expected if n not in fields]
    return fields, findings


def parse_ci(text: str) -> CiRun:
    lines = text.splitlines()
    at = _index(lines, CI_HEADING)
    fields, findings = _fields(
        _table(lines, _index(lines, "| Field | Value |", at), 2), CI_FIELDS, "module CI run"
    )
    jobs: dict[str, str] = {}
    for name, result in _table(lines, _index(lines, JOBS_HEADER, at), 2):
        if name in jobs:
            findings.append(f"module CI run: job '{name}' appears twice")
        jobs[name] = result
        if not JOB_RESULT.match(result):
            findings.append(f"module CI run: job '{name}' has no valid result")
    for name in TEST_JOBS:
        if name not in jobs:
            findings.append(f"module CI run: job '{name}' is missing")
        elif jobs[name] != "passed" and JOB_RESULT.match(jobs[name]):
            findings.append(f"module CI run: job '{name}' did not pass")
    return CiRun(fields, jobs, findings)


def parse_joint(text: str) -> JointRun:
    lines = text.splitlines()
    at = _index(lines, JOINT_HEADING)
    fields, findings = _fields(
        _table(lines, _index(lines, "| Field | Value |", at), 2), JOINT_FIELDS, "joint run"
    )
    for key in ("Run id", "Protocol", "Report sha256", "Bill of materials sha256"):
        if key in fields:
            fields[key] = _unticked(fields[key])
    cases: dict[str, tuple[str, str]] = {}
    for case, result, correlation in _table(lines, _index(lines, CASES_HEADER, at), 3):
        name = _unticked(case)
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,79}", name) or name in cases:
            findings.append(f"joint run: malformed or repeated case {case}")
            continue
        cases[name] = (result, correlation)
        if result != "passed":
            findings.append(f"joint run: case {name} did not pass")
        if not UUID.match(correlation):
            findings.append(f"joint run: case {name} has no correlation id")
    match = JOINT_RESULT.match(fields.get("Result", ""))
    if not cases or match is None or int(match[1]) != len(cases):
        findings.append(
            f"joint run: the result is not a complete pass of the {len(cases)} listed cases"
        )
    return JointRun(fields, cases, findings)


def _run_finding(row: Row, ci: CiRun, joint: JointRun) -> str | None:
    """The first finding about the runs cell of a row."""
    seen: set[str] = set()
    for item in row.runs:
        if item in seen:
            return f"run {item} is cited twice"
        seen.add(item)
        if item in MARKERS:
            continue
        if CI_REF.match(item):
            if item != f"`ci:{ci.run_id}`":
                return f"run {item} is not the cited module CI run"
            continue
        case = JOINT_REF.match(item)
        if case:
            if case[1] not in joint.cases:
                return f"{item} is no case of the cited run"
            continue
        return f"unknown run or marker '{item}'"
    return None


def row_finding(row: Row, ci: CiRun, joint: JointRun) -> str | None:
    """The first reason a row does not show a passing run, or None."""
    if row.proof not in PROOFS:
        return f"unknown proof '{row.proof}'"
    if row.proof == NOT_IN_RELEASE:
        if row.criterion not in NOT_IN_RELEASE_ROWS:
            return "only ME-13-A1 and ME-13-A3 are not part of 0.1.0"
        if row.runs or row.tests:
            return "a criterion not part of 0.1.0 cites a run"
        return None if row.note else "Not in 0.1.0 needs a note"
    if not row.runs:
        return "no run"
    finding = _run_finding(row, ci, joint)
    if finding:
        return finding
    has_ci = any(CI_REF.match(r) for r in row.runs)
    has_case = any(JOINT_REF.match(r) for r in row.runs)
    if row.proof in WITH_TESTS and not row.tests:
        return f"{row.proof} names no test"
    # A release evidence row may name a test added after the cited run; the
    # CI run of the release commit is part of its release-day evidence.
    if row.tests and not has_ci and row.proof != "Release evidence":
        return "names tests but not the module CI run"
    if has_ci and not row.tests:
        return "cites the module CI run but names no test"
    if row.proof != "Module test" and not row.note:
        return f"{row.proof} needs a note"
    if row.proof == "Module test + joint test" and "joint test" not in row.note:
        return "the note does not name the joint part"
    if row.proof == "Module test" and (has_case or STACK in row.runs or DEFERRED in row.runs):
        return "a module test row cites a joint part"
    if row.proof in WITH_JOINT and not (has_case or STACK in row.runs or DEFERRED in row.runs):
        return "the joint part has no case and no marker"
    if row.proof == "Release evidence" and RELEASE_DAY not in row.runs:
        return f"release evidence without '{RELEASE_DAY}'"
    if row.proof != "Release evidence" and RELEASE_DAY in row.runs:
        return f"'{RELEASE_DAY}' on {row.proof.lower()}"
    if (DEFERRED in row.runs) != (DEFERRED_NOTE in row.note):
        return "the deferred marker and the note disagree"
    return None


def functions_of_tests(root: Path) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for path in sorted((root / "tests").glob("test_*.py")):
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


def missing_tests(rows: list[Row], root: Path) -> list[str]:
    """The test references of the table that name no test of this repository."""
    known = {f"{path}::{node.name}" for path, node in functions_of_tests(root)}
    out: list[str] = []
    for row in rows:
        for ref in row.tests:
            match = TEST_REF.match(ref)
            if match is None or f"{match[1]}::{match[2]}" not in known:
                out.append(f"{row.criterion}: {ref}")
    return out


def untagged(rows: list[Row], root: Path) -> list[str]:
    """The tests tagged with a criterion of the table but not named in its row."""
    named = {row.criterion: {r.strip("`") for r in row.tests} for row in rows}
    out: list[str] = []
    for path, node in functions_of_tests(root):
        for criterion in tagged(node):
            if criterion in named and f"{path}::{node.name}" not in named[criterion]:
                out.append(f"{criterion}: {path}::{node.name} is not named in its row")
    return out


def public_safe(text: str) -> list[str]:
    out: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if any(p.search(line) for p in NOT_PUBLIC):
            out.append(f"line {number} is not public-safe (path, URL or address)")
    return out


def check(text: str, root: Path) -> list[str]:
    """Every finding of the document; empty when every MUSS row shows its run."""
    try:
        rows = parse_rows(text)
        ci = parse_ci(text)
        joint = parse_joint(text)
    except FormatError as err:
        return [str(err)]
    out = ci.findings + joint.findings
    for row in rows:
        finding = row_finding(row, ci, joint)
        if finding:
            out.append(f"{row.criterion}: {finding}")
    out += missing_tests(rows, root)
    out += public_safe(text)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, default=REPO_ROOT / TABLE)
    args = parser.parse_args(argv)
    path: Path = args.file
    if path.stat().st_size > MAX_BYTES:
        print(f"{path.name}: larger than {MAX_BYTES} bytes", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8")
    findings = check(text, REPO_ROOT)
    if not findings:
        findings = untagged(parse_rows(text), REPO_ROOT)
    for finding in findings:
        print(finding)
    if findings:
        return 1
    rows = parse_rows(text)
    ci = parse_ci(text)
    joint = parse_joint(text)
    print(
        f"traceability: {len(rows)} MUSS rows, module CI run {ci.run_id}, "
        f"{len(joint.cases)} cases of joint run {joint.fields['Run id']}; "
        "every MUSS row shows its run"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
