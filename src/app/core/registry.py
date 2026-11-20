"""The registry of personal settings, read-only (concept 3.1).

The core's render step writes `$PAPAIA_CONFIG_DIR/personal-settings/registry.yaml`
from the checked `personal_settings:` sections of all active modules. The area
checks every section again before it builds a form from it: a section is
foreign content. A module whose section fails is left out and named; nothing is
guessed. A field of an unknown type, or a module of an unknown contract
generation, is kept but shown read-only.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from app.core.pattern import pattern_ways
from app.core.text import HINT_MAX, TITLE_MAX, TextError, localized

log = logging.getLogger(__name__)

# Contract window of the area: [min..current] like ADDON_API (concept 3.8).
API_MIN = 1
API_CURRENT = 1

FIELD_TYPES = (
    "boolean",
    "choice",
    "multi_choice",
    "ordered_multi_choice",
    "integer",
    "text",
    "time_range",
    "date",
    "person",
)
OPTION_TYPES = {"choice", "multi_choice", "ordered_multi_choice"}
DATA_CLASSES = ("public", "internal", "confidential", "personal", "special")
ERASURE = ("none", "self", "request")
OPERATIONS = ("create", "end", "renew")

NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MODULE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# The same rules as the core's render step: a service is a DNS label, a path has no
# `~` and no segment that starts with a dot.
SERVICE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
PATH = re.compile(r"^(/[A-Za-z0-9_-][A-Za-z0-9._-]*)+$")
AUDIENCE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
# Contract 1.1: an option value is a string of this grammar, an integer JSON keeps
# exactly, or a boolean. The form works with the string token of a value; `wire`
# of the field names the JSON type to write back.
STRING_OPTION = re.compile(r"^[a-z0-9/][a-z0-9_./-]{0,254}$")
OPTION_VALUE = re.compile(r"^(?:[a-z0-9/][a-z0-9_./-]{0,254}|-?[0-9]{1,16}|true|false)$")
INT_LIMIT = 2**53 - 1

MAX_OPTIONS = 64
MAX_GROUPS = 50
# As many settings as the core renders in one group.
MAX_FIELDS = 64
TEXT_LENGTH_MAX = 2000
PATTERN_MAX = 200
MAX_DAYS_MAX = 3660


class DeclarationError(ValueError):
    pass


@dataclass(frozen=True)
class Option:
    value: str
    title: dict[str, str]


@dataclass(frozen=True)
class Field:
    key: str
    type: str
    title: dict[str, str]
    hint: dict[str, str] = field(default_factory=dict)
    default: Any = None
    has_default: bool = False
    # None means "the module names the options when it is read" (`options: runtime`).
    options: tuple[Option, ...] | None = None
    runtime_options: bool = False
    min: int | None = None
    max: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    max_days: int | None = None
    supported: bool = True
    # JSON type the module uses for option values: "str", or "int"/"bool" when its
    # runtime answer names them so; the form always works with strings.
    wire: str = "str"
    # A boolean the module narrowed to some of true/false (runtime.options).
    bools: tuple[bool, ...] | None = None


@dataclass(frozen=True)
class Group:
    id: str
    title: dict[str, str]
    description: dict[str, str]
    data_class: str
    sensitive: bool
    collection: bool
    fields: tuple[Field, ...]
    operations: tuple[str, ...] = ()
    supported: bool = True

    @property
    def writable(self) -> bool:
        return self.supported and all(f.supported for f in self.fields)


@dataclass(frozen=True)
class Endpoint:
    service: str
    base_path: str
    audience: str
    port: int | None = None
    scheme: str = "http"


@dataclass(frozen=True)
class DataLinks:
    summary: str | None
    export: str | None
    erasure: str


@dataclass(frozen=True)
class Module:
    api: int
    module: str
    title: dict[str, str]
    endpoint: Endpoint
    data: DataLinks
    groups: tuple[Group, ...]

    @property
    def supported(self) -> bool:
        return API_MIN <= self.api <= API_CURRENT

    def group(self, gid: str) -> Group | None:
        return next((g for g in self.groups if g.id == gid), None)


@dataclass(frozen=True)
class NotConnected:
    id: str
    title: dict[str, str]
    hint: dict[str, str]


@dataclass(frozen=True)
class Registry:
    modules: tuple[Module, ...] = ()
    not_connected: tuple[NotConnected, ...] = ()
    rejected: tuple[str, ...] = ()

    def module(self, name: str) -> Module | None:
        return next((m for m in self.modules if m.module == name), None)


# -- parsing -------------------------------------------------------------------------


def _text(raw: object, limit: int, where: str, *, required: bool = True) -> dict[str, str]:
    try:
        return localized(raw, limit, required=required)
    except TextError as exc:
        raise DeclarationError(f"{where}: {exc}") from exc


def _int(raw: object, where: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise DeclarationError(f"{where} must be an integer")
    return raw


def option_token(value: object) -> tuple[str, str] | None:
    """(form token, JSON type) of an option value, or None when it is none."""
    if isinstance(value, bool):
        return ("true" if value else "false"), "bool"
    if isinstance(value, int):
        return (str(value), "int") if -INT_LIMIT <= value <= INT_LIMIT else None
    if isinstance(value, str) and STRING_OPTION.match(value):
        return value, "str"
    return None


def _options(raw: object, where: str) -> tuple[tuple[Option, ...], str]:
    """The declared options as tokens, and the one JSON type they share."""
    if not isinstance(raw, list) or not raw or len(raw) > MAX_OPTIONS:
        raise DeclarationError(f"{where}: options must be a non-empty list")
    out: list[Option] = []
    wires: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise DeclarationError(f"{where}: option must be a mapping")
        found = option_token(item.get("value"))
        if found is None:
            raise DeclarationError(f"{where}: option value must be plain")
        value, wire = found
        wires.add(wire)
        out.append(Option(value, _text(item.get("title"), TITLE_MAX, f"{where}.{value}")))
    if len({o.value for o in out}) != len(out):
        raise DeclarationError(f"{where}: duplicate option values")
    if len(wires) != 1:
        raise DeclarationError(f"{where}: option values of mixed types")
    return tuple(out), wires.pop()


def _typed_default(f: Field, default: object, where: str) -> object:
    """A declared default of an option field as tokens, in the options' type."""

    def one(value: object) -> str:
        found = option_token(value)
        if found is None or found[1] != f.wire:
            raise DeclarationError(f"{where}: default does not fit the declaration")
        return found[0]

    if f.type == "choice":
        return one(default)
    if not isinstance(default, list):
        raise DeclarationError(f"{where}: default does not fit the declaration")
    return [one(v) for v in default]


