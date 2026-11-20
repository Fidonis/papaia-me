"""Foreign notices, blocked names and blocked claims (clean room).

Scans every file git would version (tracked plus new, not ignored) for:

* the names of other assistant products the clean-room rules protect against,
  anywhere, also in paths;
* claims of compatibility with, or replacement of, another product;
* foreign copyright notices and non-MIT SPDX identifiers outside the files
  that are meant to carry them;
* license-key code.

The markers are stored base64-encoded so that this file does not match
itself and does not name the products either.

Usage: uv run python scripts/check_foreign_marks.py [--root DIR]
"""

from __future__ import annotations

import argparse
import base64
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent


def _b64(value: str) -> str:
    return base64.b64decode(value).decode("utf-8")


# Names of other assistant products. Extend with every product that is
# observed, even only as a user.
_BLOCKED_NAMES = [_b64(v) for v in ("YW1haWtv", "b3BlbmNsYXc=", "Y2xhd2Rib3Q=", "bW9sdGJvdA==")]
_NAME_RE = re.compile(
    r"(?<![a-z0-9])(?:" + "|".join(re.escape(n) for n in _BLOCKED_NAMES) + r")(?![a-z0-9])",
    re.IGNORECASE,
)
# Claims of compatibility or replacement.
_CLAIM_RE = re.compile(
    r"\b(?:drop-in replacement|compatible with|alternative to|replacement for)\b", re.IGNORECASE
)
_COPYRIGHT_RE = re.compile(r"copyright\s*(?:\(c\)|©)", re.IGNORECASE)
_SPDX_RE = re.compile(r"SPDX-License-Identifier:\s*(\S+)")
_LICENSE_KEY_RE = re.compile(r"license[_-]?key", re.IGNORECASE)

# Files that are meant to carry third-party notices or that state the rule.
_NOTICE_FILES = {"LICENSE", "THIRD_PARTY_LICENSES.md"}
_CLAIM_EXEMPT = {"AGENTS.md", "CONTRIBUTING.md"}
_SELF = PurePosixPath("scripts/check_foreign_marks.py")
_BINARY_SUFFIXES = {".png", ".jpg", ".ico", ".woff", ".woff2", ".mo", ".gz"}


def tracked_files(root: Path) -> list[PurePosixPath]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return [PurePosixPath(p) for p in out.split("\0") if p]


def check_path(path: PurePosixPath) -> list[str]:
    return ["blocked name in path"] if _NAME_RE.search(str(path)) else []


def check_text(path: PurePosixPath, text: str) -> list[str]:
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if _NAME_RE.search(line):
            findings.append(f"blocked product name (line {lineno})")
        if path.name not in _CLAIM_EXEMPT and _CLAIM_RE.search(line):
            findings.append(f"compatibility or replacement claim (line {lineno})")
        if path.name in _NOTICE_FILES:
            continue
        if _COPYRIGHT_RE.search(line) and "fidonis" not in line.lower():
            findings.append(f"foreign copyright notice (line {lineno})")
        spdx = _SPDX_RE.search(line)
        if spdx and spdx.group(1) != "MIT":
            findings.append(f"foreign SPDX identifier {spdx.group(1)} (line {lineno})")
        if _LICENSE_KEY_RE.search(line):
            findings.append(f"license-key code (line {lineno})")
    return findings


def scan(root: Path) -> list[str]:
    report = []
    for rel in tracked_files(root):
        if rel == _SELF:
            continue
        findings = check_path(rel)
        file = root / rel
        if file.is_file() and file.suffix not in _BINARY_SUFFIXES:
            try:
                text = file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = ""
            findings += check_text(rel, text)
        report += [f"  {rel}: {f}" for f in findings]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="foreign marks check")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    report = scan(args.root)
    if report:
        print("Foreign marks check failed:", file=sys.stderr)
        print("\n".join(report), file=sys.stderr)
        return 1
    print("check-foreign-marks: no foreign notices, blocked names or claims.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
