"""Container image scan after `make image` in CI and before the release push
(PLT-38-A1 "Schwachstellenprüfung", security conditions of the image).

scripts/image_scan.py saves the image with `docker save`, runs the scanner
image (pinned by digest) on the archive without the Docker socket and fails on
fixable HIGH and CRITICAL findings. Exceptions live in
docker/me/scan-exceptions.yaml with a reason and an expiry. On the fixture
image with known fixable findings (`make image-scan-fixture`) the scan must
fail, which proves that the gate is not a silent pass. The tests here drive
the script with a stand-in `docker` program; the live run is the CI job.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import image_scan as scan
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/image_scan.py"
DIGEST = r"@sha256:[0-9a-f]{64}"


def _makefile_value(name: str) -> str:
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    match = re.search(rf"^{name} \?= (\S+)$", text, re.MULTILINE)
    assert match, f"{name} missing in the Makefile"
    return match.group(1)


def _steps(path: str, job: str) -> list[dict[str, Any]]:
    workflow = yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = workflow["jobs"][job]["steps"]
    return steps


def _index(steps: list[dict[str, Any]], pattern: str) -> int:
    for i, step in enumerate(steps):
        if re.search(pattern, str(step.get("run", ""))) or re.search(
            pattern, str(step.get("uses", ""))
        ):
            return i
    raise AssertionError(f"no step matching {pattern!r}")


# --- Pins and wiring --------------------------------------------------------


def test_scanner_and_fixture_are_pinned_by_digest() -> None:
    assert re.fullmatch(
        r"docker\.io/aquasec/trivy:\d+\.\d+\.\d+" + DIGEST, _makefile_value("SCAN_IMAGE")
    )
    assert re.fullmatch(
        r"docker\.io/library/alpine:3\.14\.0" + DIGEST, _makefile_value("SCAN_FIXTURE_IMAGE")
    )


def test_ci_scans_after_make_image_and_proves_the_gate_first() -> None:
    steps = _steps(".github/workflows/ci.yml", "image")
    build = _index(steps, r"make image(\s|$)")
    fixture = _index(steps, r"make image-scan-fixture\b")
    real = _index(steps, r"make image-scan(\s|$)")
    assert build < fixture < real


def test_release_scans_before_anything_is_pushed() -> None:
    steps = _steps(".github/workflows/release.yml", "image")
    scan_step = _index(steps, r"make image-scan(\s|$)")
    assert _index(steps, r"make image(\s|$)") <= scan_step
    # After setup-buildx `docker build` goes to the builder container and the
    # image is not in the local store, so the scan runs before it.
    assert scan_step < _index(steps, r"docker/setup-buildx-action@")
    assert scan_step < _index(steps, r"docker/build-push-action@")
    assert scan_step < _index(steps, r"docker/login-action@")
    assert "secrets." not in json.dumps(steps[scan_step])


def test_scan_exceptions_file_is_checked_in_lint() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    lint = next(line for line in makefile.splitlines() if line.startswith("lint:"))
    assert "check-scan-exceptions" in lint


# --- Command and decision -----------------------------------------------------


def test_scanner_command_gates_fixable_high_and_critical(tmp_path: Path) -> None:
    command = scan.scanner_command(
        scanner="docker.io/aquasec/trivy:0.76.2@sha256:" + "a" * 64,
        inputs=tmp_path / "in",
        outputs=tmp_path / "out",
        cache=tmp_path / "cache",
        name="itk-scan",
        user="1000:1000",
    )
    text = " ".join(command)
    assert command[:3] == ["docker", "run", "--rm"]
    assert "--severity HIGH,CRITICAL" in text
    assert "--ignore-unfixed" in text
    assert f"--exit-code {scan.FINDINGS_EXIT}" in text
    assert "--ignorefile /scan/in/exceptions.yaml" in text
    assert f"{tmp_path / 'in'}:/scan/in:ro" in text
    assert "--cap-drop ALL" in text
    assert "--user 1000:1000" in text
    assert "docker.sock" not in text, "the scanner never gets the Docker socket"


@pytest.mark.parametrize(
    "scanner",
    [
        "docker.io/aquasec/trivy:latest",
        "docker.io/aquasec/trivy:0.76.2",
        "docker.io/aquasec/trivy@sha256:" + "a" * 64,
        "docker.io/aquasec/trivy:0.76.2@sha256:" + "A" * 64,
        "--privileged",
    ],
)
def test_unpinned_scanner_is_refused(scanner: str) -> None:
    with pytest.raises(ValueError, match="pinned"):
        scan.require_pinned(scanner)


def _report(*vulns: dict[str, str]) -> dict[str, Any]:
    return {"Results": [{"Target": "image.tar (debian 12)", "Vulnerabilities": list(vulns)}]}


FIXABLE = {
    "VulnerabilityID": "CVE-2021-36159",
    "PkgName": "apk-tools",
    "InstalledVersion": "2.12.5-r1",
    "FixedVersion": "2.12.6-r0",
    "Severity": "CRITICAL",
}


def test_findings_are_fixable_high_and_critical_only() -> None:
    unfixed = {**FIXABLE, "VulnerabilityID": "CVE-2000-0001", "FixedVersion": ""}
    medium = {**FIXABLE, "VulnerabilityID": "CVE-2000-0002", "Severity": "MEDIUM"}
    found = scan.findings(_report(FIXABLE, unfixed, medium))
    assert [f.id for f in found] == ["CVE-2021-36159"]
    assert scan.findings({"Results": None}) == []


@pytest.mark.parametrize(
    ("exit_code", "report", "expect", "result"),
    [
        (0, _report(), False, 0),
        (scan.FINDINGS_EXIT, _report(FIXABLE), False, 1),
        (0, _report(FIXABLE), False, 1),  # the report wins over the exit code
        (1, None, False, 2),  # scanner error, no report
        (scan.FINDINGS_EXIT, _report(FIXABLE), True, 0),
        (0, _report(), True, 1),  # the fixture must not pass
        (1, None, True, 2),
    ],
)
def test_decision(exit_code: int, report: dict[str, Any] | None, expect: bool, result: int) -> None:
    assert scan.decide(exit_code, report, expect_findings=expect) == result


# --- The script with a stand-in docker ----------------------------------------

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
log = Path(os.environ["FAKE_DOCKER_LOG"])
with log.open("a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\n")
args = sys.argv[1:]
if args[0] == "save":
    Path(args[args.index("-o") + 1]).write_bytes(b"tar")
elif args[0] == "run":
    out = next(a.split(":")[0] for a in args if a.endswith(":/scan/out"))
    report = json.loads(os.environ["FAKE_REPORT"])
    Path(out, "report.json").write_text(json.dumps(report))
    sys.exit(int(os.environ["FAKE_EXIT"]))
"""