def parse_field(raw: object, where: str) -> Field:
    if not isinstance(raw, Mapping):
        raise DeclarationError(f"{where}: field must be a mapping")
    key = raw.get("key")
    if not isinstance(key, str) or not NAME.match(key):
        raise DeclarationError(f"{where}: key does not match {NAME.pattern}")
    where = f"{where}.{key}"
    ftype = raw.get("type")
    title = _text(raw.get("title"), TITLE_MAX, f"{where}.title")
    hint = _text(raw.get("hint"), HINT_MAX, f"{where}.hint", required=False)
    if ftype not in FIELD_TYPES:
        # Unknown type: kept for display, never written (concept 3.4, 3.8).
        return Field(key=key, type=str(ftype)[:40], title=title, hint=hint, supported=False)
    f = Field(key=key, type=str(ftype), title=title, hint=hint)
    if ftype in OPTION_TYPES:
        opts = raw.get("options")
        if opts == "runtime":
            f = replace(f, runtime_options=True)
        else:
            options, wire = _options(opts, where)
            f = replace(f, options=options, wire=wire)
    if ftype == "integer":
        lo, hi = _int(raw.get("min"), f"{where}.min"), _int(raw.get("max"), f"{where}.max")
        if lo is not None and hi is not None and lo > hi:
            raise DeclarationError(f"{where}: min greater than max")
        f = replace(f, min=lo, max=hi)
    if ftype == "text":
        length = _int(raw.get("max_length"), f"{where}.max_length") or 200
        if not 1 <= length <= TEXT_LENGTH_MAX:
            raise DeclarationError(f"{where}: max_length out of 1..{TEXT_LENGTH_MAX}")
        pattern = raw.get("pattern")
        if pattern is not None:
            if not isinstance(pattern, str) or len(pattern) > PATTERN_MAX:
                raise DeclarationError(f"{where}: pattern too long")
            try:
                pattern_ways(pattern, length)
            except ValueError as exc:
                raise DeclarationError(
                    f"{where}: pattern outside the safe pattern language: it {exc}"
                ) from exc
        f = replace(f, max_length=length, pattern=pattern)
    if ftype == "date":
        days = _int(raw.get("max_days"), f"{where}.max_days")
        if days is not None and not 0 <= days <= MAX_DAYS_MAX:
            raise DeclarationError(f"{where}: max_days out of range")
        f = replace(f, max_days=days)
    if "default" in raw:
        f = _with_default(f, raw["default"], where)
    return f


