"""Base images: pinned by version and digest, and listed with their license.

Every `FROM` of every tracked Dockerfile names an image as
`<name>:<version>@sha256:<64 hex>` (not `latest`), an earlier build stage or
`scratch`. The image name must appear in backticks in the table "Container
images" of THIRD_PARTY_LICENSES.md, where its license and reason are recorded.

Usage:
    uv run python scripts/check_base_images.py [--licenses FILE] [DOCKERFILE ...]

Without files every tracked or new Dockerfile is read.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_BYTES = 1024 * 1024

_FROM = re.compile(r"^\s*FROM\s+(?P<rest>.+?)\s*$", re.IGNORECASE)
_PINNED = re.compile(
    r"(?P<name>[a-z0-9][a-z0-9._/-]*(?::[0-9]+/[a-z0-9._/-]+)?)"
    r":(?P<version>[A-Za-z0-9_][A-Za-z0-9._-]{0,127})@sha256:[0-9a-f]{64}"
)
_LISTED = re.compile(r"^\|\s*`(?P<name>[^`]+)`\s*\|")


def short_name(name: str) -> str:
    """`docker.io/library/node` and `node` are the same image."""
    for prefix in ("docker.io/library/", "docker.io/", "library/"):
        if name.startswith(prefix):
            return name.removeprefix(prefix)
    return name


def listed_images(licenses: Path) -> set[str]:
    rows: set[str] = set()
    inside = False
    for line in licenses.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            inside = line.strip() == "## Container images"
        elif inside and (found := _LISTED.match(line)):
            rows.add(short_name(found["name"]))
    return rows


def check_file(path: Path, listed: set[str]) -> list[str]:
    if path.stat().st_size > MAX_BYTES:
        return [f"{path}: larger than {MAX_BYTES} bytes"]
    problems: list[str] = []
    stages: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        found = _FROM.match(line)
        if found is None:
            continue
        words = [w for w in found["rest"].split() if not w.startswith("--")]
        if not words:
            problems.append(f"{path}:{number}: FROM without an image")
            continue
        image = words[0]
        if len(words) >= 3 and words[1].lower() == "as":  # noqa: PLR2004 - FROM x AS name
            stages.add(words[2].lower())
        if image == "scratch" or image.lower() in stages:
            continue
        pinned = _PINNED.fullmatch(image)
        if pinned is None or pinned["version"] == "latest":
            problems.append(f"{path}:{number}: {image} is not pinned by version and digest")
        elif short_name(pinned["name"]) not in listed:
            problems.append(
                f"{path}:{number}: {pinned['name']} is not listed under Container images"
            )
    return problems


def tracked_dockerfiles() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "--", "*Dockerfile*"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [REPO_ROOT / line for line in out.splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--licenses", type=Path, default=REPO_ROOT / "THIRD_PARTY_LICENSES.md")
    parser.add_argument("files", nargs="*", type=Path)
    args = parser.parse_args(argv)
    files = args.files or tracked_dockerfiles()
    listed = listed_images(args.licenses)
    problems = [p for f in files for p in check_file(f, listed)]
    for problem in problems:
        print(f"check-base-images: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"check-base-images: {len(files)} Dockerfiles, every base image pinned and listed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
