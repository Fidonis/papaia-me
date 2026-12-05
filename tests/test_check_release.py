"""scripts/check_release.py and the release workflow: one version, published only for tags."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import check_release as cr
import pytest
import yaml

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/check_release.py"
RELEASE = ROOT / ".github/workflows/release.yml"
CI = ROOT / ".github/workflows/ci.yml"
PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")

CHANGELOG_RELEASED = """# Changelog

## [Unreleased]

## [0.2.0] - 2026-12-01

### Added

- Sign-in.
"""


def copy_repo(tmp_path: Path) -> Path:
    """The files the check reads, copied from this checkout."""
    for name in cr.FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return tmp_path


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


# --- one version everywhere ---------------------------------------------------


def test_this_checkout_names_one_version() -> None:
    assert cr.check(ROOT, tag=None) == []
    assert cr.project_version(ROOT) == "0.2.0"


def test_the_command_passes_without_a_tag() -> None:
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_command_prints_the_version() -> None:
    result = run("--print-version")
    assert result.returncode == 0
    assert result.stdout == "0.2.0\n"


def test_a_compose_image_with_another_version_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    compose = root / "docker/me/compose.yaml"
    compose.write_text(compose.read_text().replace("papaia-me:0.2.0", "papaia-me:0.0.9"))
    assert any("compose" in e for e in cr.check(root, tag=None))


def test_a_compose_build_argument_with_another_version_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    compose = root / "docker/me/compose.yaml"
    compose.write_text(compose.read_text().replace('VERSION: "0.2.0"', 'VERSION: "0.0.9"'))
    assert any("build argument" in e for e in cr.check(root, tag=None))


@pytest.mark.parametrize("image", ["papaia-me:latest", "papaia-me:main", "papaia-me"])
def test_a_floating_compose_image_fails(tmp_path: Path, image: str) -> None:
    root = copy_repo(tmp_path)
    compose = root / "docker/me/compose.yaml"
    compose.write_text(compose.read_text().replace("papaia-me:0.2.0", image))
    assert any("compose" in e for e in cr.check(root, tag=None))


def test_a_dockerfile_without_the_version_label_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    dockerfile = root / "docker/me/Dockerfile"
    text = dockerfile.read_text()
    dockerfile.write_text(
        "\n".join(line for line in text.splitlines() if "image.version" not in line) + "\n"
    )
    assert any("org.opencontainers.image.version" in e for e in cr.check(root, tag=None))


def test_a_makefile_with_a_fixed_image_version_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    makefile = root / "Makefile"
    makefile.write_text(makefile.read_text().replace("papaia-me:$(VERSION)", "papaia-me:0.1.0", 1))
    assert any("Makefile" in e for e in cr.check(root, tag=None))


@pytest.mark.parametrize("version", ["0.1", "01.1.0", "0.1.0-rc1", "latest", ""])
def test_a_project_version_that_is_not_x_y_z_fails(tmp_path: Path, version: str) -> None:
    root = copy_repo(tmp_path)
    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text().replace('version = "0.2.0"', f'version = "{version}"', 1)
    )
    assert any("version" in e for e in cr.check(root, tag=None))


# --- a tag ------------------------------------------------------------------------


def test_a_tag_with_its_changelog_section_passes(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_RELEASED)
    assert cr.check(root, tag="v0.2.0") == []


def test_a_tag_of_another_version_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_RELEASED)
    assert any("tag" in e for e in cr.check(root, tag="v0.0.9"))


@pytest.mark.parametrize("tag", ["0.1.0", "v0.1", "v0.1.0-rc1", "v0.1.0\n", "release-0.1.0"])
def test_a_malformed_tag_fails(tmp_path: Path, tag: str) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_RELEASED)
    assert any("tag" in e for e in cr.check(root, tag=tag))


CHANGELOG_UNRELEASED = "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Sign-in.\n"


def test_a_tag_without_a_changelog_section_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_UNRELEASED)
    errors = cr.check(root, tag="v0.2.0")
    assert any("CHANGELOG" in e for e in errors)


def test_an_empty_changelog_section_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [0.2.0] - 2026-12-01\n\n## [0.0.9]\n")
    assert any("CHANGELOG" in e for e in cr.check(root, tag="v0.2.0"))


def test_a_changelog_section_without_a_date_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_RELEASED.replace(" - 2026-12-01", ""))
    assert any("CHANGELOG" in e for e in cr.check(root, tag="v0.2.0"))


def test_a_tag_without_the_license_list_fails(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_RELEASED)
    (root / "THIRD_PARTY_LICENSES.md").write_text("# Third-party licenses\n")
    assert any("THIRD_PARTY_LICENSES" in e for e in cr.check(root, tag="v0.2.0"))


def test_the_command_fails_for_a_tag_without_changelog_section(tmp_path: Path) -> None:
    root = copy_repo(tmp_path)
    (root / "CHANGELOG.md").write_text(CHANGELOG_UNRELEASED)
    result = run("--tag", "v0.2.0", "--root", str(root))
    assert result.returncode == 1
    assert "CHANGELOG" in result.stderr


# --- the release workflow -------------------------------------------------------


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text())
    return data


def triggers(workflow: dict[str, Any]) -> Any:
    # PyYAML reads the bare key `on` as the boolean True.
    keys: dict[Any, Any] = workflow
    return keys.get("on", keys.get(True))


def steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


def runs(workflow: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in steps(workflow))


def test_the_release_runs_only_for_version_tags() -> None:
    assert triggers(load(RELEASE)) == {"push": {"tags": ["v[0-9]+.[0-9]+.[0-9]+"]}}


def test_every_release_job_is_guarded_by_the_tag_ref() -> None:
    for name, job in load(RELEASE)["jobs"].items():
        assert "startsWith(github.ref, 'refs/tags/v')" in str(job.get("if", "")), name


def test_the_release_holds_the_least_permissions() -> None:
    workflow = load(RELEASE)
    assert workflow["permissions"] == {"contents": "read"}
    for job in workflow["jobs"].values():
        assert set(job.get("permissions", {})) <= {"contents", "packages"}
        assert "id-token" not in job.get("permissions", {})


@pytest.mark.parametrize("path", [RELEASE, CI])
def test_every_action_is_pinned_by_commit(path: Path) -> None:
    for step in steps(load(path)):
        if "uses" in step:
            assert PINNED.match(step["uses"]), step["uses"]


def test_the_release_checks_the_tag_before_it_builds() -> None:
    order = [str(step.get("run", "")) + str(step.get("uses", "")) for step in steps(load(RELEASE))]
    check = next(i for i, s in enumerate(order) if "scripts/check_release.py --tag" in s)
    build = next(i for i, s in enumerate(order) if "build-push-action" in s)
    assert check < build


def test_the_release_builds_both_architectures_with_sbom() -> None:
    build = next(s for s in steps(load(RELEASE)) if "build-push-action" in s.get("uses", ""))
    options = build["with"]
    assert set(options["platforms"].split(",")) == {"linux/amd64", "linux/arm64"}
    assert options["sbom"] is True
    assert options["push"] is True
    assert options["file"] == "docker/me/Dockerfile"
    assert "VERSION=" in options["build-args"]


def test_the_release_signs_and_verifies_by_digest() -> None:
    workflow = load(RELEASE)
    commands = runs(workflow)
    assert re.search(r"cosign sign --yes --key env://COSIGN_PRIVATE_KEY \S+@\$\{?DIGEST", commands)
    assert re.search(r"cosign verify --key \S+ \S+@\$\{?DIGEST", commands)
    assert "scripts/verify_signature.py" in commands
    installer = next(s for s in steps(workflow) if "cosign-installer" in s.get("uses", ""))
    # The core reads the signature format of cosign 2 (tag sha256-<hex>.sig).
    assert installer["with"]["cosign-release"] == "v2.4.1"


def test_the_signatures_go_to_the_repository_the_core_reads() -> None:
    env: dict[str, Any] = {}
    for job in load(RELEASE)["jobs"].values():
        env |= job.get("env", {})
    assert env["COSIGN_REPOSITORY"] == "ghcr.io/fidonis/papaia-signatures"
    assert env["IMAGE"] == "ghcr.io/fidonis/papaia-me"


def test_no_secret_reaches_a_command_line() -> None:
    assert "secrets." not in runs(load(RELEASE))


def test_ci_never_publishes() -> None:
    workflow = load(CI)
    text = CI.read_text()
    assert "packages: write" not in text
    assert "docker push" not in text
    assert "cosign" not in text
    for step in steps(workflow):
        assert "login-action" not in step.get("uses", "")
        assert step.get("with", {}).get("push") is not True
