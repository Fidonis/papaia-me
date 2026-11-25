"""Scan a container image and fail on fixable HIGH and CRITICAL findings.

The image is written to an archive with `docker save` in a temporary folder.
The scanner runs as a container from an image pinned by version and digest,
reads that archive from a read-only mount and gets neither the Docker socket
nor a capability; it runs with the caller's user id, so the database cache it
fills stays removable. It writes the complete JSON report: every severity,
with and without a fix, nothing ignored.

The gate decides from that report (docs/release.md, "Image scan"): a CRITICAL
or HIGH finding with a fix fails unless a time-boxed third-party entry of
docker/me/scan-exceptions.yaml covers its id and package for the scanned
digest (scripts/check_scan_exceptions.py checks the file first); one without
a fix passes and is listed in the output, in `--no-fix` and in the step
summary (`$GITHUB_STEP_SUMMARY`). MEDIUM, LOW and UNKNOWN are counted. Titles
and descriptions of the report are never printed.

Exit codes: 0 passed, 1 gate failed, 2 usage, exception file or scanner
error. With `--expect-findings` the meaning of 0 and 1 is swapped: the run
passes only when the gate fails on at least one fixable HIGH or CRITICAL
finding, which is how CI proves on a fixture image that the gate is not a
silent pass.

Usage::

    uv run python scripts/image_scan.py --scanner REF --image REF
        [--exceptions FILE] [--cache DIR] [--report FILE] [--no-fix FILE]
        [--name NAME] [--pull] [--expect-findings]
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
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import check_scan_exceptions

REPO_ROOT = Path(__file__).resolve().parent.parent
SEVERITIES = ("CRITICAL", "HIGH")
ALL_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
SCHEMA_VERSION = 2
TIMEOUT = 1800

_PINNED = re.compile(
    r"[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?"
    r":[A-Za-z0-9_][A-Za-z0-9._-]{0,127}@sha256:[0-9a-f]{64}"
)
_IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}")
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
# Ids, package names and versions: printable, no spaces, bounded.
_FIELD = re.compile(r"[\x21-\x7e]{1,200}")
# FixedVersion: one version or up to ten, separated by ", " as the scanner
# writes them for language packages ("1.26.19, 2.2.2"); any is a fix.
_FIXED = re.compile(r"[\x21-\x2b\x2d-\x7e]{1,100}(?:, [\x21-\x2b\x2d-\x7e]{1,100}){0,9}")


@dataclass(frozen=True)
class Finding:
    id: str
    package: str
    installed: str
    fixed: str
    severity: str

    @property
    def fixable(self) -> bool:
        return bool(self.fixed)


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


class ReportError(ValueError):
    """The scanner's report does not have the expected form."""


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _FIELD.fullmatch(value):
        raise ReportError(f"report: {what} is not a plain value")
    return value


def _fixed(value: Any) -> str:
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not _FIXED.fullmatch(value):
        raise ReportError("report: FixedVersion is not a plain version list")
    return value


def platform(report: dict[str, Any]) -> str:
    """`os/architecture` of the scanned image, from the report."""
    config = (report.get("Metadata") or {}).get("ImageConfig") or {}
    if not isinstance(config, dict):
        raise ReportError("report: Metadata.ImageConfig is not a mapping")
    system = _text(config.get("os") or "unknown", "os")
    arch = _text(config.get("architecture") or "unknown", "architecture")
    return f"{system}/{arch}"


def _vulnerabilities(report: Any) -> list[dict[str, Any]]:
    if not isinstance(report, dict) or report.get("SchemaVersion") != SCHEMA_VERSION:
        raise ReportError(f"report: SchemaVersion must be {SCHEMA_VERSION}")
    results = report.get("Results")
    if results is None:
        return []
    if not isinstance(results, list):
        raise ReportError("report: Results is not a list")
    out = []
    for result in results:
        if not isinstance(result, dict):
            raise ReportError("report: a result is not a mapping")
        vulns = result.get("Vulnerabilities")
        if vulns is None:
            continue
        if not isinstance(vulns, list) or not all(isinstance(v, dict) for v in vulns):
            raise ReportError("report: Vulnerabilities is not a list of mappings")
        out.extend(vulns)
    return out


