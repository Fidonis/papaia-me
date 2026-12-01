"""The registry of personal settings, read-only (concept 3.1, MF-41).

The core's render step writes `$PAPAIA_CONFIG_DIR/personal-settings/registry.yaml`
from the checked `personal_settings:` sections of all active modules. The area
checks every section again before it builds a form from it: a section is
foreign content. A module whose section fails is left out and named with the
place of the failure; nothing is guessed. A field of an unknown type, or a
module of a newer contract generation, is kept but shown read-only.

Contract version 2 (D-08) is checked against the kit's schema; the area keeps
no copy of it. Which modules exist comes from the platform catalog
`platform/services.json` (kit catalog reader): a version 2 declaration takes
address, base path and audience from the catalog entry of kind `me` it names in
`exposes`, and a declaration without that entry does not appear, nor does an
entry without a declaration.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from papaia_kit import data_classes, schemas_dir
from papaia_kit.catalog import Catalog, ServicesReader, State, Surface

from app.core.pattern import pattern_ways
from app.core.text import HINT_MAX, TITLE_MAX, TextError, localized

log = logging.getLogger(__name__)

# Contract window of the area: [min..current] like ADDON_API (concept 3.8).
API_MIN = 1
API_CURRENT = 2
# The kit's schema of contract version 2; never a copy in this repository.
V2_SCHEMA = schemas_dir() / "me-contract.v2.schema.json"

# Types the area has a form for.
FORM_TYPES = (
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
# Types of version 2. multiline_text has a form; the others are shown as text and
# changed in the module.
V2_TYPES = ("multiline_text", "datetime", "recurrence", "provenance")
V2_FORM_TYPES = ("multiline_text",)
FIELD_TYPES = FORM_TYPES + V2_TYPES
OPTION_TYPES = {"choice", "multi_choice", "ordered_multi_choice"}
# Version 1 knows the five-level names; version 2 only the platform's scale.
DATA_CLASSES_V1 = ("public", "internal", "confidential", "personal", "special")
DATA_CLASSES = data_classes.ids()
ERASURE = ("none", "self", "request")
OPERATIONS_V1 = ("create", "end", "renew")
OPERATIONS = ("create", "update", "delete", "end", "renew")
ROLES = ("reachability", "language", "memory", "reminders", "delegation", "accounts")
# Roles one module at most may declare: the page "Benachrichtigungen" shows one
# setting of reachability for all modules (ME-07-A1), so a second declaration
# stops the render step instead of being guessed between (ME-07-A2).
SINGLE_ROLES = ("reachability",)

NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
MODULE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
# The same rules as the core's render step: a service is a DNS label, a path has no
# `~` and no segment that starts with a dot.
SERVICE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
PATH = re.compile(r"^(/[A-Za-z0-9_-][A-Za-z0-9._-]*)+$")
# A host of the internal network as the catalog names it (labels, no IP literal).
HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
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
MULTILINE_LENGTH_MAX = 4000


class DeclarationError(ValueError):
    """A declaration the area refuses; `pointers` name the places (JSON Pointer)."""

    def __init__(self, message: str, pointers: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.pointers = pointers


class RoleConflictError(DeclarationError):
    """Two or more modules declare a role only one may hold; names all of them."""

    def __init__(self, role: str, modules: tuple[str, ...]) -> None:
        super().__init__(
            f"role {role!r} is declared by {' and '.join(modules)}; only one module may declare it"
        )
        self.role = role
        self.modules = modules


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
    # Version 2: shown as text and never sent (`editable: false`); content of the
    # person, never logged (`content: true`); the forms a recurrence allows.
    editable: bool = True
    content: bool = False
    forms: tuple[str, ...] | None = None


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
    role: str | None = None
    delete_all: bool = False
    empty_hint: dict[str, str] = field(default_factory=dict)

    @property
    def writable(self) -> bool:
        # A field that is not editable is never sent and holds nothing up.
        return self.supported and all(f.supported for f in self.fields if f.editable)


@dataclass(frozen=True)
class Endpoint:
    service: str
    base_path: str
    audience: str
    port: int | None = None
    scheme: str = "http"


@dataclass(frozen=True)
class DataCategory:
    id: str
    erasure: str
    endpoint: str | None = None


@dataclass(frozen=True)
class DataLinks:
    summary: str | None
    export: str | None
    erasure: str
    activity: str | None = None
    categories: tuple[DataCategory, ...] = ()


@dataclass(frozen=True)
class Module:
    api: int
    module: str
    title: dict[str, str]
    endpoint: Endpoint
    data: DataLinks
    groups: tuple[Group, ...]
    # Version 2: the catalog entry of kind `me`, and whether its module runs.
    exposes: str | None = None
    running: bool = True

    @property
    def supported(self) -> bool:
        return API_MIN <= self.api <= API_CURRENT

    @property
    def read_only_reason(self) -> str | None:
        """Why saving is blocked for the whole module, for the note on its page."""
        if self.api > API_CURRENT:
            return "newer_contract"
        if self.api < API_MIN:
            return "older_contract"
        return None

    def group(self, gid: str) -> Group | None:
        return next((g for g in self.groups if g.id == gid), None)

    def foreign_fields(self, group: Group) -> bool:
        """The group is read-only only because it has a field type without a form here."""
        return self.supported and any(not f.supported for f in group.fields if f.editable)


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


def _flag(raw: Mapping[str, Any], name: str, default: bool, where: str) -> bool:
    value = raw.get(name, default)
    if not isinstance(value, bool):
        raise DeclarationError(f"{where}: {name} must be true or false")
    return value


def _multiline_field(f: Field, raw: Mapping[str, Any], where: str) -> Field:
    """Plain text with line breaks (contract version 2): a text area, no pattern."""
    length = _int(raw.get("max_length"), f"{where}.max_length")
    if length is None or not 1 <= length <= MULTILINE_LENGTH_MAX:
        raise DeclarationError(f"{where}: max_length out of 1..{MULTILINE_LENGTH_MAX}")
    f = replace(f, max_length=length)
    return _with_default(f, raw["default"], where) if "default" in raw else f


def _v2_field(f: Field, raw: Mapping[str, Any], where: str) -> Field:
    """A field of a type without a form here: kept for display, never written."""
    f = replace(f, supported=False, default=raw.get("default"), has_default="default" in raw)
    if f.type == "datetime":
        days = _int(raw.get("max_days"), f"{where}.max_days")
        if days is not None and not 1 <= days <= MAX_DAYS_MAX:
            raise DeclarationError(f"{where}: max_days out of range")
        f = replace(f, max_days=days)
    if f.type == "recurrence" and "forms" in raw:
        forms = raw["forms"]
        if not isinstance(forms, list) or not all(isinstance(x, str) for x in forms):
            raise DeclarationError(f"{where}: forms must be a list of names")
        f = replace(f, forms=tuple(forms))
    if f.type == "provenance" and f.editable:
        raise DeclarationError(f"{where}: provenance is never editable")
    return f


def parse_field(raw: object, where: str, api: int = API_CURRENT) -> Field:
    if not isinstance(raw, Mapping):
        raise DeclarationError(f"{where}: field must be a mapping")
    key = raw.get("key")
    if not isinstance(key, str) or not NAME.match(key):
        raise DeclarationError(f"{where}: key does not match {NAME.pattern}")
    where = f"{where}.{key}"
    ftype = raw.get("type")
    title = _text(raw.get("title"), TITLE_MAX, f"{where}.title")
    hint = _text(raw.get("hint"), HINT_MAX, f"{where}.hint", required=False)
    if ftype not in (FIELD_TYPES if api >= 2 else FORM_TYPES):  # noqa: PLR2004 - generation
        # Unknown type: kept for display, never written (concept 3.4, 3.8).
        return Field(key=key, type=str(ftype)[:40], title=title, hint=hint, supported=False)
    f = Field(key=key, type=str(ftype), title=title, hint=hint)
    if api >= 2:  # noqa: PLR2004 - contract generation
        f = replace(
            f,
            editable=_flag(raw, "editable", True, where),
            content=_flag(raw, "content", False, where),
        )
    if ftype == "multiline_text":
        return _multiline_field(f, raw, where)
    if ftype in V2_TYPES:
        return _v2_field(f, raw, where)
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


def parse_group(raw: object, where: str, supported: bool, api: int = 1) -> Group:
    if not isinstance(raw, Mapping):
        raise DeclarationError(f"{where}: group must be a mapping")
    gid = raw.get("id")
    if not isinstance(gid, str) or not NAME.match(gid):
        raise DeclarationError(f"{where}: id does not match {NAME.pattern}")
    where = f"{where}.{gid}"
    data_class = raw.get("data_class", "personal")
    if data_class not in (DATA_CLASSES if api >= 2 else DATA_CLASSES_V1):  # noqa: PLR2004
        raise DeclarationError(f"{where}: unknown data_class")
    role = raw.get("role")
    if role is not None and (api < 2 or role not in ROLES):  # noqa: PLR2004
        raise DeclarationError(f"{where}: unknown role")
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
        allowed = OPERATIONS if api >= 2 else OPERATIONS_V1  # noqa: PLR2004
        if not isinstance(ops, list) or not ops or any(o not in allowed for o in ops):
            raise DeclarationError(f"{where}: operations must be among {allowed}")
        operations = tuple(dict.fromkeys(ops))
    else:
        raw_fields = raw.get("settings")
    if not isinstance(raw_fields, list) or not raw_fields or len(raw_fields) > MAX_FIELDS:
        raise DeclarationError(f"{where}: needs 1..{MAX_FIELDS} fields")
    fields = tuple(parse_field(rf, where, api) for rf in raw_fields)
    delete_all = _flag(raw, "delete_all", False, where)
    if delete_all and "delete" not in operations:
        raise DeclarationError(f"{where}: delete_all needs the operation delete")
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
        role=role,
        delete_all=delete_all,
        empty_hint=_text(raw.get("empty_hint"), HINT_MAX, f"{where}.empty_hint", required=False),
    )


def _path(raw: object, where: str, *, required: bool = True) -> str | None:
    if raw is None and not required:
        return None
    if not isinstance(raw, str) or not PATH.match(raw) or "/../" in raw + "/" or "/./" in raw:
        raise DeclarationError(f"{where}: must be an absolute path on the module's service")
    if any(part in (".", "..") for part in raw.split("/")):
        raise DeclarationError(f"{where}: dot segments are not allowed")
    return raw


def _inline_endpoint(raw: Mapping[str, Any], name: str) -> Endpoint:
    """Version 1: the declaration names its endpoint itself."""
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
    return Endpoint(service, base_path, audience, port, str(scheme))


def _catalog_endpoint(exposes: object, catalog: Catalog | None, name: str) -> tuple[Endpoint, bool]:
    """Version 2: address, base path and audience of the catalog entry of kind `me`
    the declaration names, and whether its module runs. Nothing else is taken."""
    if not isinstance(exposes, str):
        raise DeclarationError(f"{name}: exposes missing", ("/exposes",))
    entry = catalog.entry(exposes) if catalog is not None else None
    if entry is None or entry.kind != "me":
        raise DeclarationError(
            f"{name}: no catalog entry of kind me named {exposes!r}", ("/exposes",)
        )
    # An add-on's entry is provided under its own name, which is the declaration's
    # `module`; a core profile (`core:<profile>`) names its modules otherwise.
    if not entry.provider.startswith("core:") and entry.provider != name:
        raise DeclarationError(
            f"{name}: catalog entry {exposes!r} belongs to another module", ("/exposes",)
        )
    address, audience = entry.data.get("address"), entry.data.get("audience")
    if (
        not isinstance(address, str)
        or not isinstance(audience, str)
        or not AUDIENCE.match(audience)
    ):
        raise DeclarationError(f"{name}: catalog entry {exposes!r} without address or audience")
    parts = urlsplit(address)
    try:
        port = parts.port
    except ValueError as exc:
        raise DeclarationError(f"{name}: catalog address has no valid port") from exc
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not HOST.match(host) or parts.query:
        raise DeclarationError(f"{name}: catalog address is not an internal address")
    base_path = _path(parts.path.rstrip("/") or "/", f"{name}: catalog address path") or "/"
    endpoint = Endpoint(host, base_path, audience, port, parts.scheme)
    return endpoint, entry.state is not State.STOPPED


def _pointer(path: Any) -> str:
    return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in path)


_V2_VALIDATOR: Draft202012Validator | None = None


def _check_v2(raw: Mapping[str, Any], name: object) -> None:
    """The kit's schema of version 2; the places of all failures in the error."""
    global _V2_VALIDATOR  # noqa: PLW0603 - built once from the kit's file
    if _V2_VALIDATOR is None:
        _V2_VALIDATOR = Draft202012Validator(json.loads(V2_SCHEMA.read_text(encoding="utf-8")))
    try:
        errors = list(_V2_VALIDATOR.iter_errors(raw))
    except (TypeError, ValueError, RecursionError) as exc:
        raise DeclarationError(f"{name!r}: not a JSON document", ("/",)) from exc
    if errors:
        pointers = tuple(dict.fromkeys(_pointer(e.absolute_path) for e in errors))
        shown = ", ".join(pointers[:5])
        raise DeclarationError(f"{name!r}: outside the contract v2 schema at {shown}", pointers)


