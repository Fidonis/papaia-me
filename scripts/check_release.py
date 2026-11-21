"""One version for the project, the image and a release tag.

The version lives in `pyproject.toml` only. The Makefile derives the image tag
from it, the Dockerfile writes it into the label
`org.opencontainers.image.version` (build argument `VERSION`), and the local
compose file pins `ghcr.io/fidonis/papaia-me:<version>`. Without `--tag` the
check runs in `make lint`; with `--tag vX.Y.Z` the release workflow runs it
before it builds: the tag must name the project version, CHANGELOG.md must have
a dated section for it, and THIRD_PARTY_LICENSES.md must list the container
images.

Usage:
    uv run python scripts/check_release.py [--tag vX.Y.Z] [--root DIR]
    uv run python scripts/check_release.py --print-version
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
IMAGE = "ghcr.io/fidonis/papaia-me"
PYPROJECT = "pyproject.toml"
MAKEFILE = "Makefile"
DOCKERFILE = "docker/me/Dockerfile"
COMPOSE = "docker/me/compose.yaml"
CHANGELOG = "CHANGELOG.md"
LICENSES = "THIRD_PARTY_LICENSES.md"
FILES = (PYPROJECT, MAKEFILE, DOCKERFILE, COMPOSE, CHANGELOG, LICENSES)
MAX_BYTES = 1024 * 1024

_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})")
_MAKE_IMAGE = re.compile(r"^IMAGE \?= " + re.escape(IMAGE) + r":\$\(VERSION\)$", re.MULTILINE)
_MAKE_VERSION = re.compile(r"^VERSION :?= .*pyproject\.toml", re.MULTILINE)
_ARG = re.compile(r"^ARG VERSION$", re.MULTILINE)
_LABEL = re.compile(r'org\.opencontainers\.image\.version="\$\{VERSION\}"')
_SECTION = re.compile(r"^## \[(?P<version>[^\]]+)\](?P<rest>.*)$")
_DATED = re.compile(r" - [0-9]{4}-[0-9]{2}-[0-9]{2}")


class ReleaseError(Exception):
    """A file the check reads is missing or malformed."""


def _text(root: Path, name: str) -> str:
    path = root / name
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ReleaseError(f"{name}: larger than {MAX_BYTES} bytes")
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ReleaseError(f"{name}: cannot read") from exc


def project_version(root: Path) -> str:
    """`project.version` of pyproject.toml, checked to be X.Y.Z."""
    try:
        data = tomllib.loads(_text(root, PYPROJECT))
    except tomllib.TOMLDecodeError as exc:
        raise ReleaseError(f"{PYPROJECT}: not TOML") from exc
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        raise ReleaseError(f"{PYPROJECT}: version {version!r} is not X.Y.Z")
    return version


def _compose_service(root: Path) -> dict[str, Any]:
    try:
        data = yaml.safe_load(_text(root, COMPOSE))
    except yaml.YAMLError as exc:
        raise ReleaseError(f"{COMPOSE}: not YAML") from exc
    services = data.get("services") if isinstance(data, dict) else None
    service = services.get("me-web") if isinstance(services, dict) else None
    if not isinstance(service, dict):
        raise ReleaseError(f"{COMPOSE}: no service me-web")
    return service


def _changelog_section(text: str, version: str) -> list[str] | None:
    """Lines of the section `## [version] - YYYY-MM-DD`, or None when it is missing or undated."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _SECTION.match(line)
        if match and match["version"] == version:
            if not _DATED.fullmatch(match["rest"]):
                return None
            body: list[str] = []
            for following in lines[index + 1 :]:
                if following.startswith("## "):
                    break
                body.append(following)
            return body
    return None


def check(root: Path, tag: str | None) -> list[str]:
    """Every deviation; empty when the version is consistent (and the tag releasable)."""
    errors: list[str] = []
    try:
        version = project_version(root)
    except ReleaseError as exc:
        return [str(exc)]

    try:
        makefile = _text(root, MAKEFILE)
        if not _MAKE_VERSION.search(makefile) or not _MAKE_IMAGE.search(makefile):
            errors.append(
                f"{MAKEFILE}: VERSION must be read from {PYPROJECT} and "
                f"IMAGE must be {IMAGE}:$(VERSION)"
            )
        dockerfile = _text(root, DOCKERFILE)
        if not _ARG.search(dockerfile) or not _LABEL.search(dockerfile):
            errors.append(
                f"{DOCKERFILE}: needs ARG VERSION and the label "
                'org.opencontainers.image.version="${VERSION}"'
            )
        service = _compose_service(root)
        image = service.get("image")
        if image != f"{IMAGE}:{version}":
            errors.append(f"{COMPOSE}: image {image!r} is not {IMAGE}:{version}")
        build = service.get("build")
        args = build.get("args") if isinstance(build, dict) else None
        if not isinstance(args, dict) or args.get("VERSION") != version:
            errors.append(f"{COMPOSE}: build argument VERSION is not {version}")
    except ReleaseError as exc:
        errors.append(str(exc))

    if tag is None:
        return errors

    if not re.fullmatch(r"v" + _VERSION.pattern, tag):
        errors.append(f"tag {tag!r} is not vX.Y.Z")
    elif tag != f"v{version}":
        errors.append(f"tag {tag} does not name the project version {version}")
    try:
        section = _changelog_section(_text(root, CHANGELOG), version)
        if section is None:
            errors.append(f"{CHANGELOG}: no section '## [{version}] - YYYY-MM-DD'")
        elif not any(line.strip() for line in section):
            errors.append(f"{CHANGELOG}: section {version} is empty")
        if "## Container images" not in _text(root, LICENSES):
            errors.append(f"{LICENSES}: no list of the container images")
    except ReleaseError as exc:
        errors.append(str(exc))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tag", help="release tag vX.Y.Z to check")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--print-version", action="store_true", help="print the version and exit")
    args = parser.parse_args(argv)

    if args.print_version:
        try:
            print(project_version(args.root))
        except ReleaseError as exc:
            print(f"check-release: {exc}", file=sys.stderr)
            return 1
        return 0

    errors = check(args.root, args.tag)
    for error in errors:
        print(f"check-release: {error}", file=sys.stderr)
    if errors:
        return 1
    what = f"tag {args.tag}" if args.tag else "version"
    print(f"check-release: {what} consistent ({project_version(args.root)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
