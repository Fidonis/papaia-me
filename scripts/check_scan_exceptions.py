"""Exceptions of the image scan: one advisory, a reason and an expiry each.

docker/me/scan-exceptions.yaml is handed to the scanner as its ignore file
(scripts/image_scan.py). An exception is a reviewed decision, so each entry
carries exactly `id` (CVE, GHSA, DSA or DLA identifier), `statement` (why the
finding does not apply or cannot be fixed yet, 20 to 500 characters) and
`expired_at` (a date, at most 366 days ahead). A past date fails here and is
ignored by the scanner, so the finding counts again until it is reviewed.

Usage: uv run python scripts/check_scan_exceptions.py [--file FILE]
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS = "docker/me/scan-exceptions.yaml"
MAX_BYTES = 256 * 1024
MAX_DAYS = 366
FIELDS = {"id", "statement", "expired_at"}
_ID = re.compile(
    r"CVE-\d{4}-\d{4,7}|GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}|DSA-\d{1,6}-\d{1,3}|DLA-\d{1,6}-\d{1,3}"
)


def _entry(number: int, entry: Any, today: dt.date, seen: set[str]) -> list[str]:
    where = f"entry {number}"
    if not isinstance(entry, dict):
        return [f"{where} must be a mapping"]
    problems = [f"{where}: unknown field {key}" for key in sorted(set(entry) - FIELDS, key=str)]
    ident = entry.get("id")
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        problems.append(f"{where}: id must be a CVE, GHSA, DSA or DLA identifier")
    elif ident in seen:
        problems.append(f"{where}: {ident} listed twice")
    else:
        seen.add(ident)
    statement = entry.get("statement")
    if not isinstance(statement, str) or not 20 <= len(statement.strip()) <= 500:  # noqa: PLR2004
        problems.append(f"{where}: statement must give the reason in 20 to 500 characters")
    if "expired_at" not in entry:
        problems.append(f"{where}: expired_at is missing")
        return problems
    expiry = entry["expired_at"]
    if not isinstance(expiry, dt.date) or isinstance(expiry, dt.datetime):
        problems.append(f"{where}: expired_at must be a date (YYYY-MM-DD, unquoted)")
    elif expiry <= today:
        problems.append(f"{where}: expired on {expiry.isoformat()}; review it or remove it")
    elif (expiry - today).days > MAX_DAYS:
        problems.append(f"{where}: expired_at is more than {MAX_DAYS} days ahead")
    return problems


def check(data: Any, today: dt.date) -> list[str]:
    """Problems of the parsed exceptions file; empty when it is valid."""
    if not isinstance(data, dict) or "vulnerabilities" not in data:
        return ["the file must be a mapping with the key vulnerabilities"]
    problems = [f"unknown key {key}" for key in sorted(set(data) - {"vulnerabilities"}, key=str)]
    entries = data["vulnerabilities"]
    if not isinstance(entries, list):
        return [*problems, "vulnerabilities must be a list"]
    seen: set[str] = set()
    for number, entry in enumerate(entries, start=1):
        problems.extend(_entry(number, entry, today, seen))
    return problems


def check_file(path: Path, today: dt.date | None = None) -> list[str]:
    """Read and check one file; reading errors are problems too."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return [f"{path}: {exc.strerror}"]
    if len(raw) > MAX_BYTES:
        return [f"{path} is larger than {MAX_BYTES} bytes"]
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        return [f"{path}: not valid YAML ({exc})"]
    return check(data, today or dt.datetime.now(dt.UTC).date())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", type=Path, default=REPO_ROOT / EXCEPTIONS)
    args = parser.parse_args(argv)
    problems = check_file(args.file)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    print(f"{args.file}: valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
