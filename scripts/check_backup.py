"""The backup declaration docker/me/backup.yaml agrees with docker/me/compose.yaml.

Checked (BE-14, MF-02, MF-62, ME-46-A2):

- only the keys `stateless`, `volumes` and `backup.items`, each with its known
  fields; nothing unknown is passed over;
- every service and volume named exists in the compose file;
- a service declared `stateless` mounts nothing writable;
- every named volume of the compose file is declared, `exclude` only with a
  reason;
- dump and load commands are argument lists without shell syntax and without a
  password on the command line;
- configuration items name a relative path inside the configuration folder.

Usage:
    uv run python scripts/check_backup.py [--root DIR]
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DECLARATION = "docker/me/backup.yaml"
COMPOSE = "docker/me/compose.yaml"
MAX_BYTES = 256 * 1024

_TOP = {"stateless", "volumes", "backup"}
_STATELESS = {"service", "reason"}
_VOLUME = {"name", "backup", "reason"}
_DATABASE = {"name", "kind", "service", "volume", "dump", "load", "after_load"}
_CONFIG = {"name", "kind", "path", "after_restore"}
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
_ARG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./=:-]{0,127}|--[a-z][a-z-]*(=[A-Za-z0-9_./:-]+)?")
_SECRET = re.compile(r"pass|secret|token|key", re.IGNORECASE)


def _load(path: Path) -> Any:
    try:
        if path.stat().st_size > MAX_BYTES:
            return None
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None


def _unknown(where: str, data: dict[str, Any], allowed: set[str]) -> list[str]:
    return [f"{where}: unknown key {key!r}" for key in sorted(set(data) - allowed)]


def _writable_mounts(service: dict[str, Any]) -> list[str]:
    mounts = service.get("volumes") or []
    return [str(m) for m in mounts if not str(m).endswith(":ro")]


def _command(where: str, raw: object) -> list[str]:
    if not isinstance(raw, list) or not raw or not all(isinstance(a, str) for a in raw):
        return [f"{where}: must be a non-empty list of arguments"]
    problems = []
    for arg in raw:
        if not _ARG.fullmatch(arg):
            problems.append(f"{where}: argument {arg!r} looks like shell syntax")
        elif _SECRET.search(arg):
            problems.append(f"{where}: argument {arg!r} would put a password on the command line")
    return problems


def _config_path(where: str, raw: object) -> list[str]:
    if not isinstance(raw, str) or not raw:
        return [f"{where}: path must be a string"]
    path = PurePosixPath(raw)
    if path.is_absolute() or ".." in path.parts or "\\" in raw:
        return [f"{where}: path must stay inside the configuration folder"]
    return []


def _items(items: object, services: dict[str, Any], volumes: set[str]) -> list[str]:
    if not isinstance(items, list) or not items:
        return ["backup.items: must be a non-empty list"]
    problems: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = f"backup.items[{index}]"
        if not isinstance(item, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            problems.append(f"{where}: name must match {_NAME.pattern}")
        elif name in seen:
            problems.append(f"{where}: {name!r} is declared twice")
        else:
            seen.add(name)
        kind = item.get("kind")
        if kind == "database":
            problems += _unknown(where, item, _DATABASE)
            if item.get("service") not in services:
                problems.append(f"{where}: service {item.get('service')!r} not in {COMPOSE}")
            if item.get("volume") not in volumes:
                problems.append(f"{where}: volume {item.get('volume')!r} not in {COMPOSE}")
            problems += _command(f"{where}.dump", item.get("dump"))
            problems += _command(f"{where}.load", item.get("load"))
            after = item.get("after_load")
            restart = after.get("restart") if isinstance(after, dict) else None
            if not isinstance(after, dict) or set(after) != {"restart"}:
                problems.append(f"{where}.after_load: must be {{restart: [<service>]}}")
            elif not isinstance(restart, list) or not restart:
                problems.append(f"{where}.after_load.restart: must be a non-empty list")
            else:
                problems += [
                    f"{where}.after_load: service {s!r} not in {COMPOSE}"
                    for s in restart
                    if s not in services
                ]
        elif kind == "config":
            problems += _unknown(where, item, _CONFIG)
            problems += _config_path(where, item.get("path"))
            if item.get("after_restore") not in ("render", "keep"):
                problems.append(f"{where}: after_restore must be 'render' or 'keep'")
        else:
            problems.append(f"{where}: kind must be 'database' or 'config'")
    return problems


def check(root: Path) -> list[str]:
    """Every problem of the declaration, empty when it agrees with the compose file."""
    data, compose = _load(root / DECLARATION), _load(root / COMPOSE)
    if not isinstance(data, dict):
        return [f"{DECLARATION}: cannot read a YAML mapping"]
    if not isinstance(compose, dict) or not isinstance(compose.get("services"), dict):
        return [f"{COMPOSE}: cannot read the services"]
    services: dict[str, Any] = compose["services"]
    volumes = set(compose.get("volumes") or {})
    problems = _unknown(DECLARATION, data, _TOP)
    problems += [f"{DECLARATION}: key {key!r} is missing" for key in sorted(_TOP - set(data))]

    stateless = data.get("stateless")
    if not isinstance(stateless, list) or not stateless:
        problems.append("stateless: must name the services without state")
        stateless = []
    for index, entry in enumerate(stateless):
        where = f"stateless[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        problems += _unknown(where, entry, _STATELESS)
        service = entry.get("service")
        if service not in services:
            problems.append(f"{where}: service {service!r} not in {COMPOSE}")
        elif _writable_mounts(services[service]):
            problems.append(f"{where}: {service} mounts something writable")
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            problems.append(f"{where}: needs a reason")

    declared: set[str] = set()
    for index, volume in enumerate(data.get("volumes") or []):
        where = f"volumes[{index}]"
        if not isinstance(volume, dict):
            problems.append(f"{where}: must be a mapping")
            continue
        problems += _unknown(where, volume, _VOLUME)
        name = volume.get("name")
        if name not in volumes:
            problems.append(f"{where}: volume {name!r} not in {COMPOSE}")
        declared.add(str(name))
        if volume.get("backup") not in ("include", "exclude"):
            problems.append(f"{where}: backup must be 'include' or 'exclude'")
        elif volume["backup"] == "exclude" and not str(volume.get("reason") or "").strip():
            problems.append(f"{where}: exclude needs a reason")
    problems += [
        f"volumes: {name} of {COMPOSE} is not declared" for name in sorted(volumes - declared)
    ]

    backup = data.get("backup")
    if not isinstance(backup, dict):
        problems.append("backup: must be a mapping with items")
        return problems
    problems += _unknown("backup", backup, {"items"})
    return problems + _items(backup.get("items"), services, volumes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    problems = check(args.root)
    for problem in problems:
        print(f"check-backup: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
