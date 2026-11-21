"""Commit checks for a revision range (DCO 1.1, Conventional Commits).

* every non-merge commit carries ``Signed-off-by: <author name> <author email>``;
* every subject follows Conventional Commits: ``<type>[(<scope>)][!]: <subject>``,
  lowercase start, no trailing period;
* no commit carries a co-author trailer.

With ``--title`` the title of a pull request is checked against the same
subject rule; it becomes the squash commit on the target branch.

Usage:
    uv run python scripts/check_commits.py BASE..HEAD
    uv run python scripts/check_commits.py --title "<pull request title>"
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Commit:
    sha: str
    author: str
    email: str
    subject: str
    signoffs: tuple[str, ...]
    coauthors: str


def commits(rev_range: str, cwd: Path) -> list[Commit]:
    fmt = (
        "%H%x1f%an%x1f%ae%x1f%s%x1f"
        "%(trailers:key=Signed-off-by,valueonly,separator=%x1e)%x1f"
        "%(trailers:key=Co-authored-by,valueonly)%x1d"
    )
    out = subprocess.run(
        ["git", "log", "--no-merges", f"--format={fmt}", rev_range],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = []
    for raw in out.split("\x1d"):
        entry = raw.strip("\n")
        if not entry:
            continue
        sha, author, email, subject, trailers, coauthors = entry.split("\x1f")
        signoffs = tuple(s.strip() for s in trailers.split("\x1e") if s.strip())
        result.append(Commit(sha, author, email, subject, signoffs, coauthors.strip()))
    return result


def check_dco(commit: Commit) -> str | None:
    expected = f"{commit.author} <{commit.email}>"
    if expected not in commit.signoffs:
        return f"no 'Signed-off-by: {expected}' (git commit -s)"
    return None


MAX_TITLE = 200
SUBJECT = re.compile(
    r"^(feat|fix|docs|refactor|perf|style|test|ci|build|chore|revert)"
    r"(\([a-z0-9-]+\))?!?: [a-z0-9].*[^.]$"
)


def check_subject(commit: Commit) -> str | None:
    if not SUBJECT.fullmatch(commit.subject):
        return f"subject is not a Conventional Commit: {commit.subject!r}"
    return None


def check_title(title: str) -> int:
    if len(title) > MAX_TITLE or not SUBJECT.fullmatch(title):
        print(f"title is not a Conventional Commit: {title[:MAX_TITLE]!r}", file=sys.stderr)
        return 1
    print("check-commits: title passed.")
    return 0


def check_coauthor(commit: Commit) -> str | None:
    return "co-author trailer present" if commit.coauthors else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DCO and Conventional Commits")
    parser.add_argument("rev_range", nargs="?")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--title", help="check this pull request title instead of a range")
    args = parser.parse_args(argv)
    if args.title is not None:
        return check_title(args.title)
    if args.rev_range is None:
        parser.error("a revision range or --title is needed")

    failures = []
    found = commits(args.rev_range, args.repo)
    for commit in found:
        reasons = [check_dco(commit), check_subject(commit), check_coauthor(commit)]
        failures += [f"  {commit.sha[:12]}: {r}" for r in reasons if r]
    if failures:
        print("Commit checks failed:", file=sys.stderr)
        print("\n".join(failures), file=sys.stderr)
        return 1
    print(f"check-commits: {len(found)} commits passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
