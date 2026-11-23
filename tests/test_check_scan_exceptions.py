"""scripts/check_scan_exceptions.py: every exception of the image scan is reviewed.

docker/me/scan-exceptions.yaml is the ignore file of the scanner. Each entry
names one advisory, the reason it does not apply or cannot be fixed yet, and a
date after which it no longer counts (at most a year ahead). Unknown fields,
duplicates, missing reasons and past dates fail `make lint`.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
from pathlib import Path
from typing import Any

import check_scan_exceptions as cse
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/check_scan_exceptions.py"
TODAY = dt.date(2026, 11, 23)
REASON = "the vulnerable function is not reachable from the services of the image"


def _entry(**changes: Any) -> dict[str, Any]:
    return {
        "id": "CVE-2025-12345",
        "statement": REASON,
        "expired_at": dt.date(2027, 2, 1),
    } | changes


def test_repository_file_is_valid() -> None:
    data = yaml.safe_load((ROOT / cse.EXCEPTIONS).read_text(encoding="utf-8"))
    assert cse.check(data, dt.datetime.now(dt.UTC).date()) == []


def test_valid_entries_pass() -> None:
    data = {
        "vulnerabilities": [
            _entry(),
            _entry(id="GHSA-2m57-hf25-phgg"),
            _entry(id="DSA-5500-1"),
        ]
    }
    assert cse.check(data, TODAY) == []
    assert cse.check({"vulnerabilities": []}, TODAY) == []


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (None, "a mapping with the key vulnerabilities"),
        ({"vulnerabilities": [], "misconfigurations": []}, "unknown key misconfigurations"),
        ({"vulnerabilities": {}}, "vulnerabilities must be a list"),
        ({"vulnerabilities": ["CVE-2025-12345"]}, "entry 1 must be a mapping"),
        ({"vulnerabilities": [_entry(paths=["usr/lib"])]}, "entry 1: unknown field paths"),
        ({"vulnerabilities": [_entry(id="cve-2025-1")]}, "entry 1: id"),
        ({"vulnerabilities": [_entry(statement="ok")]}, "entry 1: statement"),
        ({"vulnerabilities": [_entry(statement="x" * 501)]}, "entry 1: statement"),
        ({"vulnerabilities": [{"id": "CVE-2025-12345", "statement": REASON}]}, "expired_at"),
        ({"vulnerabilities": [_entry(expired_at="2027-02-01")]}, "expired_at must be a date"),
        ({"vulnerabilities": [_entry(expired_at=TODAY)]}, "expired on 2026-11-23"),
        (
            {"vulnerabilities": [_entry(expired_at=TODAY + dt.timedelta(days=367))]},
            "more than 366 days ahead",
        ),
        ({"vulnerabilities": [_entry(), _entry()]}, "entry 2: CVE-2025-12345 listed twice"),
    ],
)
def test_invalid_files_fail(data: Any, message: str) -> None:
    problems = cse.check(data, TODAY)
    assert any(message in p for p in problems), problems


def test_cli(tmp_path: Path) -> None:
    good = tmp_path / "good.yaml"
    good.write_text("vulnerabilities: []\n", encoding="utf-8")
    bad = tmp_path / "bad.yaml"
    bad.write_text("vulnerabilities:\n  - id: CVE-2025-12345\n", encoding="utf-8")
    run = [sys.executable, str(SCRIPT), "--file"]
    assert subprocess.run([*run, str(good)], check=False).returncode == 0
    done = subprocess.run([*run, str(bad)], capture_output=True, text=True, check=False)
    assert done.returncode == 1
    assert "statement" in done.stdout
