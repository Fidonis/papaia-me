"""scripts/check_root_markdown.py: only the listed Markdown files sit at the root."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]

ALLOWED = (
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "README.md",
    "SECURITY.md",
    "THIRD_PARTY_LICENSES.md",
    "TRADEMARK.md",
)


def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_root_markdown", ROOT / "scripts/check_root_markdown.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def repository(tmp_path: Path, *files: str) -> Path:
    """A git repository holding the allowed root files plus ``files``."""
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name in (*ALLOWED, *files):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# x\n", encoding="utf-8")
    return root


def test_this_repository_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert script().main(["--root", str(ROOT)]) == 0
    assert "check-root-markdown: ok" in capsys.readouterr().out


def test_the_allowed_files_and_nested_markdown_pass(tmp_path: Path) -> None:
    root = repository(tmp_path, "docs/notes.md", "docs/adr/0001-x.md", "LICENSE")
    assert script().main(["--root", str(root)]) == 0


@pytest.mark.parametrize(
    "extra",
    ["NOTES.md", "HANDBOOK.md", "notes.md", "GUIDE.markdown", "Plan.MD", "CHANGELOG.md.md"],
)
def test_a_seeded_root_markdown_file_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], extra: str
) -> None:
    root = repository(tmp_path, extra)
    assert script().main(["--root", str(root)]) == 1
    out = capsys.readouterr().out
    assert extra in out
    assert "not allowed at the repository root" in out


def test_an_ignored_root_markdown_file_is_out_of_scope(tmp_path: Path) -> None:
    root = repository(tmp_path, "scratch.md")
    (root / ".gitignore").write_text("scratch.md\n", encoding="utf-8")
    assert script().main(["--root", str(root)]) == 0


def test_a_missing_allowed_file_is_not_required(tmp_path: Path) -> None:
    root = repository(tmp_path)
    (root / "TRADEMARK.md").unlink()
    assert script().main(["--root", str(root)]) == 0


def test_a_root_that_is_not_a_repository_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert script().main(["--root", str(tmp_path / "missing")]) == 2
    assert "not a directory" in capsys.readouterr().err
