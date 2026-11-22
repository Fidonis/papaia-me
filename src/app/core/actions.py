"""Classification of every writing action of the area (`ui/write-actions.yaml`, MF-10).

Each writing route is either an action with one of the three classes of the
interface spec 3.5 ("umkehrbar", "endgültig", "wirkt auf andere") or listed as
exempt with its reason (sign-in flow, view switches of the frame). The file is
read strictly: unknown keys, classes or duplicates are refused, so the
consistency audit and the route test read the same list.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FILE = Path(__file__).resolve().parents[3] / "ui" / "write-actions.yaml"
FORMAT = "papaia-me.write-actions/1"
CLASSES = ("umkehrbar", "endgültig", "wirkt auf andere")
CONFIRMS = ("muster_3", "muster_4", "muster_5")
METHODS = ("POST", "PUT", "DELETE", "PATCH")
MAX_BYTES = 64 * 1024
_ACTION_KEYS = {"id", "method", "path", "class", "confirm", "undo", "fresh_login"}
_OPTIONAL = {"form_action", "operation"}
_EXEMPT_KEYS = {"method", "path", "reason"}


class ActionsError(ValueError):
    """The classification file is malformed."""


@dataclass(frozen=True)
class Action:
    id: str
    method: str
    path: str
    cls: str
    confirm: str
    undo: bool
    fresh_login: str
    form_action: str | None = None
    operation: str | None = None


@dataclass(frozen=True)
class Exempt:
    method: str
    path: str
    reason: str


@dataclass(frozen=True)
class Actions:
    actions: tuple[Action, ...]
    exempt: tuple[Exempt, ...]

    def for_operation(self, operation: str) -> Action | None:
        return next((a for a in self.actions if a.operation == operation), None)


def _text(where: str, value: object, limit: int = 200) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not value.isprintable():
        raise ActionsError(f"{where}: expected a text of 1 to {limit} characters")
    return value


def _route(where: str, raw: dict[str, Any]) -> tuple[str, str]:
    method = raw.get("method")
    if method not in METHODS:
        raise ActionsError(f"{where}: method must be one of {METHODS}")
    path = _text(f"{where}.path", raw.get("path"))
    if not path.startswith("/"):
        raise ActionsError(f"{where}: path must start with /")
    return str(method), path


def _action(where: str, raw: object) -> Action:
    if not isinstance(raw, dict):
        raise ActionsError(f"{where}: expected a mapping")
    keys = set(raw)
    if missing := _ACTION_KEYS - keys:
        raise ActionsError(f"{where}: missing {sorted(missing)}")
    if unknown := keys - _ACTION_KEYS - _OPTIONAL:
        raise ActionsError(f"{where}: unknown {sorted(unknown)}")
    method, path = _route(where, raw)
    cls, confirm, undo = raw["class"], raw["confirm"], raw["undo"]
    if cls not in CLASSES:
        raise ActionsError(f"{where}: class must be one of {CLASSES}")
    if confirm not in CONFIRMS or not isinstance(undo, bool):
        raise ActionsError(f"{where}: confirm must be one of {CONFIRMS}, undo a boolean")
    # Interface spec 3.5: what is not reversible is confirmed before it is done.
    if (cls == "umkehrbar") != undo or (cls != "umkehrbar" and confirm == "muster_3"):
        raise ActionsError(f"{where}: class {cls} does not fit confirm {confirm}, undo {undo}")
    optional = {k: _text(f"{where}.{k}", raw[k], 64) for k in _OPTIONAL if k in raw}
    return Action(
        id=_text(f"{where}.id", raw["id"], 64),
        method=method,
        path=path,
        cls=cls,
        confirm=confirm,
        undo=undo,
        fresh_login=_text(f"{where}.fresh_login", raw["fresh_login"], 64),
        **optional,
    )


def _exempt(where: str, raw: object) -> Exempt:
    if not isinstance(raw, dict) or set(raw) != _EXEMPT_KEYS:
        raise ActionsError(f"{where}: expected exactly {sorted(_EXEMPT_KEYS)}")
    method, path = _route(where, raw)
    return Exempt(method, path, _text(f"{where}.reason", raw["reason"]))


def parse(data: object) -> Actions:
    if not isinstance(data, dict) or set(data) != {"format", "actions", "exempt"}:
        raise ActionsError("expected exactly format, actions and exempt")
    if data["format"] != FORMAT:
        raise ActionsError(f"format must be {FORMAT}")
    raw_actions, raw_exempt = data["actions"], data["exempt"]
    if not isinstance(raw_actions, list) or not isinstance(raw_exempt, list):
        raise ActionsError("actions and exempt must be lists")
    listed = tuple(_action(f"actions[{i}]", a) for i, a in enumerate(raw_actions))
    exempt = tuple(_exempt(f"exempt[{i}]", e) for i, e in enumerate(raw_exempt))
    ids = [a.id for a in listed]
    if len(set(ids)) != len(ids):
        raise ActionsError("action ids must be unique")
    return Actions(listed, exempt)


def load(path: Path | None = None) -> Actions:
    path = path or FILE
    if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ActionsError(f"{path.name}: not a regular file of at most {MAX_BYTES} bytes")
    try:
        return parse(yaml.safe_load(path.read_text(encoding="utf-8")))
    except yaml.YAMLError as exc:
        raise ActionsError(f"{path.name}: not valid YAML") from exc
