"""License notice in the image and the nightly dependency scan (PLT-40-A3, PLT-36-A9)."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_the_image_ships_the_license_and_the_third_party_list() -> None:
    dockerfile = (ROOT / "docker" / "me" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY LICENSE THIRD_PARTY_LICENSES.md /usr/share/licenses/papaia-me/" in dockerfile
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "!THIRD_PARTY_LICENSES.md" in ignored
    assert ignored.index("!THIRD_PARTY_LICENSES.md") > ignored.index("*.md")
    listing = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    assert "OFL-1.1" in listing and "| papaia-kit |" in listing


def test_the_dependency_scan_runs_every_night_with_the_ci_pin() -> None:
    nightly = yaml.safe_load((ROOT / ".github/workflows/dependency-scan.yml").read_text("utf-8"))
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text("utf-8"))
    triggers = nightly[True]
    assert triggers["schedule"] and "workflow_dispatch" in triggers
    for key in ("OSV_SCANNER_VERSION", "OSV_SCANNER_SHA256"):
        assert nightly["env"][key] == ci["env"][key], key
    runs = [s["run"].strip() for s in nightly["jobs"]["vulns"]["steps"] if "run" in s]
    assert runs[-1] == "make vulns"
