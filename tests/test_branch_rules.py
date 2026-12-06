"""The rules of `main` and of the release branches (`.github/branch-rules.yml`).

ME-29-A1 and ME-29-A4: a change reaches `main` or a release branch only through
a pull request or the merge queue, squashed, and only when every job a pull
request runs is green. The repository settings apply the file on the release
day; this test keeps the file equal to the jobs of the workflows.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / ".github" / "branch-rules.yml"
WORKFLOWS = ROOT / ".github" / "workflows"
# Workflows that run for pull requests only to keep labels in order: their jobs read
# the pull request's metadata, never check out its code and judge nothing, so they
# are no required checks.
LABELLING = ("label-issues-on-milestone-merge.yml", "release-drafter.yml")


def _load(path: Path) -> dict[Any, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path.name
    return data


def _triggers(flow: dict[Any, Any]) -> dict[str, Any]:
    # YAML 1.1 reads the key `on` as the boolean true.
    triggers = flow.get("on", flow.get(True))
    assert isinstance(triggers, dict)
    return triggers


def jobs_of_a_pull_request() -> set[str]:
    """The names of the jobs a pull request or the merge queue runs."""
    names: set[str] = set()
    for path in sorted(WORKFLOWS.glob("*.yml")):
        flow = _load(path)
        triggers = _triggers(flow)
        if "pull_request" not in triggers or path.name in LABELLING:
            continue
        assert "merge_group" in triggers, path.name
        for job in flow["jobs"].values():
            cond = str(job.get("if", ""))
            if "workflow_dispatch" in cond or "refs/tags/" in cond:
                continue
            names.add(job["name"])
    return names


@pytest.mark.concept("ME-29-A1", "ME-29-A4")
def test_the_branch_rules_require_every_job_a_pull_request_runs() -> None:
    rules = _load(RULES)
    assert set(rules) == {"branches", "merge", "required_checks"}
    assert rules["branches"] == ["main", "releases/**"]
    assert rules["merge"] == "squash"
    required = rules["required_checks"]
    assert isinstance(required, list)
    assert len(required) == len(set(required))
    assert set(required) == jobs_of_a_pull_request()


def test_the_labelling_workflows_never_check_out_the_change() -> None:
    required = set(_load(RULES)["required_checks"])
    for name in LABELLING:
        flow = _load(WORKFLOWS / name)
        assert "pull_request" in _triggers(flow), name
        for job in flow["jobs"].values():
            assert job["name"] not in required, name
            for step in job.get("steps", []):
                assert not str(step.get("uses", "")).startswith("actions/checkout"), name


def test_the_release_workflow_runs_for_tags_only() -> None:
    # The release job is no required check: it never runs for a pull request.
    release = _triggers(_load(WORKFLOWS / "release.yml"))
    assert set(release) == {"push"}
    assert set(release["push"]) == {"tags"}