def _data(raw: Mapping[str, Any], name: str, api: int) -> DataLinks:
    data = raw.get("data") or {}
    if not isinstance(data, Mapping):
        raise DeclarationError(f"{name}: data must be a mapping")
    erasure = data.get("erasure", "none")
    if erasure not in ERASURE:
        raise DeclarationError(f"{name}: data.erasure must be one of {ERASURE}")
    categories: list[DataCategory] = []
    raw_categories = data.get("categories") if api >= 2 else None  # noqa: PLR2004
    for index, item in enumerate(raw_categories if isinstance(raw_categories, list) else []):
        where = f"{name}: data.categories.{index}"
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
            raise DeclarationError(f"{where}: category needs an id")
        if not NAME.match(item["id"]) or item.get("erasure") not in ERASURE:
            raise DeclarationError(f"{where}: id or erasure outside the contract")
        endpoint = _path(item.get("erasure_endpoint"), f"{where}.erasure_endpoint", required=False)
        categories.append(DataCategory(item["id"], str(item["erasure"]), endpoint))
    return DataLinks(
        summary=_path(data.get("summary"), f"{name}: data.summary", required=False),
        export=_path(data.get("export"), f"{name}: data.export", required=False),
        erasure=str(erasure),
        activity=_path(data.get("activity"), f"{name}: data.activity", required=False),
        categories=tuple(categories),
    )


