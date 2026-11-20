"""Reading the registry: closed field types, plain text, bounds (concept 3.1, 3.4)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.registry import DeclarationError, load_registry, parse_module

FIXTURE = Path(__file__).parent / "fixtures" / "registry.yaml"


def flow_section() -> dict[str, Any]:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    return copy.deepcopy(raw["modules"][0])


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
def test_unknown_contract_generation_makes_the_module_read_only() -> None:
    raw = flow_section()
    raw["api"] = 2
    module = parse_module(raw)
    assert not module.supported
    assert all(not g.writable for g in module.groups)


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
