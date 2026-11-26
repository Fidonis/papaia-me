"""Container image scan after `make image` in CI and before the release push
(PLT-36-A4, PLT-38-A1 "Schwachstellenprüfung", security conditions of the image).

scripts/image_scan.py saves the image with `docker save` and runs the scanner
image (pinned by digest) on the archive without the Docker socket. The scanner
writes the complete JSON report; the gate decides from it: a CRITICAL or HIGH
finding with a fix fails unless a time-boxed third-party entry of
docker/me/scan-exceptions.yaml covers it, one without a fix passes and is
listed in `no-fix.txt` and the step summary. On the fixture image with known
fixable findings (`make image-scan-fixture`) and on the seeded reports
(`make scan-gate-selftest`) the gate must fail, which proves that it is not a
silent pass. The tests here drive the script with a stand-in `docker`
program; the live run is the CI job.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import check_scan_exceptions as cse
import image_scan as scan
import pytest
import scan_gate_selftest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/image_scan.py"
DIGEST = r"@sha256:[0-9a-f]{64}"
SEEDED = ROOT / "tests/fixtures/scan"
ALPINE = "adab3844f497ab9171f070d4cae4114b5aec565ac772e2f2579405b78be67c96"
FIXTURE_IMAGE = "docker.io/library/alpine:3.14.0@sha256:" + ALPINE
POSTGRES = "7e32e9833a6fb1c92c32552794cb6ed569d51b445a54907d35fc112ef39684db"
UPLOAD = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9"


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
    selftest = _index(steps, r"make scan-gate-selftest\b")
    build = _index(steps, r"make image(\s|$)")
    fixture = _index(steps, r"make image-scan-fixture\b")
    real = _index(steps, r"make image-scan(\s|$)")
    assert selftest < build < fixture < real


def test_ci_runs_the_gate_self_test_on_every_pull_request() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))
    assert "pull_request" in triggers
    assert "if" not in workflow["jobs"]["image"]
    steps = _steps(".github/workflows/ci.yml", "image")
    step = steps[_index(steps, r"make scan-gate-selftest\b")]
    assert "if" not in step and "continue-on-error" not in step


@pytest.mark.parametrize(
    ("path", "job", "scan_pattern"),
    [
        (".github/workflows/ci.yml", "image", r"make image-scan(\s|$)"),
        (".github/workflows/release.yml", "image", r"make image-scan(\s|$)"),
    ],
)
def test_report_and_no_fix_list_are_kept_as_artifact(
    path: str, job: str, scan_pattern: str
) -> None:
    steps = _steps(path, job)
    scan_index = _index(steps, scan_pattern)
    scan_run = str(steps[scan_index]["run"])
    assert re.search(r'REPORT="\$\{RUNNER_TEMP\}/image-scan/[a-z0-9.-]+\.json"', scan_run)
    assert 'NO_FIX="${RUNNER_TEMP}/image-scan/no-fix.txt"' in scan_run
    upload_index = _index(steps, re.escape(UPLOAD))
    assert upload_index == scan_index + 1
    upload = steps[upload_index]
    assert upload["if"] == "${{ !cancelled() }}"
    assert upload["with"]["name"] == "image-scan-report"
    assert upload["with"]["path"] == "${{ runner.temp }}/image-scan/"
    assert upload["with"]["retention-days"] == 90
    assert upload["with"]["if-no-files-found"] == "error"
    assert "secrets." not in json.dumps(upload)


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


def test_makefile_keeps_report_and_no_fix_list_and_has_the_self_test() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert re.search(r"^scan-gate-selftest:", makefile, re.MULTILINE)
    recipe = makefile.split("\nimage-scan:", 1)[1].split("\n\n", 1)[0]
    assert "$(SCAN_OUT_ARGS)" in recipe
    assert '$(if $(NO_FIX),--no-fix "$(NO_FIX)")' in makefile
    assert "scripts/scan_gate_selftest.py" in makefile


# --- Command ------------------------------------------------------------------


def test_scanner_writes_the_complete_report(tmp_path: Path) -> None:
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
    # Every severity, fixed and unfixed: the gate decides, not the scanner.
    for flag in (
        "--ignore-unfixed",
        "--severity",
        "--ignorefile",
        "--exit-code",
        "--ignore-status",
    ):
        assert flag not in command, flag
    assert "--format json" in text
    assert "--scanners vuln" in text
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


# --- Findings and decision ----------------------------------------------------


def _seeded(name: str) -> dict[str, Any]:
    report: dict[str, Any] = json.loads((SEEDED / name).read_text(encoding="utf-8"))
    return report


def _report(*vulns: dict[str, str]) -> dict[str, Any]:
    report = _seeded("fixable.json")
    report["Results"][0]["Vulnerabilities"] = list(vulns)
    return report


FIXABLE = {
    "VulnerabilityID": "CVE-2021-36159",
    "PkgName": "apk-tools",
    "InstalledVersion": "2.12.5-r1",
    "FixedVersion": "2.12.6-r0",
    "Severity": "CRITICAL",
}


def _entry(ident: str, package: str, digest: str = ALPINE) -> cse.Entry:
    return cse.Entry(
        id=ident,
        repository="alpine",
        digest="sha256:" + digest,
        package=package,
        expires=dt.date(2099, 1, 1),
    )


def test_findings_of_the_seeded_reports() -> None:
    fixable = scan.findings(_seeded("fixable.json"))
    assert [(f.id, f.package, f.severity, f.fixable) for f in fixable] == [
        ("CVE-2026-990001", "libseeded-critical1", "CRITICAL", True),
        ("CVE-2026-990002", "libseeded-high1", "HIGH", True),
    ]
    unfixed = scan.findings(_seeded("no-fix.json"))
    assert [(f.id, f.package, f.severity, f.fixable) for f in unfixed] == [
        ("CVE-2026-990003", "libseeded-critical2", "CRITICAL", False),
        ("CVE-2026-990004", "libseeded-high2", "HIGH", False),
    ]
    assert scan.findings(_report()) == []


def test_gate_of_the_seeded_reports() -> None:
    blocked = scan.gate(_seeded("fixable.json"), [])
    assert [f.id for f in blocked.failing] == ["CVE-2026-990001", "CVE-2026-990002"]
    assert blocked.no_fix == [] and blocked.excepted == []
    assert blocked.counts == {"CRITICAL": 1, "HIGH": 1, "MEDIUM": 1, "LOW": 0, "UNKNOWN": 0}
    listed = scan.gate(_seeded("no-fix.json"), [])
    assert listed.failing == []
    assert [f.id for f in listed.no_fix] == ["CVE-2026-990003", "CVE-2026-990004"]
    assert listed.counts["LOW"] == 1


@pytest.mark.parametrize(
    ("exit_code", "report", "expect", "result"),
    [
        (0, "fixable.json", False, 1),
        (0, "no-fix.json", False, 0),
        (1, "fixable.json", False, 2),  # the scanner failed, the report is not trusted
        (1, None, False, 2),
        (0, None, False, 2),
        (0, "fixable.json", True, 0),
        (0, "no-fix.json", True, 1),  # the fixture must not pass on unfixed findings
        (1, None, True, 2),
    ],
)
def test_decision(exit_code: int, report: str | None, expect: bool, result: int) -> None:
    data = _seeded(report) if report else None
    assert scan.decide(exit_code, data, expect_findings=expect) == result


def test_a_list_of_fixed_versions_is_a_fix(capsys: pytest.CaptureFixture[str]) -> None:
    """Language packages often name several fixed versions: "1.26.19, 2.2.2"."""
    medium = {
        "VulnerabilityID": "CVE-2026-990010",
        "PkgName": "urllib3",
        "InstalledVersion": "1.26.5",
        "FixedVersion": "1.26.19, 2.2.2",
        "Severity": "MEDIUM",
    }
    only_medium = _report(medium)
    result = scan.gate(only_medium, [])
    assert result.failing == [] and result.no_fix == []
    assert result.counts["MEDIUM"] == 1
    assert scan.decide(0, only_medium, expect_findings=False) == 0
    # Next to the seeded findings without a fix: still a usable report.
    listed = _seeded("no-fix.json")
    listed["Results"][0]["Vulnerabilities"].append(medium)
    assert scan.decide(0, listed, expect_findings=False) == 0
    assert scan.gate(listed, []).counts["MEDIUM"] == 1

    high = {**medium, "VulnerabilityID": "CVE-2026-990011", "Severity": "HIGH"}
    blocked = _report(high, medium)
    result = scan.gate(blocked, [])
    assert [(f.id, f.fixed, f.fixable) for f in result.failing] == [
        ("CVE-2026-990011", "1.26.19, 2.2.2", True)
    ]
    assert result.counts == {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 1, "LOW": 0, "UNKNOWN": 0}
    assert scan.decide(0, blocked, expect_findings=False) == 1
    assert scan.report_gate("papaia-me:scan", blocked, [], expect_findings=False) == 1
    out = capsys.readouterr().out
    assert "FAIL HIGH CVE-2026-990011 urllib3 1.26.5 -> 1.26.19, 2.2.2" in out


@pytest.mark.parametrize(
    "fixed",
    [
        "1.0,2.0",  # no space after the comma
        "1.0,  2.0",
        "1.0, ",
        ", 1.0",
        "1.0 2.0",
        "1.0\t2.0",
        "1.0, 2.0\n",
        "x" * 101,
        ", ".join(["1.0"] * 11),
    ],
)
def test_malformed_fixed_versions_are_refused(fixed: str) -> None:
    report = _report({**FIXABLE, "FixedVersion": fixed})
    with pytest.raises(scan.ReportError):
        scan.gate(report, [])
    assert scan.decide(0, report, expect_findings=False) == 2


def test_an_entry_waives_exactly_its_finding() -> None:
    report = _seeded("fixable.json")
    one = scan.gate(report, [_entry("CVE-2026-990001", "libseeded-critical1")])
    assert [f.id for f in one.excepted] == ["CVE-2026-990001"]
    assert [f.id for f in one.failing] == ["CVE-2026-990002"]
    # Same id, other package: nothing waived.
    other = scan.gate(report, [_entry("CVE-2026-990001", "libseeded-high1")])
    assert len(other.failing) == 2  # noqa: PLR2004
    both = [
        _entry("CVE-2026-990001", "libseeded-critical1"),
        _entry("CVE-2026-990002", "libseeded-high1"),
    ]
    assert scan.decide(0, report, expect_findings=False, waivers=both) == 0


def test_an_entry_that_covers_only_findings_without_a_fix_fails() -> None:
    report = _seeded("no-fix.json")
    stale = [_entry("CVE-2026-990003", "libseeded-critical2")]
    result = scan.gate(report, stale)
    assert result.stale == stale
    assert scan.decide(0, report, expect_findings=False, waivers=stale) == 1


def test_waivers_apply_only_to_the_scanned_digest() -> None:
    entries = [_entry("CVE-2026-990001", "libseeded-critical1"), _entry("CVE-1", "x", POSTGRES)]
    scanned = scan.scanned_images(FIXTURE_IMAGE, _seeded("fixable.json"))
    assert scanned == {("alpine", "sha256:" + ALPINE)}
    assert scan.waivers_for(entries, scanned) == entries[:1]
    # A local build has no registry digest: no entry ever applies to it.
    assert scan.scanned_images("ghcr.io/fidonis/papaia-me:0.1.0", _seeded("fixable.json")) == set()
    with_repo_digest = _seeded("fixable.json")
    with_repo_digest["Metadata"]["RepoDigests"] = ["alpine@sha256:" + ALPINE]
    assert scan.scanned_images("alpine:3.14.0", with_repo_digest) == {
        ("alpine", "sha256:" + ALPINE)
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(SchemaVersion=1),
        lambda r: r.update(Results={}),
        lambda r: r["Results"][0].update(Vulnerabilities={}),
        lambda r: r["Results"][0]["Vulnerabilities"][0].update(Severity="SEVERE"),
        lambda r: r["Results"][0]["Vulnerabilities"][0].update(VulnerabilityID="CVE 1"),
        lambda r: r["Results"][0]["Vulnerabilities"][0].update(PkgName="x" * 300),
        lambda r: r["Results"][0]["Vulnerabilities"][0].update(FixedVersion=7),
        lambda r: r["Metadata"]["ImageConfig"].update(architecture="amd 64"),
    ],
)
def test_unusable_reports_are_refused(change: Any) -> None:
    report = _seeded("fixable.json")
    change(report)
    with pytest.raises(scan.ReportError):
        scan.gate(report, [])
    assert scan.decide(0, report, expect_findings=False) == 2


def test_no_fix_lines_and_summary() -> None:
    report = _seeded("no-fix.json")
    result = scan.gate(report, [])
    lines = scan.no_fix_lines(FIXTURE_IMAGE, report, result)
    assert lines == [
        f"{FIXTURE_IMAGE} linux/amd64 CVE-2026-990003 libseeded-critical2 1.0-r0 CRITICAL",
        f"{FIXTURE_IMAGE} linux/amd64 CVE-2026-990004 libseeded-high2 2.0-r0 HIGH",
    ]
    summary = scan.summary(FIXTURE_IMAGE, report, result)
    assert "| failing | excepted | without fix |" in summary
    assert "| 0 | 0 | 2 |" in summary
    # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
    assert "SEEDED" not in summary


# --- The gate self test -----------------------------------------------------


def test_self_test_passes_on_the_seeded_reports(capsys: pytest.CaptureFixture[str]) -> None:
    assert scan_gate_selftest.main([]) == 0
    assert "gate self test passed" in capsys.readouterr().out


def test_self_test_fails_when_the_gate_passes_a_fixable_finding(tmp_path: Path) -> None:
    swapped = ["--fixable", str(SEEDED / "no-fix.json"), "--no-fix", str(SEEDED / "no-fix.json")]
    assert scan_gate_selftest.main(swapped) == 1
    swapped = ["--fixable", str(SEEDED / "fixable.json"), "--no-fix", str(SEEDED / "fixable.json")]
    assert scan_gate_selftest.main(swapped) == 1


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
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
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


def test_seeded_fixable_findings_fail_and_are_named(tmp_path: Path) -> None:
    done, calls = _run(tmp_path, _seeded("fixable.json"), 0, "--image", "papaia-me:scan")
    assert done.returncode == 1, done.stdout + done.stderr
    for ident, package in (
        ("CVE-2026-990001", "libseeded-critical1"),
        ("CVE-2026-990002", "libseeded-high1"),
    ):
        assert re.search(rf"^FAIL \w+ {ident} {package} ", done.stdout, re.MULTILINE), done.stdout
    # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
    assert "SEEDED" not in done.stdout + done.stderr
    assert [c[0] for c in calls] == ["save", "run"]


def test_seeded_findings_without_a_fix_pass_and_are_listed(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    no_fix = out / "no-fix.txt"
    report = out / "papaia-me.json"
    done, _ = _run(
        tmp_path, _seeded("no-fix.json"), 0, "--image", "papaia-me:scan", "--report", str(report),
        "--no-fix", str(no_fix),
    )  # fmt: skip
    assert done.returncode == 0, done.stdout + done.stderr
    lines = no_fix.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "papaia-me:scan linux/amd64 CVE-2026-990003 libseeded-critical2 1.0-r0 CRITICAL",
        "papaia-me:scan linux/amd64 CVE-2026-990004 libseeded-high2 2.0-r0 HIGH",
    ]
    assert re.search(
        r"^NO-FIX CRITICAL CVE-2026-990003 libseeded-critical2 1\.0-r0$", done.stdout, re.M
    )
    assert re.search(r"^NO-FIX HIGH CVE-2026-990004 libseeded-high2 2\.0-r0$", done.stdout, re.M)
    # The complete report is kept, including LOW.
    assert json.loads(report.read_text(encoding="utf-8")) == _seeded("no-fix.json")
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "papaia-me:scan" in summary and "| 0 | 0 | 2 |" in summary
    # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
    assert "SEEDED" not in summary + done.stdout + done.stderr


def test_no_fix_list_accumulates_over_several_scans(tmp_path: Path) -> None:
    no_fix = tmp_path / "no-fix.txt"
    for image in ("papaia-me:scan", "papaia-me:other"):
        done, _ = _run(
            tmp_path, _seeded("no-fix.json"), 0, "--image", image, "--no-fix", str(no_fix)
        )
        assert done.returncode == 0
    assert len(no_fix.read_text(encoding="utf-8").splitlines()) == 4  # noqa: PLR2004


def test_an_empty_no_fix_list_is_still_written(tmp_path: Path) -> None:
    no_fix = tmp_path / "no-fix.txt"
    done, _ = _run(tmp_path, _report(), 0, "--image", "papaia-me:scan", "--no-fix", str(no_fix))
    assert done.returncode == 0, done.stdout + done.stderr
    assert no_fix.read_text(encoding="utf-8") == ""


def test_fixture_with_known_fixable_finding_fails_the_scan(tmp_path: Path) -> None:
    done, calls = _run(tmp_path, _report(FIXABLE), 0, "--image", FIXTURE_IMAGE, "--pull")
    assert done.returncode == 1, done.stderr
    assert "CVE-2021-36159" in done.stdout
    assert [c[0] for c in calls] == ["pull", "save", "run"]
    # Expecting findings turns the same run into a pass.
    done, _ = _run(
        tmp_path, _report(FIXABLE), 0, "--image", FIXTURE_IMAGE, "--pull", "--expect-findings",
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


def test_scanner_error_is_not_a_pass(tmp_path: Path) -> None:
    done, _ = _run(tmp_path, _seeded("no-fix.json"), 1, "--image", "papaia-me:scan")
    assert done.returncode == 2  # noqa: PLR2004


def _exceptions(tmp_path: Path, **changes: Any) -> Path:
    today = dt.datetime.now(dt.UTC).date()
    entry = {
        "id": "CVE-2026-990001",
        "image": "docker.io/library/alpine@sha256:" + ALPINE,
        "package": "libseeded-critical1",
        "statement": "Alpine ships the fixed package; the upstream image is not rebuilt yet",
        "added": today,
        "expires": today + dt.timedelta(days=14),
        "countersignature": "pending",
    } | changes
    entry = {k: v for k, v in entry.items() if v is not None}
    path = tmp_path / "exceptions.yaml"
    path.write_text(yaml.safe_dump({"vulnerabilities": [entry]}), encoding="utf-8")
    return path


def test_third_party_entry_of_14_days_waives_exactly_that_finding(tmp_path: Path) -> None:
    exceptions = _exceptions(tmp_path)
    done, _ = _run(
        tmp_path, _seeded("fixable.json"), 0, "--image", FIXTURE_IMAGE, "--pull",
        "--exceptions", str(exceptions),
    )  # fmt: skip
    assert done.returncode == 1, done.stdout + done.stderr
    assert re.search(r"^EXCEPTED CRITICAL CVE-2026-990001 libseeded-critical1 ", done.stdout, re.M)
    assert re.search(r"^FAIL HIGH CVE-2026-990002 libseeded-high1 ", done.stdout, re.M)
    one = _report(_seeded("fixable.json")["Results"][0]["Vulnerabilities"][0])
    done, _ = _run(
        tmp_path, one, 0, "--image", FIXTURE_IMAGE, "--pull", "--exceptions", str(exceptions)
    )
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize(
    ("changes", "code", "message"),
    [
        ({"expires": dt.datetime.now(dt.UTC).date() + dt.timedelta(days=15)}, 2, "14 days"),
        ({"image": None}, 2, "image"),
        ({"image": "docker.io/library/alpine:3.14.0"}, 2, "image"),
        ({"image": "docker.io/library/alpine@sha256:" + "0" * 64}, 2, "not pinned"),
        (
            {
                "added": dt.datetime.now(dt.UTC).date() - dt.timedelta(days=14),
                "expires": dt.datetime.now(dt.UTC).date(),
            },
            2,
            "expired",
        ),
        # Another digest the repository pins: valid, but it waives nothing here.
        ({"image": "docker.io/library/postgres@sha256:" + POSTGRES}, 1, "FAIL CRITICAL"),
    ],
)
def test_third_party_entries_out_of_bounds_waive_nothing(
    tmp_path: Path, changes: dict[str, Any], code: int, message: str
) -> None:
    exceptions = _exceptions(tmp_path, **changes)
    one = _report(_seeded("fixable.json")["Results"][0]["Vulnerabilities"][0])
    done, _ = _run(
        tmp_path, one, 0, "--image", FIXTURE_IMAGE, "--pull", "--exceptions", str(exceptions)
    )
    assert done.returncode == code, done.stdout + done.stderr
    assert message in done.stdout + done.stderr


def test_entry_covering_only_a_finding_without_fix_fails_the_run(tmp_path: Path) -> None:
    exceptions = _exceptions(tmp_path, id="CVE-2026-990003", package="libseeded-critical2")
    done, _ = _run(
        tmp_path, _seeded("no-fix.json"), 0, "--image", FIXTURE_IMAGE, "--pull",
        "--exceptions", str(exceptions),
    )  # fmt: skip
    assert done.returncode == 1, done.stdout + done.stderr
    assert "covers only a finding without a fix" in done.stdout


def test_invalid_exceptions_stop_before_docker(tmp_path: Path) -> None:
    bad = tmp_path / "exceptions.yaml"
    bad.write_text("vulnerabilities:\n  - id: CVE-2024-0001\n", encoding="utf-8")
    done, calls = _run(
        tmp_path, _report(), 0, "--image", "papaia-me:scan", "--exceptions", str(bad)
    )
    assert done.returncode == 2  # noqa: PLR2004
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
    assert done.returncode == 2  # noqa: PLR2004
    assert calls == []


def test_docs_state_the_rule_the_report_and_the_monthly_review() -> None:
    release = (ROOT / "docs/release.md").read_text(encoding="utf-8")
    section = release.split("## Image scan", 1)[1]
    for needle in (
        "with a fix",
        "without a fix",
        "image-scan-report",
        "no-fix.txt",
        "step summary",
        "90 days",
        "14 days",
        "countersignature",
        "### Monthly review",
        "first working day",
        "| Date | Run | Counts per image | Actions |",
    ):
        assert needle in section, needle
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    first_release = changelog.split("## [0.1.0]", 1)[1].split("\n## [", 1)[0]
    assert "no-fix.txt" in first_release