def _finding(vuln: dict[str, Any]) -> Finding:
    severity = vuln.get("Severity")
    if severity not in ALL_SEVERITIES:
        raise ReportError("report: unknown severity")
    return Finding(
        id=_text(vuln.get("VulnerabilityID"), "VulnerabilityID"),
        package=_text(vuln.get("PkgName"), "PkgName"),
        installed=_text(vuln.get("InstalledVersion"), "InstalledVersion"),
        fixed=_fixed(vuln.get("FixedVersion")),
        severity=str(severity),
    )


def findings(report: dict[str, Any]) -> list[Finding]:
    """HIGH and CRITICAL findings of a JSON report, with a fix or without one."""
    out = []
    for vuln in _vulnerabilities(report):
        finding = _finding(vuln)
        if finding.severity in SEVERITIES:
            out.append(finding)
    return out


def counts(report: dict[str, Any]) -> dict[str, int]:
    """Number of findings per severity, every severity of the report."""
    total = dict.fromkeys(ALL_SEVERITIES, 0)
    for vuln in _vulnerabilities(report):
        total[_finding(vuln).severity] += 1
    return total


@dataclass(frozen=True)
class Gate:
    failing: list[Finding]
    excepted: list[Finding]
    no_fix: list[Finding]
    stale: list[check_scan_exceptions.Entry]
    counts: dict[str, int]


def gate(report: dict[str, Any], waivers: Sequence[check_scan_exceptions.Entry]) -> Gate:
    """Sort the HIGH and CRITICAL findings by the rule.

    `waivers` are the entries that apply to the scanned image (`waivers_for`).
    A finding with a fix fails unless one of them names its id and package; a
    finding without a fix is listed. A waiver that covers no finding with a
    fix but one without is stale: the report lists that finding instead.
    """
    platform(report)
    failing, excepted, no_fix = [], [], []
    used: set[check_scan_exceptions.Entry] = set()
    for finding in findings(report):
        if not finding.fixable:
            no_fix.append(finding)
            continue
        waiver = next(
            (w for w in waivers if (w.id, w.package) == (finding.id, finding.package)), None
        )
        if waiver is None:
            failing.append(finding)
        else:
            used.add(waiver)
            excepted.append(finding)
    unfixed = {(f.id, f.package) for f in no_fix}
    stale = [w for w in waivers if w not in used and (w.id, w.package) in unfixed]
    return Gate(failing, excepted, no_fix, stale, counts(report))


def scanned_images(image: str, report: dict[str, Any]) -> set[tuple[str, str]]:
    """(repository, digest) pairs the scanned image is known by.

    The digest of the reference that was scanned and the registry digests the
    report names; a local build has neither, so no entry ever applies to it.
    """
    out = set()
    parsed = check_scan_exceptions.parse_image(image)
    if parsed is not None:
        out.add(parsed)
    repo_digests = (report.get("Metadata") or {}).get("RepoDigests") or []
    if isinstance(repo_digests, list):
        for reference in repo_digests:
            if isinstance(reference, str) and (
                parsed := check_scan_exceptions.parse_image(reference)
            ):
                out.add(parsed)
    return out


def waivers_for(
    entries: Sequence[check_scan_exceptions.Entry], scanned: set[tuple[str, str]]
) -> list[check_scan_exceptions.Entry]:
    """The entries scoped to one of the scanned image's digests."""
    return [e for e in entries if (e.repository, e.digest) in scanned]


def decide(
    exit_code: int,
    report: dict[str, Any] | None,
    *,
    expect_findings: bool,
    waivers: Sequence[check_scan_exceptions.Entry] = (),
) -> int:
    """0 pass, 1 gate failed, 2 the scanner did not produce a usable result."""
    if report is None or exit_code != 0:
        return 2
    try:
        result = gate(report, waivers)
    except ReportError:
        return 2
    if expect_findings:
        return 0 if result.failing else 1
    return 1 if result.failing or result.stale else 0


def no_fix_lines(image: str, report: dict[str, Any], result: Gate) -> list[str]:
    """One line per finding without a fix: image, platform, id, package, installed, severity."""
    where = platform(report)
    return [f"{image} {where} {f.id} {f.package} {f.installed} {f.severity}" for f in result.no_fix]