@dataclass(frozen=True)
class Declaration:
    """A module's own declaration without its address: what the conformance
    program checks a running module API against (ME-19)."""

    api: int
    module: str
    title: dict[str, str]
    data: DataLinks
    groups: tuple[Group, ...]
    raw: Mapping[str, Any]


def parse_declaration(raw: object) -> Declaration:
    """The declaration (`personal_settings:` or a registry entry) checked as the
    render step checks it, version 2 against the kit's schema."""
    if not isinstance(raw, Mapping):
        raise DeclarationError("section must be a mapping")
    if "personal_settings" in raw and isinstance(raw["personal_settings"], Mapping):
        raw = raw["personal_settings"]
    api = _int(raw.get("api"), "api")
    if api is None:
        raise DeclarationError("api missing")
    if api == 2:  # noqa: PLR2004 - the generation the kit's schema describes
        _check_v2(raw, raw.get("module"))
    name = raw.get("module")
    if not isinstance(name, str) or not MODULE.match(name):
        raise DeclarationError("module name does not match the name rule")
    supported = API_MIN <= api <= API_CURRENT
    raw_groups = raw.get("groups")
    if not isinstance(raw_groups, list) or len(raw_groups) > MAX_GROUPS:
        raise DeclarationError(f"{name}: groups must be a list")
    groups = tuple(parse_group(g, name, supported, api) for g in raw_groups)
    if len({g.id for g in groups}) != len(groups):
        raise DeclarationError(f"{name}: duplicate group ids")
    return Declaration(
        api=api,
        module=name,
        title=_text(raw.get("title"), TITLE_MAX, f"{name}.title"),
        data=_data(raw, name, api),
        groups=groups,
        raw=raw,
    )