def _run(
    tmp_path: Path, report: dict[str, Any], exit_code: int, *extra: str
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_DOCKER_LOG": str(log),
        "FAKE_REPORT": json.dumps(report),
        "FAKE_EXIT": str(exit_code),
    }
    done = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--scanner",
            "docker.io/aquasec/trivy:0.76.2@sha256:" + "b" * 64,
            "--cache",
            str(tmp_path / "cache"),
            "--name",
            "itk-test-scan",
            *extra,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    return done, calls


def test_fixture_with_known_fixable_finding_fails_the_scan(tmp_path: Path) -> None:
    fixture = "docker.io/library/alpine:3.14.0@sha256:" + "c" * 64
    done, calls = _run(tmp_path, _report(FIXABLE), scan.FINDINGS_EXIT, "--image", fixture, "--pull")
    assert done.returncode == 1, done.stderr
    assert "CVE-2021-36159" in done.stdout
    assert [c[0] for c in calls] == ["pull", "save", "run"]
    # Expecting findings turns the same run into a pass.
    done, _ = _run(
        tmp_path, _report(FIXABLE), scan.FINDINGS_EXIT, "--image", fixture, "--pull",
        "--expect-findings",
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr


def test_clean_image_passes_and_report_is_kept(tmp_path: Path) -> None:
    report = tmp_path / "scan.json"
    done, calls = _run(
        tmp_path, _report(), 0, "--image", "ghcr.io/fidonis/papaia-me:0.1.0", "--report",
        str(report),
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    assert [c[0] for c in calls] == ["save", "run"]
    assert json.loads(report.read_text(encoding="utf-8")) == _report()


def test_invalid_exceptions_stop_before_docker(tmp_path: Path) -> None:
    bad = tmp_path / "exceptions.yaml"
    bad.write_text("vulnerabilities:\n  - id: CVE-2024-0001\n", encoding="utf-8")
    done, calls = _run(
        tmp_path, _report(), 0, "--image", "papaia-me:scan", "--exceptions", str(bad)
    )
    assert done.returncode == 2
    assert "statement" in done.stderr
    assert calls == []


@pytest.mark.parametrize(
    "args",
    [
        ["--image", "-v/:/host"],
        ["--image", "papaia-me:scan", "--name", "Bad Name"],
        ["--image", "papaia-me:scan", "--scanner", "docker.io/aquasec/trivy:latest"],
    ],
)
def test_arguments_are_validated(tmp_path: Path, args: list[str]) -> None:
    done, calls = _run(tmp_path, _report(), 0, *args)
    assert done.returncode == 2
    assert calls == []
