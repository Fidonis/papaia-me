"""Self test of the image scan gate on two seeded reports (make scan-gate-selftest).

A gate that stopped gating would let every image through unnoticed. This runs
the seeded report with one CRITICAL and one HIGH finding that have a fix
through the gate (it must fail and name both ids and packages) and the seeded
report with one CRITICAL and one HIGH finding without a fix (it must pass and
list both, one line each in the no-fix list). It needs neither Docker nor the
scanner, so CI runs it on every pull request before the image is built.

Exit codes: 0 the gate behaves, 1 it does not, 2 a seeded report is unreadable.

Usage: uv run python scripts/scan_gate_selftest.py [--fixable FILE] [--no-fix FILE]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

import image_scan

REPO_ROOT = Path(__file__).resolve().parent.parent
SEEDED = REPO_ROOT / "tests/fixtures/scan"
IMAGE = "seeded:selftest"


def _gate(report_file: Path, no_fix: Path) -> tuple[int, str]:
    report = json.loads(report_file.read_text(encoding="utf-8"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = image_scan.report_gate(IMAGE, report, [], expect_findings=False, no_fix=no_fix)
    return code, out.getvalue()


def selftest(fixable: Path, unfixed: Path) -> list[str]:
    """What is wrong with the gate; empty when it blocks and lists as it should."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="scan-gate-selftest-") as tmp:
        listed = Path(tmp, "no-fix.txt")
        listed.touch()
        code, out = _gate(fixable, listed)
        named = [f for f in image_scan.findings(json.loads(fixable.read_text(encoding="utf-8")))]
        if code != 1 or not named:
            problems.append(f"the seeded fixable findings gave exit {code}, not 1")
        for f in named:
            if f"FAIL {f.severity} {f.id} {f.package} " not in out:
                problems.append(f"the output does not name {f.id} {f.package} as failing")
        listed.write_text("", encoding="utf-8")
        code, out = _gate(unfixed, listed)
        lines = listed.read_text(encoding="utf-8").splitlines()
        expected = image_scan.findings(json.loads(unfixed.read_text(encoding="utf-8")))
        if code != 0:
            problems.append(f"the seeded findings without a fix gave exit {code}, not 0")
        if not expected or any(f.fixable for f in expected) or len(lines) != len(expected):
            problems.append("the findings without a fix are not one line each in no-fix.txt")
        for f in expected:
            if f"NO-FIX {f.severity} {f.id} {f.package} " not in out + " ":
                problems.append(f"the output does not list {f.id} {f.package}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fixable", type=Path, default=SEEDED / "fixable.json")
    parser.add_argument("--no-fix", type=Path, default=SEEDED / "no-fix.json")
    args = parser.parse_args(argv)
    try:
        problems = selftest(args.fixable, args.no_fix)
    except (OSError, json.JSONDecodeError, image_scan.ReportError) as exc:
        print(f"scan_gate_selftest: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"scan_gate_selftest: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("gate self test passed: fixable findings block, findings without a fix are listed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
