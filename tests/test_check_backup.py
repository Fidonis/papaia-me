"""scripts/check_backup.py: the backup declaration of the module (ME-46, MF-02, MF-62, BE-14).

`me-web` keeps nothing; the only things saved are the rendered registry in the
configuration folder and the database `prefs-db` of `prefs`, as a logical dump
taken in the database container and loaded back there, after which `prefs`
starts again and brings the schema up to date.
"""

from __future__ import annotations

import copy
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import check_backup as cb
import pytest
import yaml

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts/check_backup.py"


def _copy(tmp_path: Path) -> Path:
    for name in (cb.DECLARATION, cb.COMPOSE):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    return tmp_path


def _declaration() -> dict[str, Any]:
    data = yaml.safe_load((ROOT / cb.DECLARATION).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _write(root: Path, data: dict[str, Any]) -> None:
    (root / cb.DECLARATION).write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_the_declaration_of_this_checkout_passes() -> None:
    assert cb.check(ROOT) == []


def test_script_exits_zero_on_this_checkout() -> None:
    done = subprocess.run(  # noqa: S603 - fixed arguments
        [sys.executable, str(SCRIPT), "--root", str(ROOT)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


# -- ME-46-A2: nothing of me-web except the rendered registry -------------------------


def test_me_web_is_declared_without_state_and_has_no_volume() -> None:
    data = _declaration()
    stateless = {entry["service"] for entry in data["stateless"]}
    assert stateless == {"me-web"}
    compose = yaml.safe_load((ROOT / cb.COMPOSE).read_text(encoding="utf-8"))
    assert "volumes" not in compose["services"]["me-web"] or all(
        str(v).endswith(":ro") for v in compose["services"]["me-web"]["volumes"]
    )


def test_items_are_the_registry_and_the_logical_dump_of_prefs_db() -> None:
    items = {item["name"]: item for item in _declaration()["backup"]["items"]}
    assert set(items) == {"prefs-db", "personal-settings-registry"}
    db = items["prefs-db"]
    assert db["kind"] == "database"
    assert db["service"] == "prefs-db"
    assert db["dump"][0] == "pg_dump"
    assert "--format=custom" in db["dump"]
    assert db["load"][0] == "pg_restore"
    assert "--single-transaction" in db["load"]
    assert db["after_load"] == {"restart": ["prefs"]}
    registry = items["personal-settings-registry"]
    assert registry["kind"] == "config"
    assert registry["path"] == "personal-settings/registry.yaml"
    assert registry["after_restore"] == "render"


def test_a_volume_of_me_web_is_refused(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    compose = yaml.safe_load((root / cb.COMPOSE).read_text(encoding="utf-8"))
    compose["services"]["me-web"]["volumes"].append("me-cache:/cache")
    compose["volumes"]["me-cache"] = None
    (root / cb.COMPOSE).write_text(yaml.safe_dump(compose, sort_keys=False), encoding="utf-8")
    problems = cb.check(root)
    assert any("me-web" in p and "writable" in p for p in problems), problems


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda d: d.pop("stateless"), "stateless"),
        (lambda d: d.__setitem__("extra", 1), "unknown key 'extra'"),
        (lambda d: d["backup"]["items"][0].__setitem__("service", "nope"), "service 'nope'"),
        (lambda d: d["backup"]["items"][0].__setitem__("volume", "nope"), "volume 'nope'"),
        (lambda d: d["backup"]["items"][0]["dump"].append("; rm -rf /"), "shell"),
        (lambda d: d["backup"]["items"][0]["dump"].append("--password=x"), "password"),
        (lambda d: d["backup"]["items"][0].__setitem__("dump", "pg_dump"), "list"),
        (lambda d: d["backup"]["items"][1].__setitem__("path", "../.env"), "path"),
        (lambda d: d["backup"]["items"].append(dict(d["backup"]["items"][1])), "twice"),
        (lambda d: d["volumes"][0].__setitem__("backup", "exclude"), "reason"),
        (lambda d: d["volumes"].clear(), "prefs-db"),
        (lambda d: d["backup"]["items"][0]["after_load"]["restart"].append("x"), "service 'x'"),
    ],
)
def test_malformed_declarations_are_refused(tmp_path: Path, change: Any, expected: str) -> None:
    root = _copy(tmp_path)
    data = copy.deepcopy(_declaration())
    change(data)
    _write(root, data)
    problems = cb.check(root)
    assert any(expected in p for p in problems), problems


def test_a_missing_declaration_is_refused(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / cb.DECLARATION).unlink()
    assert any("cannot read" in p for p in cb.check(root))


# -- ME-46-A3, ME-45-A3: the operations guide names the consequences -----------------


def test_operations_guide_names_state_restart_and_one_instance() -> None:
    text = (ROOT / "docs/betrieb-installation-upgrade-sicherung.md").read_text(encoding="utf-8")
    assert "genau einer Instanz" in text
    assert "Sitzungen überstehen keinen Neustart" in text
    assert "| `me-web` | **keiner.**" in text
    assert "Alle Personen sind abgemeldet. Keine Einstellung geht verloren." in text
    assert "aller** Personen auf diesen Stand zurück" in text
