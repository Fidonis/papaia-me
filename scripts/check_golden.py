"""Compare the copies under tests/golden/ with their sources in the module checkouts.

The answers of Flow and Assist and their declarations are recorded in their own
repositories; this repository replays copies of them (tests/test_golden_modules.py).
This check fails when a copy differs from its source, so a change of shape on
either side is seen. A checkout that is not present is skipped and named.

    python scripts/check_golden.py [--update] [--flow DIR] [--assist DIR] [--core DIR]

Defaults: the sibling checkouts ../papaia-flow, ../papaia-assist and ../papaia,
or the variables PAPAIA_FLOW_DIR, PAPAIA_ASSIST_DIR and PAPAIA_CORE_DIR.
`--update` copies the sources over the copies instead of comparing.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"


@dataclass(frozen=True)
class Source:
    name: str  # option and variable name
    default: str  # sibling checkout
    # (directory or file in the checkout, pattern or None for a file, copy directory)
    parts: tuple[tuple[str, str | None, str], ...]


SOURCES = (
    Source(
        "flow",
        "papaia-flow",
        (
            ("packages/flow-services/tests/golden/personal-settings", "*.json", "flow"),
            ("deploy/papaia-addon/papaia-app.yaml", None, "flow"),
        ),
    ),
    Source("assist", "papaia-assist", (("tests/golden/personal-settings", "*.json", "assist"),)),
    Source(
        "core",
        "papaia",
        (
            ("src/ai/assist/personal-settings.yaml", None, "assist"),
            ("tools/tests/golden/personal-settings/registry.yaml", None, "core"),
        ),
    ),
)


def pairs(source: Source, checkout: Path) -> list[tuple[Path, Path]]:
    """(source file, copy) for every file the copy directory holds of this source."""
    out: list[tuple[Path, Path]] = []
    for rel, pattern, target in source.parts:
        found = checkout / rel
        files = sorted(found.glob(pattern)) if pattern else [found]
        out += [(f, GOLDEN / target / f.name) for f in files if f.is_file()]
    return out


def expected_copies(source: Source) -> set[Path]:
    """The copies already in this repository that belong to `source`."""
    out: set[Path] = set()
    for rel, pattern, target in source.parts:
        directory = GOLDEN / target
        out |= set(directory.glob(pattern)) if pattern else {directory / Path(rel).name}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="copy the sources over the copies")
    for source in SOURCES:
        parser.add_argument(f"--{source.name}", type=Path, default=None, metavar="DIR")
    args = parser.parse_args(argv)
    problems: list[str] = []
    for source in SOURCES:
        given = getattr(args, source.name) or os.environ.get(f"PAPAIA_{source.name.upper()}_DIR")
        checkout = Path(given) if given else ROOT.parent / source.default
        if not checkout.is_dir():
            print(f"check_golden: {source.name}: no checkout at {checkout}, skipped")
            continue
        found = pairs(source, checkout)
        if not found:
            problems.append(f"{source.name}: no recorded answers in {checkout}")
            continue
        for original, copy in found:
            if args.update:
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, copy)
            elif not copy.is_file():
                problems.append(f"{source.name}: {copy.relative_to(ROOT)} missing")
            elif copy.read_bytes() != original.read_bytes():
                problems.append(f"{source.name}: {copy.relative_to(ROOT)} differs from {original}")
        stale = expected_copies(source) - {c for _o, c in found}
        for copy in sorted(stale):
            if args.update:
                copy.unlink()
            else:
                problems.append(f"{source.name}: {copy.relative_to(ROOT)} has no source any more")
        print(f"check_golden: {source.name}: {len(found)} files from {checkout}")
    for problem in problems:
        print(f"check_golden: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
