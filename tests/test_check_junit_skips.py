"""scripts/check_junit_skips.py: a JUnit report with a skipped or no test fails.

`make test-postgres` runs the PostgreSQL variants of the prefs store tests;
each of them skips silently without a database, so the CI job reads the report
and fails on the first skip (PLT-38-A3).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import check_junit_skips as cjs

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check_junit_skips.py"

PASSED = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="2" skipped="0" failures="0" errors="0">
<testcase classname="tests.test_prefs" name="test_read[postgres]" time="0.1"/>
<testcase classname="tests.test_prefs" name="test_read[sqlite]" time="0.1"/>
</testsuite></testsuites>
"""

SKIPPED = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="2" skipped="1" failures="0" errors="0">
<testcase classname="tests.test_prefs" name="test_read[postgres]" time="0.0">
<skipped type="pytest.skip" message="PREFS_TEST_POSTGRES not set">tests/test_prefs.py:104</skipped>
</testcase>
<testcase classname="tests.test_prefs" name="test_read[sqlite]" time="0.1"/>
</testsuite></testsuites>
"""

EMPTY = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="0" skipped="0" failures="0" errors="0"/></testsuites>
"""


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "report.xml"
    path.write_text(text, encoding="utf-8")
    return path


def test_report_without_skips_passes(tmp_path: Path) -> None:
    assert cjs.check(_write(tmp_path, PASSED)) == []


def test_skipped_test_is_named(tmp_path: Path) -> None:
    problems = cjs.check(_write(tmp_path, SKIPPED))
    assert problems == [
        "skipped: tests.test_prefs::test_read[postgres] (PREFS_TEST_POSTGRES not set)"
    ]


def test_report_without_tests_fails(tmp_path: Path) -> None:
    assert cjs.check(_write(tmp_path, EMPTY)) == ["the report holds no test"]


def test_cli_exit_codes(tmp_path: Path) -> None:
    def run(path: Path) -> int:
        done = subprocess.run(
            [sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True, check=False
        )
        return done.returncode

    assert run(_write(tmp_path, PASSED)) == 0
    assert run(_write(tmp_path, SKIPPED)) == 1
    bad = tmp_path / "bad.xml"
    bad.write_text("<testsuites>", encoding="utf-8")
    assert run(bad) == 2
    assert run(tmp_path / "missing.xml") == 2


def test_entities_are_not_expanded(tmp_path: Path) -> None:
    """The report is parsed without DTD and entity expansion."""
    text = (
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY x "y">]>'
        '<testsuites><testsuite><testcase classname="a" name="&x;"/></testsuite></testsuites>'
    )
    path = _write(tmp_path, text)
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 2
