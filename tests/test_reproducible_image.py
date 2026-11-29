"""The image does not depend on the build time (scripts/check_reproducible_build.py).

Two cold builds of one commit must give the same index digest. The byte code
of the installed packages carries a source hash instead of the install time,
every stage that runs `pip` or `useradd` sees `SOURCE_DATE_EPOCH`, and the
build entry points pass the commit time.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from check_reproducible_build import (
    check_dockerfile,
    check_makefile,
    check_release_workflow,
    tracked_dockerfiles,
)

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_reproducible_build.py"
BASE = "FROM python:3.12.16-slim-bookworm@sha256:" + "a" * 64 + "\n"
GOOD = (
    BASE
    + "ARG SOURCE_DATE_EPOCH\n"
    + "RUN useradd --system --uid 10001 me\n"
    + "RUN pip install --require-hashes --no-deps --no-compile -r /srv/requirements.txt \\\n"
    + "    && python -m compileall -q -j 1 --invalidation-mode unchecked-hash \\\n"
    + "       /usr/local/lib/python3.12/site-packages\n"
)


def write(tmp_path: Path, text: str, name: str = "Dockerfile") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_every_tracked_dockerfile_passes() -> None:
    files = tracked_dockerfiles(ROOT)
    assert ROOT / "docker" / "me" / "Dockerfile" in files
    for path in files:
        assert check_dockerfile(path, ROOT) == [], path


def test_make_image_and_the_release_pass_the_commit_time() -> None:
    assert check_makefile(ROOT / "Makefile", ROOT) == []
    assert check_release_workflow(ROOT / ".github" / "workflows" / "release.yml", ROOT) == []


def test_the_script_passes_on_this_repository() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, check=False, cwd=ROOT
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "check-reproducible: ok" in result.stdout


def test_a_good_dockerfile_passes(tmp_path: Path) -> None:
    assert check_dockerfile(write(tmp_path, GOOD), tmp_path) == []


def test_checked_hash_and_the_equals_form_pass(tmp_path: Path) -> None:
    text = GOOD.replace("--invalidation-mode unchecked-hash", "--invalidation-mode=checked-hash")
    assert check_dockerfile(write(tmp_path, text), tmp_path) == []


def test_a_stage_without_pip_or_useradd_needs_no_arg(tmp_path: Path) -> None:
    text = BASE + "RUN echo built > /built\n"
    assert check_dockerfile(write(tmp_path, text), tmp_path) == []


@pytest.mark.parametrize(
    ("text", "line", "words"),
    [
        pytest.param(
            GOOD.replace("--no-compile ", ""),
            4,
            "pip install without --no-compile",
            id="pip-without-no-compile",
        ),
        pytest.param(
            BASE
            + "ARG SOURCE_DATE_EPOCH\n"
            + "RUN pip install --no-compile -r /srv/requirements.txt\n"
            + "RUN python -m compileall -q --invalidation-mode unchecked-hash /srv\n",
            3,
            "not followed by python -m compileall in the same RUN",
            id="no-compile-without-compileall",
        ),
        pytest.param(
            GOOD.replace(" --invalidation-mode unchecked-hash", ""),
            4,
            "compileall without --invalidation-mode unchecked-hash or checked-hash",
            id="compileall-with-timestamps",
        ),
        pytest.param(
            GOOD.replace("unchecked-hash", "timestamp"),
            4,
            "compileall without --invalidation-mode unchecked-hash or checked-hash",
            id="compileall-explicit-timestamp",
        ),
        pytest.param(
            BASE
            + "RUN useradd --system --uid 10001 me\n"
            + "ARG SOURCE_DATE_EPOCH\n"
            + "RUN pip install --no-compile -r r.txt && python -m compileall"
            + " --invalidation-mode unchecked-hash /x\n",
            2,
            "ARG SOURCE_DATE_EPOCH is not declared before the first RUN of the stage",
            id="arg-after-useradd",
        ),
        pytest.param(
            BASE + "RUN pip install --no-compile -r r.txt && python -m compileall"
            " --invalidation-mode unchecked-hash /x\n",
            2,
            "ARG SOURCE_DATE_EPOCH is not declared before the first RUN of the stage",
            id="arg-missing-with-pip",
        ),
        pytest.param(
            "ARG SOURCE_DATE_EPOCH\n" + BASE + "RUN useradd --system me\n",
            3,
            "ARG SOURCE_DATE_EPOCH is not declared before the first RUN of the stage",
            id="global-arg-is-not-seen-in-the-stage",
        ),
        pytest.param(
            GOOD + BASE + "RUN useradd --system other\n",
            8,
            "ARG SOURCE_DATE_EPOCH is not declared before the first RUN of the stage",
            id="second-stage-without-arg",
        ),
        pytest.param(
            BASE + 'ARG SOURCE_DATE_EPOCH\nRUN ["pip", "install", "-r", "r.txt"]\n',
            3,
            "pip install without --no-compile",
            id="exec-form",
        ),
    ],
)
def test_each_violation_names_file_and_line(
    tmp_path: Path, text: str, line: int, words: str
) -> None:
    problems = check_dockerfile(write(tmp_path, text), tmp_path)
    assert any(p.startswith(f"Dockerfile:{line}: ") and words in p for p in problems), problems


def test_the_script_fails_on_a_bad_dockerfile_and_names_it(tmp_path: Path) -> None:
    path = write(tmp_path, GOOD.replace("--no-compile ", ""), "Dockerfile.bad")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--dockerfile", str(path)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert result.returncode == 1
    assert "Dockerfile.bad:4: pip install without --no-compile" in result.stdout


MAKE_GOOD = """\
.PHONY: image
image: ## Build
\tdocker build -f docker/me/Dockerfile --build-arg VERSION=$(VERSION) \\
\t\t--build-arg SOURCE_DATE_EPOCH=$$(git log -1 --format=%ct) -t $(IMAGE) .

