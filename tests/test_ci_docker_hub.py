"""Every job that pulls from Docker Hub first checks the runner's sign-in there.

The hosted runners come signed in to Docker Hub. While Docker Hub refuses that
account, every pull fails, so `.github/scripts/check-docker-hub-sign-in.sh` signs
the job out then, and only then.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github/workflows"
SCRIPT = ".github/scripts/check-docker-hub-sign-in.sh"
# Steps that pull from Docker Hub: hadolint, the database, the base image, the
# scanner, QEMU and BuildKit.
PULLS = re.compile(
    r"docker run|docker build|make (lint|image|image-scan|image-scan-fixture|backup-check)(\s|$)"
    r"|docker/(setup-qemu|setup-buildx|build-push)-action@"
)


def _jobs() -> list[tuple[str, str, dict[str, Any]]]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        jobs = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]
        found += [(path.name, name, job) for name, job in jobs.items()]
    return found


def _text(step: dict[str, Any]) -> str:
    return f"{step.get('uses', '')}\n{step.get('run', '')}"


def test_the_sign_in_is_checked_before_the_first_pull() -> None:
    pulling = set()
    for workflow, name, job in _jobs():
        assert "services" not in job and "container" not in job, (workflow, name)
        steps = [_text(step) for step in job.get("steps", [])]
        pulls = [i for i, text in enumerate(steps) if PULLS.search(text)]
        if not pulls:
            continue
        pulling.add((workflow, name))
        checks = [i for i, text in enumerate(steps) if SCRIPT in text]
        assert checks and checks[0] < pulls[0], (workflow, name)
    assert pulling == {
        ("ci.yml", "lint"),
        ("ci.yml", "postgres"),
        ("ci.yml", "image"),
        ("release.yml", "image"),
    }


@pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("bash"), reason="runs the script with bash"
)
@pytest.mark.parametrize(
    ("answer", "signs_out"),
    [
        ("", False),
        (
            "unexpected status from GET request to https://auth.docker.io/token: 401 Unauthorized",
            True,
        ),
        ("unexpected status from POST request to https://auth.docker.io/token: 429 Too Many", True),
        (
            "unexpected status from GET request to https://auth.docker.io/token: 503 Unavailable",
            False,
        ),
        ("dial tcp: lookup registry-1.docker.io: i/o timeout", False),
    ],
)
def test_only_a_refused_sign_in_is_removed(tmp_path: Path, answer: str, signs_out: bool) -> None:
    stand_ins = {
        "docker": 'echo "$1" >> "$CALLS"\n'
        '[ "$1" = buildx ] || exit 0\n[ -z "$ANSWER" ] || { echo "ERROR: $ANSWER"; exit 1; }\n',
        "timeout": 'shift\nexec "$@"\n',
        "sleep": ":\n",
    }
    for name, body in stand_ins.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    calls = tmp_path / "calls"
    subprocess.run(
        ["bash", str(ROOT / SCRIPT)],
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "ANSWER": answer,
            "CALLS": str(calls),
        },
        check=True,
        capture_output=True,
    )
    assert ("logout" in calls.read_text(encoding="utf-8").splitlines()) is signs_out
