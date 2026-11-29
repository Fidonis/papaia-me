"""Fail when a JUnit report of pytest holds a skipped test or no test at all.

The PostgreSQL variants of the prefs store tests skip without a database
(PREFS_TEST_POSTGRES). `make test-postgres` gives them one and reads the
report with this script, so a run that silently fell back to skipping fails.

Usage: uv run python scripts/check_junit_skips.py REPORT.xml
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - DTDs are refused before parsing
from pathlib import Path

MAX_BYTES = 16 * 1024 * 1024


def _load(path: Path) -> ET.Element:
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise ValueError(f"{path} is larger than {MAX_BYTES} bytes")
    # pytest writes no document type; a report with one is not ours.
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError(f"{path} declares a document type")
    return ET.fromstring(raw)  # noqa: S314 - no DTD, size checked


def check(path: Path) -> list[str]:
    """Problems of the report at `path`; empty when every test ran."""
    root = _load(path)
    cases = list(root.iter("testcase"))
    if not cases:
        return ["the report holds no test"]
    problems = []
    for case in cases:
        skipped = case.find("skipped")
        if skipped is not None:
            name = f"{case.get('classname', '?')}::{case.get('name', '?')}"
            problems.append(f"skipped: {name} ({skipped.get('message', '')})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path, help="JUnit XML report of pytest")
    args = parser.parse_args(argv)
    try:
        problems = check(args.report)
    except (OSError, ValueError, ET.ParseError) as exc:
        print(f"check_junit_skips: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} problem(s) in {args.report}", file=sys.stderr)
        return 1
    print(f"{args.report}: every test ran")
    return 0


if __name__ == "__main__":
    sys.exit(main())
