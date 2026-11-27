"""The CI job postgres runs the PostgreSQL variants of the prefs store tests
and the backup check on every push (ME-45-A3, ME-46-A1, PLT-38-A1, PLT-38-A3).

The PostgreSQL tests skip without PREFS_TEST_POSTGRES; the job gives them a
database service container with the image of `prefs-db` in docker/me/compose.yaml
(pinned by digest) and fails when a single test of the run is skipped
(`make test-postgres`). `make backup-check PORT=0` dumps and loads the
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


def test_job_runs_on_every_push() -> None:
    # PyYAML reads the key `on` as True.
    trigger = _workflow()[True]
    assert "push" in trigger
    assert "pull_request" in trigger
    assert "if" not in _job(), "the job must not be limited to some events"


def test_service_is_the_declared_database_image_pinned_by_digest() -> None:
    services = _job()["services"]
    assert list(services) == ["prefs-db"]
    image = services["prefs-db"]["image"]
    assert PINNED.fullmatch(image), image
    assert image == _compose_image(), "CI and docker/me/compose.yaml must test the same database"


def test_service_is_published_on_loopback_only() -> None:
    service = _job()["services"]["prefs-db"]
    assert service["ports"] == ["127.0.0.1::5432"]
    assert "--health-cmd" in service["options"]
    assert service["env"]["POSTGRES_DB"] == "prefs"
    assert service["env"]["POSTGRES_USER"] == "prefs"


def test_job_uses_no_repository_secret() -> None:
    text = json.dumps(_job())
    assert "secrets." not in text
    assert "github.token" not in text
    assert "GITHUB_TOKEN" not in text
    for step in _job()["steps"]:
        assert "token" not in step.get("with", {})


def test_tests_get_the_service_address_and_must_not_skip() -> None:
    job = _job()
    step = next(s for s in job["steps"] if "make test-postgres" in str(s.get("run", "")))
    env = step["env"]
    assert env["PREFS_TEST_POSTGRES"] == "127.0.0.1:${{ job.services.prefs-db.ports['5432'] }}"
    password = job["services"]["prefs-db"]["env"]["POSTGRES_PASSWORD"]
    assert env["PREFS_TEST_POSTGRES_PASSWORD"] == password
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
    """The service lives only for the job on loopback; its password guards nothing else."""
    password = _job()["services"]["prefs-db"]["env"]["POSTGRES_PASSWORD"]
    assert re.fullmatch(r"[a-z-]{8,40}", password), "a readable, job-local value, not a secret"