def _with_default(f: Field, default: object, where: str) -> Field:
    """`f` with its declared default, which must be a value the declaration itself
    allows; dates are checked without a window because "today" moves."""
    # Imported here: the value checks build on the types of this module.
    from app.core.fields import validate  # noqa: PLC0415

    ftype = f.type
    probe = replace(f, max_days=None)
    if f.runtime_options:
        # The options are named only at runtime; the default must at least be plain.
        listed = default if isinstance(default, list) else [default]
        tokens = [option_token(v) for v in listed]
        probe = replace(probe, options=tuple(Option(t[0], {}) for t in tokens if t is not None))
        if default is not None and None not in tokens:
            f = replace(f, wire=next((t[1] for t in tokens if t is not None), "str"))
            probe = replace(probe, wire=f.wire)
            default = [t[0] for t in tokens if t is not None]
            if ftype == "choice":
                default = default[0]
    elif ftype in OPTION_TYPES and default is not None:
        default = _typed_default(f, default, where)
    if default is not None and validate(probe, default, dt.date(2000, 1, 1)) is not None:
        raise DeclarationError(f"{where}: default does not fit the declaration")
    return replace(f, default=default, has_default=True)


def parse_group(raw: object, where: str, supported: bool) -> Group:
    if not isinstance(raw, Mapping):
        raise DeclarationError(f"{where}: group must be a mapping")
    gid = raw.get("id")
    if not isinstance(gid, str) or not NAME.match(gid):
        raise DeclarationError(f"{where}: id does not match {NAME.pattern}")
    where = f"{where}.{gid}"
    data_class = raw.get("data_class", "personal")
    if data_class not in DATA_CLASSES:
        raise DeclarationError(f"{where}: unknown data_class")
    sensitive = raw.get("sensitive", False)
    if not isinstance(sensitive, bool):
        raise DeclarationError(f"{where}: sensitive must be true or false")
    collection = raw.get("kind", "settings") == "collection"
    if raw.get("kind", "settings") not in ("settings", "collection"):
        raise DeclarationError(f"{where}: unknown kind")
    operations: tuple[str, ...] = ()
    if collection:
        item = raw.get("item")
        if not isinstance(item, Mapping):
            raise DeclarationError(f"{where}: collection needs item")
        raw_fields = item.get("fields")
        # Contract 1: the operations belong to the group, not to the item.
        ops = raw.get("operations")
        if not isinstance(ops, list) or not ops or any(o not in OPERATIONS for o in ops):
            raise DeclarationError(f"{where}: operations must be among {OPERATIONS}")
        operations = tuple(dict.fromkeys(ops))
    else:
        raw_fields = raw.get("settings")
    if not isinstance(raw_fields, list) or not raw_fields or len(raw_fields) > MAX_FIELDS:
        raise DeclarationError(f"{where}: needs 1..{MAX_FIELDS} fields")
    fields = tuple(parse_field(rf, where) for rf in raw_fields)
    if len({f.key for f in fields}) != len(fields):
        raise DeclarationError(f"{where}: duplicate keys")
    return Group(
        id=gid,
        title=_text(raw.get("title"), TITLE_MAX, f"{where}.title"),
        description=_text(raw.get("description"), HINT_MAX, f"{where}.description", required=False),
        data_class=str(data_class),
        sensitive=sensitive,
        collection=collection,
        fields=fields,
        operations=operations,
        supported=supported,
    )


def _path(raw: object, where: str, *, required: bool = True) -> str | None:
    if raw is None and not required:
        return None
    if not isinstance(raw, str) or not PATH.match(raw) or "/../" in raw + "/" or "/./" in raw:
        raise DeclarationError(f"{where}: must be an absolute path on the module's service")
    if any(part in (".", "..") for part in raw.split("/")):
        raise DeclarationError(f"{where}: dot segments are not allowed")
    return raw


