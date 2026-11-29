"""Reading the registry: closed field types, plain text, bounds (concept 3.1, 3.4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.registry import DeclarationError, load_registry, parse_field, parse_module

FIXTURE = Path(__file__).parent / "fixtures" / "registry.yaml"


def flow_section() -> dict[str, Any]:
    return module_raw("flow")


def module_raw(name: str) -> dict[str, Any]:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    return copy.deepcopy(next(m for m in raw["modules"] if m["module"] == name))


@pytest.mark.concept("3.1")
def test_fixture_registry_loads_all_modules() -> None:
    reg = load_registry(FIXTURE)
    assert [m.module for m in reg.modules] == ["flow", "assist", "docs", "files"]
    assert reg.rejected == ()
    flow = reg.modules[0]
    assert flow.endpoint.service == "flow-api"
    assert flow.endpoint.audience == "flow"
    assert flow.data.erasure == "request"
    notifications, deputies = flow.groups
    assert [f.type for f in notifications.fields] == ["ordered_multi_choice", "boolean", "choice"]
    assert notifications.fields[0].runtime_options
    assert deputies.collection and deputies.sensitive
    assert deputies.operations == ("create", "end", "renew")
    assert [n.id for n in reg.not_connected] == ["chat", "identity"]


@pytest.mark.concept("3.5")
def test_missing_registry_is_empty_not_an_error(tmp_path: Path) -> None:
    reg = load_registry(tmp_path / "nope.yaml")
    assert reg.modules == () and reg.rejected == ()


@pytest.mark.concept("3.1")
def test_control_characters_are_removed_from_texts() -> None:
    raw = flow_section()
    raw["title"] = {"de": "Ab\x00läu\x1bfe\u202e", "en": "Work\x07flows"}
    module = parse_module(raw)
    assert module.title == {"de": "Abläufe", "en": "Workflows"}


@pytest.mark.concept("3.1")
@pytest.mark.parametrize(
    ("where", "limit"),
    [("title", 80), ("hint", 300)],
)
def test_text_longer_than_its_bound_is_rejected(where: str, limit: int) -> None:
    raw = flow_section()
    raw["groups"][0]["settings"][0][where] = {"de": "x" * (limit + 1)}
    with pytest.raises(DeclarationError):
        parse_module(raw)
    raw["groups"][0]["settings"][0][where] = {"de": "x" * limit}
    parse_module(raw)


@pytest.mark.concept("3.1")
def test_missing_language_falls_back_to_the_other() -> None:
    raw = flow_section()
    raw["title"] = {"en": "Workflows"}
    assert parse_module(raw).title == {"de": "Workflows", "en": "Workflows"}


@pytest.mark.concept("3.4")
@pytest.mark.parametrize(
    "bad",
    ["Channels", "1x", "a-b", "a b", "x" * 65, "_x", "ä"],
)
def test_field_keys_must_match_the_name_rule(bad: str) -> None:
    raw = flow_section()
    raw["groups"][0]["settings"][1]["key"] = bad
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.4")
def test_group_ids_must_match_the_name_rule() -> None:
    raw = flow_section()
    raw["groups"][0]["id"] = "Notifications"
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.4")
def test_unknown_field_type_makes_the_group_read_only() -> None:
    raw = flow_section()
    raw["groups"][0]["settings"].append(
        {"key": "colour", "type": "colour_picker", "title": {"de": "Farbe"}}
    )
    group = parse_module(raw).groups[0]
    assert not group.writable
    assert not group.fields[-1].supported


@pytest.mark.concept("3.8")
def test_a_newer_generation_takes_its_endpoint_only_from_the_catalog() -> None:
    # From version 2 on, the endpoint comes from the catalog entry of kind `me`;
    # with a catalog entry the module is shown read-only (test_contract_v2).
    raw = flow_section()
    raw["api"] = 3
    with pytest.raises(DeclarationError, match="exposes"):
        parse_module(raw)


@pytest.mark.concept("3.1")
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("endpoint", "service"), "flow-api/../x"),
        (("endpoint", "service"), "http://evil"),
        (("endpoint", "base_path"), "api/v1"),
        (("endpoint", "base_path"), "/api/../admin"),
        (("endpoint", "base_path"), "//evil.example/x"),
        (("endpoint", "audience"), ""),
        (("data", "export"), "https://elsewhere/x"),
        (("data", "erasure"), "always"),
    ],
)
def test_endpoints_stay_on_the_module_service(path: tuple[str, str], value: str) -> None:
    raw = flow_section()
    raw[path[0]][path[1]] = value
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_options_must_be_plain_values() -> None:
    raw = flow_section()
    raw["groups"][0]["settings"][2]["options"][0]["value"] = "<b>off</b>"
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_default_must_fit_the_declaration() -> None:
    raw = flow_section()
    raw["groups"][0]["settings"][2]["default"] = "weekly"
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_integer_bounds_must_be_ordered() -> None:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))["modules"][1]
    raw["groups"][0]["settings"][1].update({"min": 5, "max": 1})
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_text_needs_a_bounded_length() -> None:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))["modules"][1]
    raw["groups"][0]["settings"][0]["max_length"] = 100_000
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_invalid_module_is_skipped_and_named(tmp_path: Path) -> None:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    raw["modules"][2]["endpoint"]["base_path"] = "relative"
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    reg = load_registry(path)
    assert [m.module for m in reg.modules] == ["flow", "assist", "files"]
    assert reg.rejected == ("docs",)


@pytest.mark.concept("3.1")
def test_duplicate_module_names_keep_the_first(tmp_path: Path) -> None:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    raw["modules"].append(copy.deepcopy(raw["modules"][0]))
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    reg = load_registry(path)
    assert [m.module for m in reg.modules].count("flow") == 1
    assert reg.rejected == ("flow",)


@pytest.mark.concept("3.1")
def test_the_registry_as_the_core_writes_it_is_read(tmp_path: Path) -> None:
    """JSON with format, window and digest (contract 1.3), endpoint with scheme and port."""
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    path = tmp_path / "registry.yaml"
    path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    reg = load_registry(path)
    assert [m.module for m in reg.modules] == ["flow", "assist", "docs", "files"]
    flow = reg.modules[0]
    assert (flow.endpoint.scheme, flow.endpoint.port) == ("https", 8444)
    raw["registry"] = 2
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_registry(path).modules == ()


@pytest.mark.concept("3.1")
def test_an_endpoint_scheme_other_than_http_or_https_is_refused() -> None:
    raw = flow_section()
    raw["endpoint"]["scheme"] = "file"
    with pytest.raises(DeclarationError):
        parse_module(raw)


def _assist_with(field: dict[str, Any]) -> dict[str, Any]:
    raw = copy.deepcopy(module_raw("assist"))
    raw["groups"][0]["settings"].append(field)
    return raw


@pytest.mark.concept("3.1")
def test_declared_options_may_be_integers_or_booleans_and_keep_their_type() -> None:
    levels = [{"value": i, "title": {"de": f"Stufe {i}"}} for i in range(6)]
    raw = _assist_with(
        {
            "key": "mail_mark",
            "type": "choice",
            "options": levels,
            "default": 0,
            "title": {"de": "M"},
        }
    )
    field = parse_module(raw).groups[0].fields[-1]
    assert field.wire == "int"
    assert [o.value for o in field.options or ()] == ["0", "1", "2", "3", "4", "5"]
    assert field.default == "0"
    raw = _assist_with(
        {
            "key": "flag",
            "type": "multi_choice",
            "options": [{"value": False, "title": {"de": "Nein"}}],
            "default": [False],
            "title": {"de": "F"},
        }
    )
    field = parse_module(raw).groups[0].fields[-1]
    assert (field.wire, field.default) == ("bool", ["false"])


@pytest.mark.concept("3.1")
@pytest.mark.parametrize(
    ("options", "default"),
    [
        ([{"value": 0, "title": {"de": "A"}}, {"value": "x", "title": {"de": "B"}}], None),
        ([{"value": 0, "title": {"de": "A"}}], "0"),
        ([{"value": 1.5, "title": {"de": "A"}}], None),
    ],
)
def test_option_types_must_agree(options: list[dict[str, Any]], default: object) -> None:
    field: dict[str, Any] = {"key": "x", "type": "choice", "options": options, "title": {"de": "X"}}
    if default is not None:
        field["default"] = default
    with pytest.raises(DeclarationError):
        parse_module(_assist_with(field))


@pytest.mark.concept("3.1")
def test_a_folder_may_be_an_option_value() -> None:
    raw = _assist_with(
        {
            "key": "folder",
            "type": "choice",
            "options": [{"value": "/finance/invoices", "title": {"de": "Rechnungen"}}],
            "title": {"de": "Bereich"},
        }
    )
    field = parse_module(raw).groups[0].fields[-1]
    assert [o.value for o in field.options or ()] == ["/finance/invoices"]


@pytest.mark.concept("3.1")
def test_operations_belong_to_the_group() -> None:
    raw = copy.deepcopy(module_raw("flow"))
    deputies = raw["groups"][1]
    deputies["item"]["operations"] = deputies.pop("operations")
    with pytest.raises(DeclarationError):
        parse_module(raw)


# -- the same rules as the core's render step ---------------------------------------------

# Declared patterns: the subset whose ways to match stay bounded (contract, section 1).
SAFE_PATTERNS = [
    "^[^@]*$",
    "[A-Za-zÄÖÜäöüß ]+",
    "^[A-Za-z0-9_-]{1,64}$",
    "^https://[^/]+$",
    "^(https://\\S+)?$",
    "^([a-z0-9][a-z0-9._-]{0,62})?$",
    "^(dev|test|prod)$",
    "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    "a*?b",
]

UNSAFE_PATTERNS = [
    "([A-Za-z]+ ?)+",
    "(?:a+)+$",
    "(a|ab)*c",
    "(a)\\1",
    "(?P<x>a)(?P=x)",
    "(?=a)a",
    "(?<=a)b",
    "(?i)abc",
    "(a)?(?(1)b|c)",
    "a*+",
    "a{2}{3}",
    "a*a*a*a*b",
    "\\p{L}",
    "a{0,5000}",
    "a{b",
    "[[a]",
    "(a",
]


def _text_field(pattern: str) -> dict[str, Any]:
    return {
        "key": "name",
        "type": "text",
        "max_length": 200,
        "pattern": pattern,
        "title": {"en": "Name"},
    }


@pytest.mark.concept("3.1")
@pytest.mark.parametrize("pattern", SAFE_PATTERNS)
def test_a_pattern_of_the_safe_subset_is_read(pattern: str) -> None:
    assert parse_field(_text_field(pattern), "x").pattern == pattern


@pytest.mark.concept("3.6")
@pytest.mark.parametrize("pattern", UNSAFE_PATTERNS)
def test_a_pattern_outside_the_safe_subset_is_refused(pattern: str) -> None:
    with pytest.raises(DeclarationError, match="pattern"):
        parse_field(_text_field(pattern), "x")


@pytest.mark.concept("3.1")
@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("endpoint", "service"), "flow.api"),
        (("endpoint", "service"), "127.0.0.1"),
        (("endpoint", "base_path"), "/api/~me"),
        (("endpoint", "base_path"), "/.well-known/me"),
        (("data", "summary"), "/~summary"),
    ],
)
def test_endpoint_names_follow_the_core_rules(path: tuple[str, str], value: str) -> None:
    raw = flow_section()
    raw[path[0]][path[1]] = value
    with pytest.raises(DeclarationError):
        parse_module(raw)


@pytest.mark.concept("3.1")
def test_as_many_settings_as_the_core_renders_are_read() -> None:
    raw = flow_section()
    settings = raw["groups"][0]["settings"]
    template = {"key": "k", "type": "boolean", "title": {"en": "K"}}
    raw["groups"][0]["settings"] = settings + [
        {**template, "key": f"k{i}"} for i in range(64 - len(settings))
    ]
    assert len(parse_module(raw).groups[0].fields) == 64


@pytest.mark.concept("3.6")
def test_a_registry_nested_beyond_the_parser_is_empty_not_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    assert load_registry(path).modules == ()