def parse_module(raw: object, catalog: Catalog | None = None) -> Module:
    declaration = parse_declaration(raw)
    raw, api, name = declaration.raw, declaration.api, declaration.module
    running = True
    if api >= 2:  # noqa: PLR2004 - from version 2 the catalog names the endpoint
        endpoint, running = _catalog_endpoint(raw.get("exposes"), catalog, name)
    else:
        endpoint = _inline_endpoint(raw, name)
    return Module(
        api=api,
        module=name,
        title=declaration.title,
        endpoint=endpoint,
        data=declaration.data,
        groups=declaration.groups,
        exposes=raw.get("exposes") if api >= 2 else None,  # noqa: PLR2004
        running=running,
    )


def _bare(provider: str) -> str:
    return provider.removeprefix("core:").removeprefix("papaia-")


def surface_of(catalog: Catalog | None, module: Module) -> Surface | None:
    """The module's own running surface in the catalog, for a link into it (ME-17-A2).

    The surface belongs to the provider of the module's `me` entry (version 2) or to
    the add-on named like the module; only an http(s) address is linked."""
    if catalog is None:
        return None
    entry = catalog.entry(module.exposes) if module.exposes else None
    name = _bare(entry.provider if entry is not None else module.module)
    for surface in sorted(catalog.surfaces, key=lambda s: (s.order, s.id)):
        owner = catalog.entry(surface.entry_id)
        if owner is None or _bare(owner.provider) != name or not surface.running:
            continue
        if urlsplit(surface.public_url).scheme in ("http", "https"):
            return surface
    return None


