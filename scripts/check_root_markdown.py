#!/usr/bin/env python3
"""Only the listed Markdown files may sit at the repository root.

The root carries the product documentation every user reads. Any other
Markdown file there (notes, plans, contributor briefings) does not belong to
the product and fails the build. Markdown below the root (``docs/``) is not
affected.

The check covers what git would version: tracked and new files, without
ignored ones.

Usage: scripts/check_root_markdown.py [--root DIR]
Exit codes: 0 clean, 1 a file that is not allowed, 2 the root cannot be read.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

ALLOWED = frozenset(
    {
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "README.md",
        "SECURITY.md",
        "THIRD_PARTY_LICENSES.md",
        "TRADEMARK.md",
    }
)
_MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})


def root_files(root: Path) -> list[str]:
    """Names of the tracked and new (not ignored) files directly at ``root``."""
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", "."],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return sorted({p for p in out.split("\0") if p and "/" not in p})


def offending(names: Sequence[str]) -> list[str]:
    """Root-level Markdown files that are not on the allow list."""
    return [
        name
        for name in names
        if PurePosixPath(name).suffix.lower() in _MARKDOWN_SUFFIXES and name not in ALLOWED
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (default: this repository)",
    )
    args = parser.parse_args(argv)
    root: Path = args.root
    if not root.is_dir():
        print(f"check-root-markdown: {root} is not a directory", file=sys.stderr)
        return 2
    try:
        names = root_files(root)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", "replace").strip()
        print(f"check-root-markdown: cannot list files in {root}: {detail}", file=sys.stderr)
        return 2

    bad = offending(names)
    if bad:
        for name in bad:
            print(f"{name}: Markdown file not allowed at the repository root")
        print(f"check-root-markdown: allowed at the root: {', '.join(sorted(ALLOWED))}")
        return 1
    print("check-root-markdown: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
