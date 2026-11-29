"""scripts/check_commits.py --title: the title of a pull request follows Conventional Commits."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts/check_commits.py"


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    "title",
    [
        "ci: make ci green and check neighbour recordings by digest",
        "feat(core)!: drop the old registry shape",
    ],
)
def test_a_conventional_title_passes(title: str) -> None:
    result = run("--title", title)
    assert result.returncode == 0, result.stderr
    assert "check-commits: title passed." in result.stdout


@pytest.mark.parametrize(
    "title",
    [
        "Make CI green",
        "ci: Make ci green",
        "ci: make ci green.",
        "update: make ci green",
        "ci: make ci green\nsecond line",
        "",
    ],
)
def test_a_title_that_is_not_conventional_fails(title: str) -> None:
    result = run("--title", title)
    assert result.returncode == 1
    assert "title is not a Conventional Commit" in result.stderr


def test_a_range_or_a_title_is_needed() -> None:
    assert run().returncode == 2