REGISTRY_FORMAT = 1


def catalog_title(
    catalog: Catalog | None, name: str, exposes: str | None = None, surface: str | None = None
) -> dict[str, str] | None:
    """The display name of a module in the catalog: the title of its first surface.

    A surface belongs to the module when its entry's provider is the module's
    add-on name: the declaration's `module`, or `papaia-<module>` for a platform
    module declared by its short name (kit `contract/conformance.md`, module
    name), or the provider of the `me` entry it exposes. `surface` also accepts
    a surface of that id (services without a single view are named by it). The
    switcher, the tiles and every page then use the same name (ME-40, E-14).
    """
    if catalog is None:
        return None
    providers = {name, f"papaia-{name.removeprefix('papaia-')}"}
    entry = catalog.entry(exposes) if exposes else None
    if entry is not None and not entry.provider.startswith("core:"):
        providers.add(entry.provider)
    for s in sorted(catalog.surfaces, key=lambda s: (s.order, s.id)):
        owner = catalog.entry(s.entry_id)
        if s.id == surface or (owner is not None and owner.provider in providers):
            return {"de": s.title["de"], "en": s.title["en"]}
    return None


def with_catalog_titles(registry: Registry, catalog: Catalog | None) -> Registry:
    """`registry` with each module and service named as the catalog names it."""
    if catalog is None:
        return registry
    modules = tuple(
        replace(m, title=catalog_title(catalog, m.module, m.exposes) or m.title)
        for m in registry.modules
    )
    others = tuple(
        replace(n, title=catalog_title(catalog, n.id, surface=n.id) or n.title)
        for n in registry.not_connected
    )
    return replace(registry, modules=modules, not_connected=others)