def summary(image: str, report: dict[str, Any], result: Gate) -> str:
    """Markdown counts for the step summary; never titles or descriptions."""
    c = result.counts
    return (
        f"### Image scan: `{image}` ({platform(report)})\n\n"
        "| failing | excepted | without fix | medium | low | unknown |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        f"| {len(result.failing)} | {len(result.excepted)} | {len(result.no_fix)} "
        f"| {c['MEDIUM']} | {c['LOW']} | {c['UNKNOWN']} |\n\n"
    )


def _docker(*args: str) -> None:
    done = subprocess.run(["docker", *args], capture_output=True, check=False, timeout=TIMEOUT)
    if done.returncode != 0:
        tail = done.stderr.decode(errors="replace")[-400:]
        raise RuntimeError(f"docker {args[0]} failed: {tail}")


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def _scan(args: argparse.Namespace) -> tuple[int, dict[str, Any] | None, str]:
    cache: Path = args.cache.resolve()
    cache.mkdir(parents=True, exist_ok=True)
    user = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else None
    with tempfile.TemporaryDirectory(prefix="image-scan-") as tmp:
        inputs, outputs = Path(tmp, "in"), Path(tmp, "out")
        inputs.mkdir()
        outputs.mkdir()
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
    return done.returncode, report, done.stderr.decode(errors="replace")[-800:]


def report_gate(
    image: str,
    report: dict[str, Any],
    entries: Sequence[check_scan_exceptions.Entry],
    *,
    expect_findings: bool,
    no_fix: Path | None = None,
    step_summary: Path | None = None,
) -> int:
    """Gate one report, print the findings and write the no-fix list and summary."""
    waivers = waivers_for(entries, scanned_images(image, report))
    try:
        sorted_ = gate(report, waivers)
    except ReportError as exc:
        print(f"image_scan: {exc}", file=sys.stderr)
        return 2
    result = decide(0, report, expect_findings=expect_findings, waivers=waivers)
    for label, items in (("FAIL", sorted_.failing), ("EXCEPTED", sorted_.excepted)):
        for f in items:
            print(f"{label} {f.severity} {f.id} {f.package} {f.installed} -> {f.fixed}")
    for f in sorted_.no_fix:
        print(f"NO-FIX {f.severity} {f.id} {f.package} {f.installed}")
    for w in sorted_.stale:
        print(f"STALE {w.id} {w.package}: the entry covers only a finding without a fix; remove it")
    lines = no_fix_lines(image, report, sorted_)
    if no_fix is not None:
        _append(no_fix, "".join(f"{line}\n" for line in lines))
    if step_summary is not None:
        _append(step_summary, summary(image, report, sorted_))
    label = "expected findings" if expect_findings else "image"
    print(
        f"{image}: {len(sorted_.failing)} failing, {len(sorted_.excepted)} excepted, "
        f"{len(sorted_.no_fix)} without fix ({label})"
    )
    return result


def run(args: argparse.Namespace) -> int:
    for output in (args.no_fix, args.report):
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
    if args.no_fix is not None:
        args.no_fix.touch()
    entries, problems = check_scan_exceptions.load(args.exceptions)
    if problems:
        for problem in problems:
            print(f"image_scan: {args.exceptions}: {problem}", file=sys.stderr)
        return 2
    exit_code, report, tail = _scan(args)
    if report is None or exit_code != 0:
        print(f"image_scan: scanner exit {exit_code}: {tail}", file=sys.stderr)
        return 2
    summary_env = os.environ.get("GITHUB_STEP_SUMMARY")
    return report_gate(
        args.image,
        report,
        entries,
        expect_findings=args.expect_findings,
        no_fix=args.no_fix,
        step_summary=Path(summary_env) if summary_env else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scanner", required=True, help="scanner image, pinned by digest")
    parser.add_argument("--image", required=True, help="image to scan (local or with --pull)")
    parser.add_argument(
        "--exceptions", type=Path, default=REPO_ROOT / check_scan_exceptions.EXCEPTIONS
    )
    parser.add_argument("--cache", type=Path, default=REPO_ROOT / "build/image-scan-cache")
    parser.add_argument("--report", type=Path, help="keep the complete JSON report here")
    parser.add_argument(
        "--no-fix", type=Path, help="append the HIGH and CRITICAL findings without a fix here"
    )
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
