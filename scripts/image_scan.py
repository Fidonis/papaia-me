"""Scan a container image and fail on fixable HIGH and CRITICAL findings.

The image is written to an archive with `docker save` in a temporary folder.
The scanner runs as a container from an image pinned by version and digest,
reads that archive from a read-only mount and gets neither the Docker socket
nor a capability; it runs with the caller's user id, so the database cache it
fills stays removable. The exceptions in docker/me/scan-exceptions.yaml are
checked first (scripts/check_scan_exceptions.py) and handed to the scanner as
its ignore file.

Exit codes: 0 clean, 1 findings, 2 usage or scanner error. With
`--expect-findings` the meaning of 0 and 1 is swapped: the run passes only when
the scanner reports at least one fixable HIGH or CRITICAL finding, which is
how CI proves on a fixture image that the gate is not a silent pass.

Usage::

    uv run python scripts/image_scan.py --scanner REF --image REF
        [--exceptions FILE] [--cache DIR] [--report FILE] [--name NAME]
        [--pull] [--expect-findings]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import check_scan_exceptions

REPO_ROOT = Path(__file__).resolve().parent.parent
SEVERITIES = ("HIGH", "CRITICAL")
# Distinct from 1, which the scanner also uses for its own errors.
FINDINGS_EXIT = 3
TIMEOUT = 1800

_PINNED = re.compile(
    r"[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?"
    r":[A-Za-z0-9_][A-Za-z0-9._-]{0,127}@sha256:[0-9a-f]{64}"
)
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}")
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")


@dataclass(frozen=True)
class Finding:
    id: str
    package: str
    installed: str
    fixed: str
    severity: str


def require_pinned(scanner: str) -> str:
    """The scanner image must name a version and a digest."""
    if not _PINNED.fullmatch(scanner):
        raise ValueError("the scanner image must be pinned as <name>:<version>@sha256:<64 hex>")
    return scanner


def scanner_command(
    *, scanner: str, inputs: Path, outputs: Path, cache: Path, name: str, user: str | None
) -> list[str]:
    """The `docker run` of the scanner on inputs/image.tar."""
    command = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--env",
        "HOME=/tmp",
    ]
    if user is not None:
        command += ["--user", user]
    command += [
        "--volume",
        f"{inputs}:/scan/in:ro",
        "--volume",
        f"{outputs}:/scan/out",
        "--volume",
        f"{cache}:/cache",
        require_pinned(scanner),
        "image",
        "--input",
        "/scan/in/image.tar",
        "--cache-dir",
        "/cache",
        "--scanners",
        "vuln",
        "--severity",
        ",".join(SEVERITIES),
        "--ignore-unfixed",
        "--ignorefile",
        "/scan/in/exceptions.yaml",
        "--exit-code",
        str(FINDINGS_EXIT),
        "--format",
        "json",
        "--output",
        "/scan/out/report.json",
        "--timeout",
        "20m",
        "--no-progress",
        "--quiet",
    ]
    return command


def findings(report: dict[str, Any]) -> list[Finding]:
    """Fixable HIGH and CRITICAL findings of a JSON report."""
    out = []
    for result in report.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            if vuln.get("Severity") in SEVERITIES and vuln.get("FixedVersion"):
                out.append(
                    Finding(
                        id=str(vuln.get("VulnerabilityID", "?")),
                        package=str(vuln.get("PkgName", "?")),
                        installed=str(vuln.get("InstalledVersion", "?")),
                        fixed=str(vuln.get("FixedVersion")),
                        severity=str(vuln.get("Severity")),
                    )
                )
    return out


def decide(exit_code: int, report: dict[str, Any] | None, *, expect_findings: bool) -> int:
    """0 pass, 1 gate failed, 2 the scanner did not produce a usable result."""
    if report is None or exit_code not in (0, FINDINGS_EXIT):
        return 2
    fixable = bool(findings(report))
    if expect_findings:
        return 0 if exit_code == FINDINGS_EXIT and fixable else 1
    return 1 if fixable or exit_code == FINDINGS_EXIT else 0


def _docker(*args: str) -> None:
    done = subprocess.run(["docker", *args], capture_output=True, check=False, timeout=TIMEOUT)
    if done.returncode != 0:
        tail = done.stderr.decode(errors="replace")[-400:]
        raise RuntimeError(f"docker {args[0]} failed: {tail}")


def run(args: argparse.Namespace) -> int:
    problems = check_scan_exceptions.check_file(args.exceptions)
    if problems:
        for problem in problems:
            print(f"image_scan: {args.exceptions}: {problem}", file=sys.stderr)
        return 2
    cache: Path = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    user = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else None
    with tempfile.TemporaryDirectory(prefix="image-scan-") as tmp:
        inputs, outputs = Path(tmp, "in"), Path(tmp, "out")
        inputs.mkdir()
        outputs.mkdir()
        shutil.copyfile(args.exceptions, inputs / "exceptions.yaml")
        if args.pull:
            _docker("pull", "--quiet", args.image)
        _docker("save", "-o", str(inputs / "image.tar"), args.image)
        command = scanner_command(
            scanner=args.scanner,
            inputs=inputs,
            outputs=outputs,
            cache=cache,
            name=args.name,
            user=user,
        )
        done = subprocess.run(command, capture_output=True, check=False, timeout=TIMEOUT)
        report_file = outputs / "report.json"
        report = None
        if report_file.is_file():
            report = json.loads(report_file.read_text(encoding="utf-8"))
            if args.report is not None:
                shutil.copyfile(report_file, args.report)
    result = decide(done.returncode, report, expect_findings=args.expect_findings)
    if result == 2:  # noqa: PLR2004
        tail = done.stderr.decode(errors="replace")[-800:]
        print(f"image_scan: scanner exit {done.returncode}: {tail}", file=sys.stderr)
        return 2
    found = findings(report or {})
    for item in found:
        print(f"{item.severity} {item.id} {item.package} {item.installed} -> {item.fixed}")
    label = "expected findings" if args.expect_findings else "image"
    print(f"{args.image}: {len(found)} fixable HIGH/CRITICAL finding(s) ({label})")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scanner", required=True, help="scanner image, pinned by digest")
    parser.add_argument("--image", required=True, help="image to scan (local or with --pull)")
    parser.add_argument(
        "--exceptions", type=Path, default=REPO_ROOT / check_scan_exceptions.EXCEPTIONS
    )
    parser.add_argument("--cache", type=Path, default=REPO_ROOT / "build/image-scan-cache")
    parser.add_argument("--report", type=Path, help="keep the JSON report here")
    parser.add_argument("--name", default=f"image-scan-{os.getpid()}", help="container name")
    parser.add_argument("--pull", action="store_true", help="pull the image first")
    parser.add_argument(
        "--expect-findings", action="store_true", help="pass only on fixable findings"
    )
    args = parser.parse_args(argv)
    try:
        require_pinned(args.scanner)
    except ValueError as exc:
        parser.error(str(exc))
    if not _IMAGE.fullmatch(args.image):
        parser.error("image must be a plain image reference")
    if not _NAME.fullmatch(args.name):
        parser.error("name must match [a-z0-9][a-z0-9_.-]*")
    try:
        return run(args)
    except (OSError, RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        print(f"image_scan: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
