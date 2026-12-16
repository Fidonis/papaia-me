"""The CI job postgres runs the PostgreSQL variants of the prefs store tests
and the backup check on every push (ME-45-A3, ME-46-A1, PLT-38-A1, PLT-38-A3).

The PostgreSQL tests skip without PREFS_TEST_POSTGRES; the job starts a
database container for them with the image of `prefs-db` in docker/me/compose.yaml
(pinned by digest) and fails when a single test of the run is skipped
(`make test-postgres`). The container starts in a step, after the check of the
runner's sign-in to Docker Hub: the runner would pull a service of the job before
the first step. `make backup-check PORT=0` dumps and loads the
database with the declared commands on a port Docker chooses, so parallel
runners on one host do not collide.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
PINNED = re.compile(r"^docker\.io/library/postgres:18\.3@sha256:[0-9a-f]{64}$")


def _workflow() -> dict[Any, Any]:
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    data: dict[Any, Any] = yaml.safe_load(text)
    return data


def _job() -> dict[str, Any]:
    jobs = _workflow()["jobs"]
    assert "postgres" in jobs, "ci.yml has no job `postgres`"
    job: dict[str, Any] = jobs["postgres"]
    return job


def _compose_image() -> str:
    compose = yaml.safe_load((ROOT / "docker/me/compose.yaml").read_text(encoding="utf-8"))
    image: str = compose["services"]["prefs-db"]["image"]
    return image


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in job["steps"])


def _start(job: dict[str, Any]) -> str:
    """The step that starts the database, its continued lines joined."""
    runs = [str(step.get("run", "")) for step in job["steps"]]
    starts = [run for run in runs if "docker run" in run]
    assert len(starts) == 1
    return re.sub(r"\s*\\\n\s*", " ", starts[0])


def test_job_runs_on_every_push() -> None:
    # PyYAML reads the key `on` as True.
    trigger = _workflow()[True]
    assert "push" in trigger
    assert "pull_request" in trigger
    assert "if" not in _job(), "the job must not be limited to some events"


def test_database_is_the_declared_image_pinned_by_digest() -> None:
    job = _job()
    assert "services" not in job, "the runner pulls a service before the first step"
    image = job["env"]["POSTGRES_IMAGE"]
    assert PINNED.fullmatch(image), image
    assert image == _compose_image(), "CI and docker/me/compose.yaml must test the same database"
    assert '"${POSTGRES_IMAGE}"' in _start(job)


def test_database_is_published_on_loopback_only() -> None:
    start = _start(_job())
    assert re.findall(r"(?:--publish|-p)[ =](\S+)", start) == ["127.0.0.1::5432"]
    assert "--env POSTGRES_DB=prefs" in start
    assert "--env POSTGRES_USER=prefs" in start
    # Over TCP: the server that sets up the data directory answers on the socket only.
    assert '--health-cmd "pg_isready -h 127.0.0.1 ' in start
    assert "exit 1" in start, "a database that does not get healthy must fail the step"


def test_job_uses_no_repository_secret() -> None:
    text = json.dumps(_job())
    assert "secrets." not in text
    assert "github.token" not in text
    assert "GITHUB_TOKEN" not in text
    for step in _job()["steps"]:
        assert "token" not in step.get("with", {})


def test_tests_get_the_database_address_and_must_not_skip() -> None:
    job = _job()
    runs = [str(step.get("run", "")) for step in job["steps"]]
    start = next(i for i, run in enumerate(runs) if "docker run" in run)
    tests = next(i for i, run in enumerate(runs) if "make test-postgres" in run)
    assert start < tests
    address = 'echo "PREFS_TEST_POSTGRES=$(docker port prefs-db 5432/tcp)" >> "${GITHUB_ENV}"'
    assert address in runs[start]
    assert '--env POSTGRES_PASSWORD="${PREFS_TEST_POSTGRES_PASSWORD}"' in _start(job)
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    target = makefile.split("\ntest-postgres:", 1)[1].split("\n\n", 1)[0]
    for name in (
        "tests/test_prefs.py",
        "tests/test_prefs_migrations.py",
        "tests/test_prefs_channel_test.py",
    ):
        assert name in target
    assert "scripts/check_junit_skips.py" in target


def test_backup_check_runs_on_a_port_docker_chooses() -> None:
    runs = _runs(_job())
    assert "make backup-check" in runs
    assert "PORT=0" in runs
    assert "PROJECT=ci-prefs-${{ github.run_id }}-${{ github.run_attempt }}" in runs


def test_database_password_is_a_job_local_value() -> None:
    """The database lives only for the job on loopback; its password guards nothing else."""
    password = _job()["env"]["PREFS_TEST_POSTGRES_PASSWORD"]
    assert re.fullmatch(r"[a-z-]{8,40}", password), "a readable, job-local value, not a secret"