def parse_module(raw: object) -> Module:
    if not isinstance(raw, Mapping):
        raise DeclarationError("section must be a mapping")
    if "personal_settings" in raw and isinstance(raw["personal_settings"], Mapping):
        raw = raw["personal_settings"]
    api = _int(raw.get("api"), "api")
    if api is None:
        raise DeclarationError("api missing")
    name = raw.get("module")
    if not isinstance(name, str) or not MODULE.match(name):
        raise DeclarationError("module name does not match the name rule")
    ep = raw.get("endpoint")
    if not isinstance(ep, Mapping):
        raise DeclarationError(f"{name}: endpoint missing")
    service, audience = ep.get("service"), ep.get("audience")
    if not isinstance(service, str) or not SERVICE.match(service):
        raise DeclarationError(f"{name}: endpoint.service must be a service name")
    if not isinstance(audience, str) or not AUDIENCE.match(audience):
        raise DeclarationError(f"{name}: endpoint.audience missing")
    scheme = ep.get("scheme", "http")
    if scheme not in ("http", "https"):
        raise DeclarationError(f"{name}: endpoint.scheme must be http or https")
    port = _int(ep.get("port"), f"{name}: endpoint.port")
    if port is not None and not 1 <= port <= 65535:  # noqa: PLR2004 - TCP port range
        raise DeclarationError(f"{name}: endpoint.port out of range")
    base_path = _path(ep.get("base_path"), f"{name}: endpoint.base_path") or "/"
    data = raw.get("data") or {}
    if not isinstance(data, Mapping):
        raise DeclarationError(f"{name}: data must be a mapping")
    erasure = data.get("erasure", "none")
    if erasure not in ERASURE:
        raise DeclarationError(f"{name}: data.erasure must be one of {ERASURE}")
    supported = API_MIN <= api <= API_CURRENT
    raw_groups = raw.get("groups")
    if not isinstance(raw_groups, list) or len(raw_groups) > MAX_GROUPS:
        raise DeclarationError(f"{name}: groups must be a list")
    groups = tuple(parse_group(g, name, supported) for g in raw_groups)
    if len({g.id for g in groups}) != len(groups):
        raise DeclarationError(f"{name}: duplicate group ids")
    return Module(
        api=api,
        module=name,
        title=_text(raw.get("title"), TITLE_MAX, f"{name}.title"),
        endpoint=Endpoint(service, base_path, audience, port, str(scheme)),
        data=DataLinks(
            summary=_path(data.get("summary"), f"{name}: data.summary", required=False),
            export=_path(data.get("export"), f"{name}: data.export", required=False),
            erasure=str(erasure),
        ),
        groups=groups,
    )


REGISTRY_FORMAT = 1


def parse_registry(raw: object) -> Registry:
    if not isinstance(raw, Mapping):
        return Registry()
    fmt = raw.get("registry", REGISTRY_FORMAT)
    if fmt != REGISTRY_FORMAT:
        log.warning("registry format %r is not served; no module is shown", fmt)
        return Registry()
    modules: list[Module] = []
    rejected: list[str] = []
    for entry in raw.get("modules") or []:
        name = entry.get("module") if isinstance(entry, Mapping) else None
        try:
            module = parse_module(entry)
        except DeclarationError as exc:
            log.warning("personal settings of %r left out: %s", name, exc)
            rejected.append(name if isinstance(name, str) and MODULE.match(name) else "?")
            continue
        if any(m.module == module.module for m in modules):
            log.warning("personal settings of %r declared twice; the first counts", name)
            rejected.append(module.module)
            continue
        modules.append(module)
    others: list[NotConnected] = []
    for entry in raw.get("not_connected") or []:
        try:
            if not isinstance(entry, Mapping) or not MODULE.match(str(entry.get("id"))):
                raise DeclarationError("not_connected entry needs an id")
            others.append(
                NotConnected(
                    id=str(entry["id"]),
                    title=_text(entry.get("title"), TITLE_MAX, "not_connected.title"),
                    hint=_text(entry.get("hint"), HINT_MAX, "not_connected.hint", required=False),
                )
            )
        except DeclarationError as exc:
            log.warning("not_connected entry left out: %s", exc)
    return Registry(tuple(modules), tuple(others), tuple(rejected))


def load_registry(path: Path) -> Registry:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Registry()
    # The core writes the registry as JSON (contract 1.3); YAML is read for
    # hand-written files in development.
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        try:
            raw = yaml.safe_load(text)
        except (yaml.YAMLError, RecursionError):
            log.warning("registry %s is neither JSON nor YAML", path)
            return Registry()
    return parse_registry(raw)


class RegistryCache:
    """Re-reads the file when it changes, so a new render needs no restart."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: tuple[float, int] | None = None
        self._registry = Registry()

    def get(self) -> Registry:
        try:
            st = self.path.stat()
            stamp = (st.st_mtime, st.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp != self._stamp:
            self._registry = load_registry(self.path)
            self._stamp = stamp
        return self._registry