.PHONY: other
other:
\techo other
"""


def test_make_image_without_the_commit_time_fails(tmp_path: Path) -> None:
    assert check_makefile(write(tmp_path, MAKE_GOOD, "Makefile"), tmp_path) == []
    bad = MAKE_GOOD.replace(
        " \\\n\t\t--build-arg SOURCE_DATE_EPOCH=$$(git log -1 --format=%ct)", ""
    )
    assert check_makefile(write(tmp_path, bad, "Makefile"), tmp_path) == [
        "Makefile:2: make image does not pass --build-arg SOURCE_DATE_EPOCH"
    ]
    moved = bad.replace("\techo other", "\techo --build-arg SOURCE_DATE_EPOCH=1")
    assert check_makefile(write(tmp_path, moved, "Makefile"), tmp_path) == [
        "Makefile:2: make image does not pass --build-arg SOURCE_DATE_EPOCH"
    ]


WORKFLOW_GOOD = """\
name: Release
on:
  push:
    tags: ["v1.2.3"]
jobs:
  image:
    runs-on: ubuntu-latest
    steps:
      - name: Commit time
        run: echo "SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)" >> "${GITHUB_ENV}"
      - name: Build and push
        uses: docker/build-push-action@0000000000000000000000000000000000000000 # v7
        env:
          SOURCE_DATE_EPOCH: ${{ env.SOURCE_DATE_EPOCH }}
        with:
          push: true
          outputs: type=image,oci-mediatypes=true,rewrite-timestamp=true
          build-args: |
            VERSION=1.2.3
            SOURCE_DATE_EPOCH=${{ env.SOURCE_DATE_EPOCH }}
"""


@pytest.mark.parametrize(
    ("old", "new", "words"),
    [
        pytest.param(
            "            SOURCE_DATE_EPOCH=${{ env.SOURCE_DATE_EPOCH }}\n",
            "",
            "does not pass SOURCE_DATE_EPOCH as build argument",
            id="no-build-arg",
        ),
        pytest.param(
            "        env:\n          SOURCE_DATE_EPOCH: ${{ env.SOURCE_DATE_EPOCH }}\n",
            "",
            "does not set SOURCE_DATE_EPOCH in its environment",
            id="no-env",
        ),
        pytest.param(
            ",rewrite-timestamp=true",
            "",
            "does not export with rewrite-timestamp=true",
            id="no-rewrite-timestamp",
        ),
    ],
)
def test_the_release_without_the_commit_time_fails(
    tmp_path: Path, old: str, new: str, words: str
) -> None:
    good = write(tmp_path, WORKFLOW_GOOD, "release.yml")
    assert check_release_workflow(good, tmp_path) == []
    assert old in WORKFLOW_GOOD
    bad = write(tmp_path, WORKFLOW_GOOD.replace(old, new), "release.yml")
    problems = check_release_workflow(bad, tmp_path)
    assert len(problems) == 1, problems
    assert problems[0].startswith("release.yml:11: step 'Build and push' "), problems
    assert words in problems[0]


def test_a_release_without_a_build_step_fails(tmp_path: Path) -> None:
    text = WORKFLOW_GOOD.split("      - name: Build and push", maxsplit=1)[0]
    problems = check_release_workflow(write(tmp_path, text, "release.yml"), tmp_path)
    assert problems == ["release.yml: no docker/build-push-action step"]
