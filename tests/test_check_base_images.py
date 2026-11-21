"""scripts/check_base_images.py: base images are pinned by digest and listed with their license."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/check_base_images.py"
DIGEST = "sha256:" + "a" * 64
LICENSES = """# Third-party licenses

## Container images

| Image | Version | License | Reason |
| --- | --- | --- | --- |
| `python` | 3.12.12-slim-bookworm | PSF-2.0 | Runtime |
| `node` | 20.19.5-slim | MIT | Asset build only |
"""


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def dockerfile(tmp_path: Path, text: str) -> tuple[str, str]:
    (tmp_path / "Dockerfile").write_text(text, encoding="utf-8")
    (tmp_path / "LICENSES.md").write_text(LICENSES, encoding="utf-8")
    return str(tmp_path / "LICENSES.md"), str(tmp_path / "Dockerfile")


def test_the_dockerfiles_of_this_repository_pass() -> None:
    result = run()
    assert result.returncode == 0, result.stderr
    assert "check-base-images:" in result.stdout


def test_pinned_and_listed_images_pass(tmp_path: Path) -> None:
    licenses, path = dockerfile(
        tmp_path,
        f"FROM node:20.19.5-slim@{DIGEST} AS build\n"
        f"FROM --platform=linux/amd64 docker.io/library/python:3.12.12-slim-bookworm@{DIGEST}\n"
        "COPY --from=build /out /out\n"
        "FROM build AS again\n"
        "FROM scratch\n",
    )
    result = run("--licenses", licenses, path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("FROM node:20.19.5-slim\n", "not pinned by version and digest"),
        ("FROM node:latest@" + DIGEST + "\n", "not pinned by version and digest"),
        ("from node@" + DIGEST + "\n", "not pinned by version and digest"),
        ("FROM ruby:3.4-slim@" + DIGEST + "\n", "not listed"),
        ("FROM ${BASE}\n", "not pinned by version and digest"),
    ],
)
def test_an_unpinned_or_unlisted_image_fails(tmp_path: Path, line: str, reason: str) -> None:
    licenses, path = dockerfile(tmp_path, line)
    result = run("--licenses", licenses, path)
    assert result.returncode == 1
    assert f"{path}:1:" in result.stderr
    assert reason in result.stderr
