"""scripts/check_scan_exceptions.py: every exception of the image scan is narrow and short.

The image scan blocks every CRITICAL or HIGH finding with a fix and lists the
ones without a fix (scripts/image_scan.py). A finding with a fix in the
repository's own image is fixed, never excepted. The only entry
docker/me/scan-exceptions.yaml accepts is the time-boxed one for a third-party
image whose distribution already ships the fix while the upstream image is not
rebuilt yet: one advisory, one package, one image digest the repository pins,
at most 14 days, countersigned by the security officer (pending until signed).
Anything else fails `make lint` and stops the scan.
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
TODAY = dt.date(2026, 11, 25)
REASON = "Debian ships the fixed package; the upstream image is not rebuilt yet"
ALPINE = "adab3844f497ab9171f070d4cae4114b5aec565ac772e2f2579405b78be67c96"
POSTGRES = "7e32e9833a6fb1c92c32552794cb6ed569d51b445a54907d35fc112ef39684db"
PINS = {("alpine", "sha256:" + ALPINE), ("postgres", "sha256:" + POSTGRES)}


def _entry(**changes: Any) -> dict[str, Any]:
    return {
        "id": "CVE-2026-990001",
        "image": "docker.io/library/alpine:3.14.0@sha256:" + ALPINE,
        "package": "libseeded-critical1",
        "statement": REASON,
        "added": TODAY,
        "expires": TODAY + dt.timedelta(days=14),
        "countersignature": "pending",
    } | changes


def _check(*entries: dict[str, Any]) -> list[str]:
    return cse.check({"vulnerabilities": list(entries)}, TODAY, PINS)


def test_repository_file_is_valid() -> None:
    assert cse.check_file(ROOT / cse.EXCEPTIONS) == []


def test_repository_pins_are_read_from_the_makefile_and_compose_file() -> None:
    pins = cse.pinned_images(ROOT)
    assert ("alpine", "sha256:" + ALPINE) in pins
    assert ("postgres", "sha256:" + POSTGRES) in pins
    assert all(repo != cse.OWN_REPOSITORY for repo, _ in pins)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("docker.io/library/alpine", "alpine"),
        ("index.docker.io/library/alpine", "alpine"),
        ("library/alpine", "alpine"),
        ("alpine", "alpine"),
        ("docker.io/aquasec/trivy", "aquasec/trivy"),
        ("ghcr.io/fidonis/papaia-me", "ghcr.io/fidonis/papaia-me"),
    ],
)
def test_repository_names_are_normalised(raw: str, expected: str) -> None:
    assert cse.normalize_repository(raw) == expected


def test_valid_entries_pass_and_load() -> None:
    signed = _entry(
        id="GHSA-2m57-hf25-phgg",
        image="postgres@sha256:" + POSTGRES,
        package="stdlib",
        countersignature="signed 2026-11-25",
    )
    assert _check(_entry(), signed, _entry(id="DSA-5500-1")) == []
    assert cse.check({"vulnerabilities": []}, TODAY, PINS) == []
    loaded = cse.entries({"vulnerabilities": [_entry()]})
    assert loaded == [
        cse.Entry(
            id="CVE-2026-990001",
            repository="alpine",
            digest="sha256:" + ALPINE,
            package="libseeded-critical1",
            expires=TODAY + dt.timedelta(days=14),
        )
    ]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (None, "a mapping with the key vulnerabilities"),
        ({"vulnerabilities": [], "misconfigurations": []}, "unknown key misconfigurations"),
        ({"vulnerabilities": {}}, "vulnerabilities must be a list"),
        ({"vulnerabilities": ["CVE-2025-12345"]}, "entry 1 must be a mapping"),
    ],
)
def test_invalid_files_fail(data: Any, message: str) -> None:
    problems = cse.check(data, TODAY, PINS)
    assert any(message in p for p in problems), problems


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (_entry(paths=["usr/lib"]), "entry 1: unknown field paths"),
        (_entry(id="cve-2025-1"), "entry 1: id"),
        (_entry(statement="ok"), "entry 1: statement"),
        (_entry(statement="x" * 501), "entry 1: statement"),
        (_entry(package=""), "entry 1: package"),
        (_entry(package="a b"), "entry 1: package"),
        # The digest scopes the entry to one image.
        ({k: v for k, v in _entry().items() if k != "image"}, "entry 1: image"),
        (_entry(image="docker.io/library/alpine:3.14.0"), "entry 1: image"),
        (_entry(image="alpine@sha256:" + "A" * 64), "entry 1: image"),
        (_entry(image="docker.io/library/alpine@sha256:" + "0" * 64), "is not pinned"),
        (_entry(image="docker.io/library/postgres@sha256:" + ALPINE), "is not pinned"),
        # The own image is fixed, never excepted.
        (_entry(image="ghcr.io/fidonis/papaia-me@sha256:" + ALPINE), "own image"),
        # At most 14 days.
        (_entry(expires=TODAY + dt.timedelta(days=15)), "at most 14 days"),
        (_entry(expires=TODAY), "expired on 2026-11-25"),
        (
            _entry(added=TODAY - dt.timedelta(days=14), expires=TODAY - dt.timedelta(days=1)),
            "expired on 2026-11-24",
        ),
        (_entry(added=TODAY + dt.timedelta(days=1)), "added lies in the future"),
        (_entry(added="2026-11-25"), "added must be a date"),
        (_entry(expires="2026-12-09"), "expires must be a date"),
        ({k: v for k, v in _entry().items() if k != "expires"}, "expires is missing"),
        # The form of the 366-day exceptions is gone.
        (
            {"id": "CVE-2025-12345", "statement": REASON, "expired_at": TODAY},
            "entry 1: unknown field expired_at",
        ),
        # Countersignature of the security officer.
        ({k: v for k, v in _entry().items() if k != "countersignature"}, "countersignature"),
        (_entry(countersignature="ok"), "countersignature"),
        (_entry(countersignature="signed 2026-11-24"), "signed before it was added"),
        (_entry(countersignature="signed 2026-11-26"), "signed in the future"),
    ],
)
def test_invalid_entries_fail(entry: dict[str, Any], message: str) -> None:
    problems = _check(entry)
    assert any(message in p for p in problems), problems


def test_duplicate_entries_fail_but_other_packages_do_not() -> None:
    assert any("listed twice" in p for p in _check(_entry(), _entry()))
    assert _check(_entry(), _entry(package="libseeded-high1")) == []


def test_cli(tmp_path: Path) -> None:
    good = tmp_path / "good.yaml"
    good.write_text("vulnerabilities: []\n", encoding="utf-8")
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        yaml.safe_dump({"vulnerabilities": [{"id": "CVE-2025-12345", "statement": REASON}]}),
        encoding="utf-8",
    )
    run = [sys.executable, str(SCRIPT), "--file"]
    assert subprocess.run([*run, str(good)], check=False).returncode == 0
    done = subprocess.run([*run, str(bad)], capture_output=True, text=True, check=False)
    assert done.returncode == 1
    assert "image" in done.stdout


def test_header_states_the_rule_and_points_to_the_review() -> None:
    header = (ROOT / cse.EXCEPTIONS).read_text(encoding="utf-8")
    assert "docs/release.md" in header
    assert "Monthly review" in header
    assert "14 days" in header
    assert "countersignature" in header
