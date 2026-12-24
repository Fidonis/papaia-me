"""The CI job design runs the vendored kit and needs no repository secret."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _design_job() -> dict[str, Any]:
    ci = ROOT / ".github" / "workflows" / "ci.yml"
    workflow = yaml.safe_load(ci.read_text(encoding="utf-8"))
    job: dict[str, Any] = workflow["jobs"]["design"]
    return job


def test_design_job_uses_no_secret() -> None:
    job = _design_job()
    text = json.dumps(job)
    assert "secrets." not in text
    assert "github.token" not in text
    assert "GITHUB_TOKEN" not in text
    for step in job["steps"]:
        with_ = step.get("with", {})
        assert "token" not in with_
        assert "repository" not in with_, "the job checks out no other repository"


def test_design_job_runs_the_vendored_kit() -> None:
    runs = "\n".join(step.get("run", "") for step in _design_job()["steps"])
    assert "scripts/design-tools.sh" in runs
    assert "scripts/design-check.sh" in runs
    for script in ("design-tools.sh", "design-check.sh"):
        text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
        assert "git clone" not in text
        assert "papaia-kit.git" not in text
    check = (ROOT / "scripts" / "design-check.sh").read_text(encoding="utf-8")
    assert "scripts/design/memory-walk.mjs" in check
    tools = (ROOT / "scripts" / "design-tools.sh").read_text(encoding="utf-8")
    assert "kit.lock" in tools
    assert "npm ci" in tools
