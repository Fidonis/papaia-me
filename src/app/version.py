"""The area's own release, for the version line of the kit's frame.

`pyproject.toml` is the only place of the version (scripts/check_release.py): the
repository's own in a checkout, the copy the image carries next to the packages.
"""

from __future__ import annotations

import tomllib
from functools import cache
from pathlib import Path

PROJECT = "papaia-me"
_HERE = Path(__file__).resolve()
# /srv/app/version.py in the image, src/app/version.py in a checkout.
PLACES = (_HERE.parents[1] / "pyproject.toml", _HERE.parents[2] / "pyproject.toml")


def read_version(places: tuple[Path, ...] = PLACES) -> str | None:
    """`project.version` of the first file that names this project; None without one,
    and the frame then shows the release of the platform alone."""
    for path in places:
        try:
            project = tomllib.loads(path.read_text(encoding="utf-8")).get("project")
        except (OSError, ValueError):
            continue
        if isinstance(project, dict) and project.get("name") == PROJECT:
            version = project.get("version")
            return version if isinstance(version, str) and version else None
    return None


@cache
def own_version() -> str | None:
    return read_version()
