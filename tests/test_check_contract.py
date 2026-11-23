"""scripts/check_contract.py: one contract generation and one decision record (ME-23-A1, ME-25-A1).

Each case runs the script as a program over a copy of the files it reads (the
script, tests/golden/ and docs/vertragsannahmen.md), so the exit code is the
one `make lint` sees.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
RECORD = "0020-mein-bereich-and-the-preference-store-as-core-profile.md"


@dataclass(frozen=True)
class Run:
    code: int
    out: str
    err: str


def run(repo: Path, *args: str) -> Run:
    done = subprocess.run(
        [sys.executable, str(repo / "scripts/check_contract.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return Run(done.returncode, done.stdout, done.stderr)


def this_repository(tmp_path: Path) -> Path:
    repo = tmp_path / "me"
    (repo / "scripts").mkdir(parents=True)
    (repo / "docs").mkdir()
    shutil.copyfile(ROOT / "scripts/check_contract.py", repo / "scripts/check_contract.py")
    shutil.copyfile(ROOT / "docs/vertragsannahmen.md", repo / "docs/vertragsannahmen.md")
    shutil.copytree(ROOT / "tests/golden", repo / "tests/golden")
    return repo


GIT: tuple[str, ...] = ("git", "-c", "user.name=Test", "-c", "user.email=test@example.org")
GIT += ("-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main")
# The rows of the core's generation table this check reads, in its own form.
TABLE = (
    "#   7  `exposes:`, rendering of `services.json` (ADR 0017, 0018)\n"
    "#   8  `personal_settings:`; `me-web` and `prefs` attachable (ADR 0020)\n"
    "#   9  `connections` attachable, registry client (ADR 0021)\n"
    "current=9\n"
)


def core_checkout(tmp_path: Path, repo: Path, table: str) -> Path:
    """A git checkout standing in for the core, its commit pinned in the copy's PIN."""
    core = tmp_path / "core"
    core.mkdir()
    (core / "ADDON_API").write_text(table, encoding="utf-8")
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "table")):
        subprocess.run([*GIT, "-C", str(core), *args], check=True, capture_output=True)
    head = subprocess.run(
        [*GIT, "-C", str(core), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    pin = repo / "tests/golden/core/PIN"
    old = pin.read_text(encoding="utf-8").split("Fidonis/papaia@", 1)[1][:40]
    pin.write_text(pin.read_text(encoding="utf-8").replace(old, head), encoding="utf-8")
    replace(repo / "docs/vertragsannahmen.md", old[:12], head[:12])
    return core


def replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.concept("ME-23-A1", "ME-25-A1")
def test_this_repository_names_one_generation_and_one_record() -> None:
    result = run(ROOT)
    assert result.code == 0, result.err
    assert "generation 8 and papaia ADR 0020 everywhere" in result.out


@pytest.mark.concept("ME-23-A1")
def test_the_docs_name_the_record_the_generation_and_the_pinned_state() -> None:
    doc = (ROOT / "docs/vertragsannahmen.md").read_text(encoding="utf-8")
    pin = (ROOT / "tests/golden/core/PIN").read_text(encoding="utf-8")
    commit = pin.split("Fidonis/papaia@", 2)[1][:12]
    assert "papaia ADR 0020" in doc and "Vertragsgeneration 8" in doc and commit in doc


@pytest.mark.concept("ME-23-A1")
@pytest.mark.parametrize(
    "old",
    [
        "ADR 0015 des Kerns",
        "Zweig `feat/personal-settings`",
        "`docs/personal-settings-contract.md`",
    ],
)
def test_an_old_reference_to_the_contract_fails_the_run(tmp_path: Path, old: str) -> None:
    repo = this_repository(tmp_path)
    (repo / "docs/adr").mkdir()
    (repo / "docs/adr/0009-probe.md").write_text(f"# Probe\n\nSiehe {old}.\n", encoding="utf-8")
    result = run(repo)
    assert result.code == 1
    assert "docs/adr/0009-probe.md: old reference" in result.err


@pytest.mark.concept("ME-23-A1")
def test_another_record_number_in_the_docs_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    (repo / "README.md").write_text("Contract: papaia ADR 0021.\n", encoding="utf-8")
    result = run(repo)
    assert result.code == 1
    assert "README.md: names papaia ADR 0021, not 0020" in result.err


@pytest.mark.concept("ME-23-A1")
def test_a_record_copy_of_another_number_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    replace(repo / "tests/golden/core" / RECORD, "adr: 0020", "adr: 0021")
    result = run(repo)
    assert result.code == 1
    assert "front matter does not carry the number of the file" in result.err


@pytest.mark.concept("ME-23-A1", "ME-25-A1")
def test_the_cores_table_at_the_pinned_commit_agrees_with_the_record(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    core = core_checkout(tmp_path, repo, TABLE)
    result = run(repo, "--core", str(core))
    assert result.code == 0, result.err
    assert "and the core's ADDON_API" in result.out


@pytest.mark.concept("ME-23-A1")
def test_two_generations_for_the_area_in_the_core_text_fail_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    table = TABLE.replace(
        "current=9", "#  10  `personal_settings:` again; `me-web` attachable (ADR 0026)\ncurrent=10"
    )
    result = run(repo, "--core", str(core_checkout(tmp_path, repo, table)))
    assert result.code == 1
    assert "ADDON_API: 2 generations name personal_settings and me-web" in result.err


@pytest.mark.concept("ME-25-A1")
@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("#   8  `personal_settings:`", "#   7  `personal_settings:`", "the record names 8"),
        ("attachable (ADR 0020)", "attachable (ADR 0021)", "names ['0021'], not 0020"),
    ],
)
def test_a_core_table_naming_another_generation_or_record_fails_the_run(
    tmp_path: Path, old: str, new: str, problem: str
) -> None:
    repo = this_repository(tmp_path)
    table = TABLE.replace("#   7  `exposes:`, rendering of `services.json` (ADR 0017, 0018)\n", "")
    result = run(repo, "--core", str(core_checkout(tmp_path, repo, table.replace(old, new))))
    assert result.code == 1
    assert problem in result.err


@pytest.mark.concept("ME-25-A1")
def test_a_record_naming_another_generation_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    replace(repo / "tests/golden/core" / RECORD, "contract generation 8", "contract generation 9")
    result = run(repo)
    assert result.code == 1
    assert "manifest: personal_settings under [8], not 9" in result.err


@pytest.mark.concept("ME-25-A1")
def test_the_docs_naming_another_generation_fail_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    replace(repo / "docs/vertragsannahmen.md", "Vertragsgeneration 8", "Vertragsgeneration 9")
    result = run(repo)
    assert result.code == 1
    assert "does not name Vertragsgeneration 8" in result.err
    assert "names Vertragsgeneration 9, not 8" in result.err


@pytest.mark.concept("ME-25-A1")
@pytest.mark.parametrize("module", ["flow", "assist"])
def test_a_manifest_naming_another_generation_fails_the_run(tmp_path: Path, module: str) -> None:
    repo = this_repository(tmp_path)
    manifest = repo / "tests/golden" / module / "papaia-app.yaml"
    replace(manifest, "#  8  `personal_settings:`", "#  9  `personal_settings:`")
    result = run(repo)
    assert result.code == 1
    assert "manifest: personal_settings under [9], not 8" in result.err


@pytest.mark.concept("ME-25-A1")
def test_a_manifest_requiring_a_lower_generation_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    replace(repo / "tests/golden/flow/papaia-app.yaml", "addon_api: [14]", "addon_api: [7]")
    result = run(repo)
    assert result.code == 1
    assert "Flow manifest: requires addon_api [7], below 8" in result.err


def test_a_missing_copy_is_a_usage_error(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    (repo / "tests/golden/core/PIN").unlink()
    result = run(repo)
    assert result.code == 2  # noqa: PLR2004
    assert "PIN cannot be read" in result.err
