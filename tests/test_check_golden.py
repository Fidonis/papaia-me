"""scripts/check_golden.py: the copies under tests/golden/ match their sources."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).parents[1]


def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_golden", ROOT / "scripts/check_golden.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def checkout(tmp_path: Path) -> Path:
    """An Assist checkout holding exactly the copies of this repository."""
    root = tmp_path / "assist"
    target = root / "tests/golden/personal-settings"
    target.mkdir(parents=True)
    for copy in (ROOT / "tests/golden/assist").glob("*.json"):
        shutil.copyfile(copy, target / copy.name)
    return root


@pytest.mark.concept("3.1")
def test_equal_copies_pass_and_missing_checkouts_are_skipped(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    none = str(tmp_path / "none")
    rc = script().main(["--assist", str(checkout(tmp_path)), "--flow", none, "--core", none])
    assert rc == 0
    assert "flow: no checkout" in capsys.readouterr().out


@pytest.mark.concept("3.1")
def test_a_changed_source_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = checkout(tmp_path)
    (root / "tests/golden/personal-settings/get.json").write_text("{}\n", encoding="utf-8")
    (root / "tests/golden/personal-settings/new.json").write_text("{}\n", encoding="utf-8")
    (root / "tests/golden/personal-settings/summary.json").unlink()
    none = str(tmp_path / "none")
    assert script().main(["--assist", str(root), "--flow", none, "--core", none]) == 1
    err = capsys.readouterr().err
    assert "get.json differs" in err
    assert "new.json missing" in err
    assert "summary.json has no source any more" in err
