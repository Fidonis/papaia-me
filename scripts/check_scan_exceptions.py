"""Exceptions of the image scan: narrow, digest-scoped and at most 14 days long.

The image scan (scripts/image_scan.py) blocks every CRITICAL or HIGH finding
with a fix and lists the ones without a fix; those need no entry. A finding
with a fix in the repository's own image is fixed, never excepted. The one
entry docker/me/scan-exceptions.yaml accepts is for a third-party image whose
distribution already ships the fix while the upstream image is not rebuilt
yet. Each entry carries exactly:

- `id`: CVE, GHSA, DSA or DLA identifier;
- `image`: `repository[:tag]@sha256:<64 hex>`, a digest this repository pins
  (Makefile, docker/me/Dockerfile, docker/me/compose*.yaml), never the own image;
- `package`: the package the finding is reported for;
- `statement`: the reason, 20 to 500 characters;
- `added` and `expires`: dates, `expires` at most 14 days after `added`;
- `countersignature`: `pending` until the security officer signs, then
  `signed YYYY-MM-DD` (not before `added`, not in the future).

An expired entry, a refused entry, unknown fields and duplicates fail here,
in `make lint`, and stop the image scan.

Usage: uv run python scripts/check_scan_exceptions.py [--file FILE]
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS = "docker/me/scan-exceptions.yaml"
MAX_BYTES = 256 * 1024
MAX_TERM_DAYS = 14
OWN_REPOSITORY = "ghcr.io/fidonis/papaia-me"
FIELDS = {"id", "image", "package", "statement", "added", "expires", "countersignature"}
# Files whose image references are the repository's pins.
PIN_FILES = ("Makefile", "docker/me/Dockerfile", "docker/me/compose*.yaml")
_ID = re.compile(
    r"CVE-\d{4}-\d{4,7}|GHSA(?:-[23456789cfghjmpqrvwx]{4}){3}|DSA-\d{1,6}-\d{1,3}|DLA-\d{1,6}-\d{1,3}"
)
_REPOSITORY = r"[a-z0-9][a-z0-9._-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*){0,4}"
_IMAGE = re.compile(
    rf"(?P<repo>{_REPOSITORY})(?::[A-Za-z0-9_][A-Za-z0-9._-]{{0,127}})?@(?P<digest>sha256:[0-9a-f]{{64}})"
)
_PIN = re.compile(
    rf"(?<![A-Za-z0-9._/:-])(?P<repo>{_REPOSITORY})(?::[A-Za-z0-9_][A-Za-z0-9._-]{{0,127}})?"
    r"@(?P<digest>sha256:[0-9a-f]{64})"
)
_PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+:~/@-]{0,127}")
_SIGNED = re.compile(r"signed (\d{4}-\d{2}-\d{2})")


@dataclass(frozen=True)
class Entry:
    """One accepted entry, in the form the gate matches findings against."""

    id: str
    repository: str
    digest: str
    package: str
    expires: dt.date


def normalize_repository(repository: str) -> str:
    """Docker Hub names in their short form: `docker.io/library/alpine` is `alpine`."""
    for prefix in ("index.docker.io/", "docker.io/", "registry-1.docker.io/"):
        if repository.startswith(prefix):
            repository = repository[len(prefix) :]
            break
    return repository.removeprefix("library/")


def parse_image(reference: str) -> tuple[str, str] | None:
    """(normalized repository, digest) of `repository[:tag]@sha256:...`, else None."""
    match = _IMAGE.fullmatch(reference)
    if match is None:
        return None
    return normalize_repository(match["repo"]), match["digest"]


def pinned_images(root: Path = REPO_ROOT) -> set[tuple[str, str]]:
    """Every (repository, digest) the repository pins in its build and run files."""
    pins: set[tuple[str, str]] = set()
    for pattern in PIN_FILES:
        for path in sorted(root.glob(pattern)):
            for match in _PIN.finditer(path.read_text(encoding="utf-8")):
                pins.add((normalize_repository(match["repo"]), match["digest"]))
    return pins


def _date(entry: dict[str, Any], key: str, where: str, problems: list[str]) -> dt.date | None:
    if key not in entry:
        problems.append(f"{where}: {key} is missing")
        return None
    value = entry[key]
    if not isinstance(value, dt.date) or isinstance(value, dt.datetime):
        problems.append(f"{where}: {key} must be a date (YYYY-MM-DD, unquoted)")
        return None
    return value


def _image(entry: dict[str, Any], where: str, pins: set[tuple[str, str]]) -> list[str]:
    image = entry.get("image")
    parsed = parse_image(image) if isinstance(image, str) and len(image) <= 512 else None  # noqa: PLR2004
    if parsed is None:
        return [f"{where}: image must be repository[:tag]@sha256:<64 hex>"]
    if parsed[0] == OWN_REPOSITORY:
        return [f"{where}: the own image is not excepted; fix the finding instead"]
    if parsed not in pins:
        return [f"{where}: {image} is not pinned by this repository"]
    return []


def _countersignature(
    entry: dict[str, Any], where: str, added: dt.date | None, today: dt.date
) -> list[str]:
    value = entry.get("countersignature")
    if value == "pending":
        return []
    match = _SIGNED.fullmatch(value) if isinstance(value, str) else None
    try:
        signed = dt.date.fromisoformat(match[1]) if match else None
    except ValueError:
        signed = None
    if signed is None:
        return [f"{where}: countersignature must be 'pending' or 'signed YYYY-MM-DD'"]
    if added is not None and signed < added:
        return [f"{where}: countersignature signed before it was added"]
    if signed > today:
        return [f"{where}: countersignature signed in the future"]
    return []


def _entry(
    number: int, entry: Any, today: dt.date, pins: set[tuple[str, str]], seen: set[Any]
) -> list[str]:
    where = f"entry {number}"
    if not isinstance(entry, dict):
        return [f"{where} must be a mapping"]
    problems = [f"{where}: unknown field {key}" for key in sorted(set(entry) - FIELDS, key=str)]
    ident = entry.get("id")
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        problems.append(f"{where}: id must be a CVE, GHSA, DSA or DLA identifier")
    package = entry.get("package")
    if not isinstance(package, str) or not _PACKAGE.fullmatch(package):
        problems.append(
            f"{where}: package must name one package (no spaces, at most 128 characters)"
        )
    problems.extend(_image(entry, where, pins))
    key = (ident, entry.get("image"), package)
    if key in seen:
        problems.append(f"{where}: {ident} for {package} of {entry.get('image')} listed twice")
    else:
        seen.add(key)
    statement = entry.get("statement")
    if not isinstance(statement, str) or not 20 <= len(statement.strip()) <= 500:  # noqa: PLR2004
        problems.append(f"{where}: statement must give the reason in 20 to 500 characters")
    added = _date(entry, "added", where, problems)
    expires = _date(entry, "expires", where, problems)
    if added is not None and added > today:
        problems.append(f"{where}: added lies in the future")
    if expires is not None:
        if added is not None and not 0 < (expires - added).days <= MAX_TERM_DAYS:
            problems.append(
                f"{where}: expires must be after added and at most {MAX_TERM_DAYS} days after it"
            )
        if expires <= today:
            problems.append(
                f"{where}: expired on {expires.isoformat()}; remove it or re-pin the image"
            )
    problems.extend(_countersignature(entry, where, added, today))
    return problems


def check(data: Any, today: dt.date, pins: set[tuple[str, str]]) -> list[str]:
    """Problems of the parsed exceptions file; empty when it is valid."""
    if not isinstance(data, dict) or "vulnerabilities" not in data:
        return ["the file must be a mapping with the key vulnerabilities"]
    problems = [f"unknown key {key}" for key in sorted(set(data) - {"vulnerabilities"}, key=str)]
    entries_ = data["vulnerabilities"]
    if not isinstance(entries_, list):
        return [*problems, "vulnerabilities must be a list"]
    seen: set[Any] = set()
    for number, entry in enumerate(entries_, start=1):
        problems.extend(_entry(number, entry, today, pins, seen))
    return problems


def entries(data: dict[str, Any]) -> list[Entry]:
    """The entries of a file that `check` accepted."""
    out = []
    for entry in data["vulnerabilities"]:
        repository, digest = parse_image(entry["image"]) or ("", "")
        out.append(
            Entry(
                id=entry["id"],
                repository=repository,
                digest=digest,
                package=entry["package"],
                expires=entry["expires"],
            )
        )
    return out


def _read(path: Path) -> tuple[Any, list[str]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, [f"{path}: {exc.strerror}"]
    if len(raw) > MAX_BYTES:
        return None, [f"{path} is larger than {MAX_BYTES} bytes"]
    try:
        return yaml.safe_load(raw), []
    except yaml.YAMLError as exc:
        return None, [f"{path}: not valid YAML ({exc})"]


def load(
    path: Path, today: dt.date | None = None, pins: set[tuple[str, str]] | None = None
) -> tuple[list[Entry], list[str]]:
    """The accepted entries of one file, or the problems that refuse it."""
    data, problems = _read(path)
    if problems:
        return [], problems
    today = today or dt.datetime.now(dt.UTC).date()
    problems = check(data, today, pinned_images() if pins is None else pins)
    return ([] if problems else entries(data)), problems


def check_file(
    path: Path, today: dt.date | None = None, pins: set[tuple[str, str]] | None = None
) -> list[str]:
    """Read and check one file; reading errors are problems too."""
    return load(path, today, pins)[1]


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