def check_roles(modules: tuple[Module, ...] | list[Module]) -> None:
    """Refuse a set of modules in which two declare the same single role (ME-07-A2)."""
    for role in SINGLE_ROLES:
        holders = tuple(m.module for m in modules if any(g.role == role for g in m.groups))
        if len(holders) > 1:
            raise RoleConflictError(role, holders)


def parse_registry(
    raw: object, catalog: Catalog | None = None, source: str = "registry"
) -> Registry:
    if not isinstance(raw, Mapping):
        return Registry()
    fmt = raw.get("registry", REGISTRY_FORMAT)
    if fmt != REGISTRY_FORMAT:
        log.warning("%s: registry format %r is not served; no module is shown", source, fmt)
        return Registry()
    modules: list[Module] = []
    rejected: list[str] = []
    for entry in raw.get("modules") or []:
        name = entry.get("module") if isinstance(entry, Mapping) else None
        try:
            module = parse_module(entry, catalog)
        except DeclarationError as exc:
            # File name and place, so the operator finds the failure (ME-18-A2).
            where = ", ".join(exc.pointers[:5]) or "-"
            log.warning("%s: personal settings of %r left out at %s: %s", source, name, where, exc)
            rejected.append(name if isinstance(name, str) and MODULE.match(name) else "?")
            continue
        if module.exposes is not None and any(m.exposes == module.exposes for m in modules):
            # One `me` entry, one module: a second declaration would be shown under
            # its own title while the area writes to the first one's module.
            log.warning(
                "%s: personal settings of %r left out at /exposes: entry %r is taken",
                source,
                name,
                module.exposes,
            )
            rejected.append(module.module)
            continue
        if any(m.module == module.module for m in modules):
            log.warning(
                "%s: personal settings of %r declared twice; the first counts", source, name
            )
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
            log.warning("%s: not_connected entry left out: %s", source, exc)
    # Raises RoleConflictError: the whole registry is refused, none of the holders guessed.
    check_roles(modules)
    return with_catalog_titles(Registry(tuple(modules), tuple(others), tuple(rejected)), catalog)


def _read(path: Path, catalog: Catalog | None) -> Registry | None:
    """The registry in `path`; empty when there is none, None when it is unreadable."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Registry()
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("registry %s cannot be read: %s", path.name, exc.__class__.__name__)
        return None
    # The core writes the registry as JSON (contract 1.3); YAML is read for
    # hand-written files in development.
    try:
        raw = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        try:
            raw = yaml.safe_load(text)
        except (yaml.YAMLError, RecursionError):
            log.warning("registry %s is neither JSON nor YAML", path.name)
            return None
    if not isinstance(raw, Mapping):
        log.warning("registry %s is not a mapping", path.name)
        return None
    try:
        return parse_registry(raw, catalog, path.name)
    except RoleConflictError as exc:
        # The render step of the core refuses this registry; the area does the same
        # and keeps its last valid state (ME-07-A2, ME-18-A2).
        log.error("registry %s refused: %s", path.name, exc)  # noqa: TRY400 - no trace needed
        return None


def load_registry(path: Path, catalog: Catalog | None = None) -> Registry:
    return _read(path, catalog) or Registry()


class RegistryCache:
    """Re-reads the registry when it or the catalog changes, so a new render needs
    no restart; an unreadable registry keeps the last valid state (ME-18-A2).

    The catalog is read with the kit's reader: it looks at the file at most every
    30 s and keeps its last valid state itself, so a new module appears within 60 s.
    """

    def __init__(
        self,
        path: Path,
        catalog_path: Path | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.path = path
        self.catalog = ServicesReader(catalog_path, clock=clock) if catalog_path else None
        self._key: tuple[object, object] | None = None
        self._registry = Registry()

    def get(self) -> Registry:
        try:
            st = self.path.stat()
            stamp: tuple[int, int, int] | None = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            stamp = None
        catalog = self.catalog.get() if self.catalog is not None else None
        key = (stamp, catalog.digest if catalog is not None else None)
        if key != self._key:
            loaded = _read(self.path, catalog)
            if loaded is not None:
                self._registry = loaded
            self._key = key
        return self._registry
