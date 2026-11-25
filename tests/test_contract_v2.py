"""Personal-area contract version 2 from the kit, and modules from the catalog (MF-41, D-08).

The schema, the vectors and the catalog reader are the kit's: the area keeps no
copy. A module appears when the catalog names its `kind: me` entry and the
rendered registry holds its declaration; one without the other does not appear.
All checks run against stand-ins, not against a live system.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import papaia_kit
import pytest
import yaml
from fastapi.testclient import TestClient
from papaia_kit.audit.outbox import prepare_row
from papaia_kit.catalog import Catalog, content_hash, parse_services
from value_checks import assert_values_absent

from app.audit import AuditLog
from app.auth.session import Session
from app.core.fields import narrow
from app.core.modules import GroupView, ModuleClient
from app.core.registry import (
    API_CURRENT,
    V2_SCHEMA,
    DeclarationError,
    Group,
    RegistryCache,
    RoleConflictError,
    load_registry,
    parse_field,
    parse_module,
    parse_registry,
)
from app.main import create_app
from app.web import data_class_title
from conftest import PUBLIC_URL, World, csrf, hidden, sign_in
from standins.module import StandInModule

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "registry.yaml"
VECTORS = json.loads((papaia_kit.vectors_dir() / "me-contract.v2.json").read_text("utf-8"))
UUID_SF = re.compile(r'^"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"$')


# -- helpers ----------------------------------------------------------------------------


def me_entry(entry_id: str, address: str, audience: str, **extra: object) -> dict[str, Any]:
    # The provider of an add-on's entry is the add-on's name, which is the
    # declaration's `module`; in these tests that is also the audience.
    entry: dict[str, Any] = {
        "id": entry_id,
        "provider": audience,
        "version": "1.0.0",
        "kind": "me",
        "title": {"de": "Mein Bereich", "en": "My area"},
        "identity": ["person"],
        "trust": "addon",
        "address": address,
        "audience": audience,
        "state": "running",
    }
    entry.update(extra)
    entry["content_hash"] = content_hash(entry)
    return entry


PROBE = me_entry("probe.me", "http://probe-api:8443/api/me", "papaia-probe")


def catalog_doc(*entries: dict[str, Any]) -> dict[str, Any]:
    return {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-21T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": list(entries),
        "models": [],
    }


def catalog(*entries: dict[str, Any]) -> Catalog:
    return parse_services(json.dumps(catalog_doc(*entries)).encode())


def _walk(doc: Any, pointer: str) -> tuple[Any, str]:
    parts = pointer.strip("/").split("/")
    for part in parts[:-1]:
        doc = doc[int(part)] if isinstance(doc, list) else doc[part]
    return doc, parts[-1]


def declaration(vector: dict[str, Any] | None = None) -> dict[str, Any]:
    """The kit's base declaration with the changes of one vector applied."""
    doc: dict[str, Any] = copy.deepcopy(VECTORS["declarations"]["base"])
    for pointer in (vector or {}).get("unset", []):
        parent, last = _walk(doc, pointer)
        del parent[int(last) if isinstance(parent, list) else last]
    for pointer, value in (vector or {}).get("set", {}).items():
        parent, last = _walk(doc, pointer)
        if isinstance(parent, list) and int(last) == len(parent):
            parent.append(value)
        elif isinstance(parent, list):
            parent[int(last)] = value
        else:
            parent[last] = value
    return doc


def v1_flow() -> dict[str, Any]:
    raw = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    return copy.deepcopy(next(m for m in raw["modules"] if m["module"] == "flow"))


def vectors(kind: str, consumer: str | None = None) -> list[Any]:
    found = [v for v in VECTORS["declarations"][kind] if v.get("consumer") == consumer]
    return [pytest.param(v, id=v["name"]) for v in found]


# -- the kit is the source -------------------------------------------------------------


@pytest.mark.concept("MF-41")
def test_the_v2_schema_is_the_kits_and_the_repo_keeps_no_copy() -> None:
    assert API_CURRENT == 2  # noqa: PLR2004
    assert papaia_kit.schemas_dir() / "me-contract.v2.schema.json" == V2_SCHEMA
    assert V2_SCHEMA.is_file()
    copies = [
        p
        for p in ROOT.rglob("*me-contract*")
        if not {".venv", "vendor", ".git"} & set(p.relative_to(ROOT).parts)
    ]
    assert copies == []


@pytest.mark.concept("ME-18-A1")
@pytest.mark.parametrize("vector", [pytest.param(None, id="base"), *vectors("valid")])
def test_every_valid_kit_declaration_is_read_and_served(vector: dict[str, Any] | None) -> None:
    module = parse_module(declaration(vector), catalog(PROBE))
    assert module.api == 2  # noqa: PLR2004
    assert module.supported
    assert module.module == "papaia-probe"
    # Address, base path and audience come from the catalog entry and nowhere else.
    ep = module.endpoint
    assert (ep.scheme, ep.service, ep.port, ep.base_path) == ("http", "probe-api", 8443, "/api/me")
    assert ep.audience == "papaia-probe"
    assert module.exposes == "probe.me"


@pytest.mark.concept("ME-18-A2")
@pytest.mark.parametrize("vector", vectors("invalid", "render_refuses"))
def test_every_invalid_kit_declaration_is_refused_at_its_place(vector: dict[str, Any]) -> None:
    with pytest.raises(DeclarationError) as caught:
        parse_module(declaration(vector), catalog(PROBE))
    assert vector["error_at"] in caught.value.pointers


@pytest.mark.concept("ME-18-A2")
def test_a_refused_declaration_names_file_and_place_and_leaves_the_others(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    bad = declaration({"set": {"/groups/0/data_class": "secret"}})
    bad["module"] = "papaia-bad"
    bad["exposes"] = "bad.me"
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"modules": [declaration(), bad]}), encoding="utf-8")
    entries = (PROBE, me_entry("bad.me", "http://bad:8080/api/me", "papaia-bad"))
    with caplog.at_level(logging.WARNING):
        reg = load_registry(path, catalog(*entries))
    assert [m.module for m in reg.modules] == ["papaia-probe"]
    assert reg.rejected == ("papaia-bad",)
    assert "registry.json" in caplog.text
    assert "/groups/0/data_class" in caplog.text


@pytest.mark.concept("ME-18-A3")
def test_v1_and_v2_modules_are_served_side_by_side() -> None:
    reg = parse_registry({"modules": [v1_flow(), declaration()]}, catalog(PROBE))
    assert [(m.module, m.api, m.supported) for m in reg.modules] == [
        ("flow", 1, True),
        ("papaia-probe", 2, True),
    ]
    probe = reg.modules[1]
    settings = probe.group("notifications")
    assert settings is not None and settings.writable
    memory = probe.group("memory")
    assert memory is not None
    assert memory.collection and memory.role == "memory" and memory.delete_all
    assert memory.operations == ("create", "update", "delete")
    origin = next(f for f in memory.fields if f.key == "origin")
    assert not origin.editable
    text = next(f for f in memory.fields if f.key == "text")
    assert text.content and text.max_length == 2000  # noqa: PLR2004


def _reachability(module: str, entry: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """A declaration whose settings group claims the role `reachability`, and its entry."""
    raw = declaration()
    raw["module"] = module
    raw["exposes"] = entry
    raw["groups"][0]["role"] = "reachability"
    return raw, me_entry(entry, f"http://{module}:8080/api/me", module)


@pytest.mark.concept("ME-07-A2")
def test_two_reachability_declarations_stop_the_render_naming_both_modules() -> None:
    first, first_entry = _reachability("papaia-first", "first.me")
    second, second_entry = _reachability("papaia-second", "second.me")
    with pytest.raises(RoleConflictError) as caught:
        parse_registry({"modules": [first, second]}, catalog(first_entry, second_entry))
    message = str(caught.value)
    assert "reachability" in message
    assert "papaia-first" in message and "papaia-second" in message
    assert caught.value.modules == ("papaia-first", "papaia-second")


@pytest.mark.concept("ME-07-A2")
def test_one_reachability_declaration_is_read() -> None:
    first, first_entry = _reachability("papaia-first", "first.me")
    reg = parse_registry({"modules": [first, declaration()]}, catalog(first_entry, PROBE))
    assert [m.module for m in reg.modules] == ["papaia-first", "papaia-probe"]


@pytest.mark.concept("ME-07-A2")
def test_a_registry_with_two_reachability_declarations_keeps_the_last_valid_state(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first, first_entry = _reachability("papaia-first", "first.me")
    second, second_entry = _reachability("papaia-second", "second.me")
    registry = tmp_path / "registry.json"
    services = tmp_path / "services.json"
    registry.write_text(json.dumps({"modules": [first]}), encoding="utf-8")
    services.write_text(json.dumps(catalog_doc(first_entry, second_entry)), encoding="utf-8")
    cache = RegistryCache(registry, services)
    assert [m.module for m in cache.get().modules] == ["papaia-first"]
    registry.write_text(json.dumps({"modules": [first, second]}), encoding="utf-8")
    with caplog.at_level(logging.ERROR, logger="app.core.registry"):
        assert [m.module for m in cache.get().modules] == ["papaia-first"]
    assert "registry.json refused" in caplog.text
    assert "papaia-first and papaia-second" in caplog.text
    # Read without a last valid state, such a registry shows no module at all.
    assert load_registry(registry, catalog(first_entry, second_entry)).modules == ()


@pytest.mark.concept("ME-18-A4")
def test_a_newer_generation_is_shown_read_only_with_its_reason() -> None:
    raw = declaration({"set": {"/api": 3}})
    raw["groups"][0]["settings"][0]["type"] = "colour"
    module = parse_module(raw, catalog(PROBE))
    assert module.api == 3 and not module.supported  # noqa: PLR2004
    assert module.endpoint.audience == "papaia-probe"
    assert not any(g.writable for g in module.groups)
    assert module.read_only_reason == "newer_contract"


# -- which modules exist comes from the catalog ---------------------------------------


@pytest.mark.concept("ME-17")
def test_a_catalog_entry_without_declaration_does_not_appear() -> None:
    other = me_entry("other.me", "http://other:8080/api/me", "papaia-other")
    reg = parse_registry({"modules": [declaration()]}, catalog(PROBE, other))
    assert [m.module for m in reg.modules] == ["papaia-probe"]
    assert reg.rejected == ()


@pytest.mark.concept("ME-17")
@pytest.mark.parametrize(
    "entries",
    [
        pytest.param((), id="no-entry"),
        pytest.param(
            (me_entry("probe.me", "http://probe-api:8443/api", "papaia-probe", kind="rest"),),
            id="entry-of-another-kind",
        ),
    ],
)
def test_a_declaration_without_its_me_entry_does_not_appear(
    entries: tuple[dict[str, Any], ...],
) -> None:
    reg = parse_registry({"modules": [declaration()]}, catalog(*entries))
    assert reg.modules == ()
    assert reg.rejected == ("papaia-probe",)


@pytest.mark.concept("ME-17")
def test_an_entry_of_another_module_is_refused() -> None:
    foreign = me_entry("probe.me", "http://other:8080/api/me", "papaia-other")
    with pytest.raises(DeclarationError) as caught:
        parse_module(declaration(), catalog(foreign))
    assert caught.value.pointers == ("/exposes",)
    reg = parse_registry({"modules": [declaration()]}, catalog(foreign))
    assert reg.modules == ()
    assert reg.rejected == ("papaia-probe",)


@pytest.mark.concept("ME-17")
def test_an_entry_of_a_core_profile_is_taken_as_declared() -> None:
    core = me_entry(
        "probe.me", "http://probe-api:8443/api/me", "papaia-probe", provider="core:base"
    )
    assert parse_module(declaration(), catalog(core)).exposes == "probe.me"


@pytest.mark.concept("ME-17")
def test_two_declarations_cannot_name_the_same_entry(caplog: pytest.LogCaptureFixture) -> None:
    core = me_entry(
        "probe.me", "http://probe-api:8443/api/me", "papaia-probe", provider="core:base"
    )
    second = declaration()
    second["module"] = "papaia-second"
    with caplog.at_level(logging.WARNING):
        reg = parse_registry({"modules": [declaration(), second]}, catalog(core))
    assert [m.module for m in reg.modules] == ["papaia-probe"]
    assert reg.rejected == ("papaia-second",)
    assert "/exposes" in caplog.text


@pytest.mark.concept("ME-17")
def test_without_a_catalog_no_v2_module_appears() -> None:
    reg = parse_registry({"modules": [v1_flow(), declaration()]}, None)
    assert [m.module for m in reg.modules] == ["flow"]


@pytest.mark.concept("ME-17")
def test_a_stopped_module_is_listed_but_not_running() -> None:
    stopped = me_entry("probe.me", "http://probe-api:8443/api/me", "papaia-probe", state="stopped")
    (module,) = parse_registry({"modules": [declaration()]}, catalog(stopped)).modules
    assert not module.running


@pytest.mark.concept("ME-17-A1")
def test_a_new_module_appears_without_a_restart(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    services = tmp_path / "services.json"
    registry.write_text(json.dumps({"modules": [declaration()]}), encoding="utf-8")
    services.write_text(json.dumps(catalog_doc(PROBE)), encoding="utf-8")
    now = [1000.0]
    cache = RegistryCache(registry, services, clock=lambda: now[0])
    assert [m.module for m in cache.get().modules] == ["papaia-probe"]

    second = declaration()
    second["module"] = "papaia-second"
    second["exposes"] = "second.me"
    registry.write_text(json.dumps({"modules": [declaration(), second]}), encoding="utf-8")
    entry = me_entry("second.me", "http://second:8080/api/me", "papaia-second")
    services.write_text(json.dumps(catalog_doc(PROBE, entry)), encoding="utf-8")
    now[0] += 30
    assert [m.module for m in cache.get().modules] == ["papaia-probe", "papaia-second"]


@pytest.mark.concept("ME-18-A2")
def test_an_invalid_registry_file_keeps_the_last_valid_state(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    services = tmp_path / "services.json"
    registry.write_text(json.dumps({"modules": [declaration()]}), encoding="utf-8")
    services.write_text(json.dumps(catalog_doc(PROBE)), encoding="utf-8")
    cache = RegistryCache(registry, services)
    assert len(cache.get().modules) == 1
    registry.write_text("{not json: [", encoding="utf-8")
    assert [m.module for m in cache.get().modules] == ["papaia-probe"]


# -- runtime only narrows (ME-18-A5) ----------------------------------------------------


@pytest.mark.concept("ME-18-A5")
@pytest.mark.parametrize("vector", [pytest.param(v, id=v["name"]) for v in VECTORS["runtime"]])
def test_runtime_entries_follow_the_kit_vectors(vector: dict[str, Any]) -> None:
    f = parse_field(vector["field"], "probe")
    g = Group("g", {"en": "G"}, {}, "personal", False, False, (f,))
    _fields, dropped = narrow(g, {vector["entry"]: {f.key: vector["value"]}})
    assert (f.key in dropped) == (vector["expect"] == "drop")


@pytest.mark.concept("ME-18-A5")
def test_a_widening_runtime_entry_makes_the_group_read_only() -> None:
    module = parse_module(declaration(), catalog(PROBE))
    g = module.group("notifications")
    assert g is not None
    view = GroupView(module, g, g.fields, "ok", values={}, etag='"n-1"', dropped=("level",))
    assert not view.writable
    assert GroupView(module, g, g.fields, "ok", values={}, etag='"n-1"').writable


# -- the v2 client: conflicts, idempotency, results -------------------------------------


class Keeper:
    async def module_token(self, _session: Session, audience: str) -> str:
        return f"token-for-{audience}"


class Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def __call__(self, record: logging.LogRecord) -> bool:
        self.rows.append(json.loads(record.getMessage()))
        return False


def session() -> Session:
    now = dt.datetime.now(dt.UTC).timestamp()
    return Session(
        id="s",
        sub="p-1",
        name="P",
        created=now,
        seen=now,
        auth_time=int(now),
        refresh_token="r",
        access_token="a",
        access_expires_at=now + 300,
    )


def call(
    world: World,
    answer: Callable[[httpx.Request], httpx.Response],
    act: Callable[[ModuleClient, Session], Any],
) -> tuple[Any, list[httpx.Request], list[dict[str, Any]]]:
    sent: list[httpx.Request] = []
    rows = Rows()
    audit_log = logging.getLogger("papaia.audit")
    level = audit_log.level
    audit_log.setLevel(logging.INFO)
    audit_log.addFilter(rows)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return answer(request)

    async def go() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = ModuleClient(
                world.settings,
                http,
                Keeper(),  # type: ignore[arg-type]
                audit=AuditLog("papaia-me"),
            )
            return await act(client, session())

    try:
        result = asyncio.run(go())
    finally:
        audit_log.removeFilter(rows)
        audit_log.setLevel(level)
    return result, sent, rows.rows


def probe() -> Any:
    return parse_module(declaration(), catalog(PROBE))


def reply(status: int, body: dict[str, Any], **headers: str) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers)


VALUES = {"mute": True, "digest": "off", "level": 2}


@pytest.mark.concept("MF-41")
def test_a_v2_write_carries_if_match_an_idempotency_key_and_a_correlation_id(
    world: World,
) -> None:
    module = probe()
    g = module.group("notifications")
    answer = {"etag": '"n-4"', "values": VALUES, "operation_id": "op-7c41", "undo_token": "u-1"}
    result, sent, rows = call(
        world,
        lambda _r: reply(200, answer, ETag='"n-4"'),
        lambda c, s: c.put_group(s, module, g, dict(VALUES), '"n-3"'),
    )
    (request,) = sent
    assert request.method == "PUT"
    assert request.url == "http://probe-api:8443/api/me/notifications"
    assert request.headers["if-match"] == '"n-3"'
    assert UUID_SF.match(request.headers["idempotency-key"])
    correlation = request.headers["x-papaia-correlation-id"]
    assert result.status == "ok"
    assert (result.operation_id, result.undo_token, result.etag) == ("op-7c41", "u-1", '"n-4"')
    # One audit row per write, with the id the module received and without values.
    (row,) = rows
    prepare_row(row, 1)
    assert row["correlation_id"] == correlation
    assert (row["role"], row["result"], row["sub"]) == ("caller", "allowed", "p-1")
    assert row["catalog_id"] == "probe.me"
    assert_values_absent(row, ("digest", "mute"))


@pytest.mark.concept("MF-41")
def test_the_form_key_is_sent_as_given_and_must_be_a_uuid(world: World) -> None:
    module = probe()
    g = module.group("notifications")
    key = "3b2c4d5e-6f70-4b8c-9dae-1f203b4c5d6e"
    _result, sent, _rows = call(
        world,
        lambda _r: reply(200, {"etag": '"n-4"', "values": VALUES, "operation_id": "op-1"}),
        lambda c, s: c.put_group(s, module, g, dict(VALUES), '"n-3"', idempotency_key=key),
    )
    assert sent[0].headers["idempotency-key"] == f'"{key}"'
    with pytest.raises(ValueError, match="Idempotency-Key"):
        call(
            world,
            lambda _r: reply(200, {}),
            lambda c, s: c.put_group(s, module, g, dict(VALUES), '"n-3"', idempotency_key="x"),
        )


@pytest.mark.concept("MF-41")
@pytest.mark.parametrize(
    ("status", "body", "expected", "etag"),
    [
        (412, {"status": 412, "code": "stale", "etag": '"n-3"'}, "stale", '"n-3"'),
        (428, {"status": 428, "code": "precondition_required"}, "stale", None),
        (409, {"status": 409, "code": "conflict"}, "conflict", None),
        (409, {"status": 409, "code": "undo_expired"}, "undo_expired", None),
        (403, {"status": 403, "code": "step_up_required", "max_age": 300}, "step_up", None),
    ],
)
def test_conflicts_are_told_apart(
    world: World, status: int, body: dict[str, Any], expected: str, etag: str | None
) -> None:
    module = probe()
    g = module.group("notifications")
    result, _sent, rows = call(
        world,
        lambda _r: reply(status, body, **{"Content-Type": "application/problem+json"}),
        lambda c, s: c.put_group(s, module, g, dict(VALUES), '"n-2"'),
    )
    assert result.status == expected
    assert result.etag == etag
    (row,) = rows
    assert row["result"] == "denied"


@pytest.mark.concept("MF-41")
def test_read_only_fields_are_never_sent(world: World) -> None:
    raw = declaration({"set": {"/groups/0/settings/5/editable": False}})
    module = parse_module(raw, catalog(PROBE))
    g = module.group("notifications")
    assert g is not None
    values = {**VALUES, "signature": "x"}
    _result, sent, _rows = call(
        world,
        lambda _r: reply(200, {"etag": '"n-4"', "values": VALUES, "operation_id": "op-1"}),
        lambda c, s: c.put_group(s, module, g, values, '"n-3"'),
    )
    assert "signature" not in json.loads(sent[0].content)


@pytest.mark.concept("MF-41")
def test_delete_all_answers_its_receipt(world: World) -> None:
    module = probe()
    g = module.group("memory")
    result, sent, rows = call(
        world,
        lambda _r: reply(200, {"operation_id": "op-7c43", "receipt_id": "rcpt-2b91", "deleted": 4}),
        lambda c, s: c.delete_all(s, module, g, '"m-12"'),
    )
    (request,) = sent
    assert (request.method, request.url.path) == ("POST", "/api/me/memory/delete_all")
    assert request.headers["if-match"] == '"m-12"'
    assert UUID_SF.match(request.headers["idempotency-key"])
    assert (result.status, result.receipt_id, result.deleted) == ("ok", "rcpt-2b91", 4)
    assert rows[0]["effect"] == "delete"


@pytest.mark.concept("MF-41")
def test_undo_sends_the_token_once(world: World) -> None:
    module = probe()
    result, sent, _rows = call(
        world,
        lambda _r: reply(200, {"operation_id": "op-7c44"}),
        lambda c, s: c.undo(s, module, "u7d0Qm2xR4pL9sV1"),
    )
    (request,) = sent
    assert (request.method, request.url.path) == ("POST", "/api/me/undo")
    assert json.loads(request.content) == {"undo_token": "u7d0Qm2xR4pL9sV1"}
    assert UUID_SF.match(request.headers["idempotency-key"])
    assert (result.status, result.operation_id) == ("ok", "op-7c44")


@pytest.mark.concept("MF-41")
def test_a_stopped_module_is_not_called(world: World) -> None:
    stopped = me_entry("probe.me", "http://probe-api:8443/api/me", "papaia-probe", state="stopped")
    (module,) = parse_registry({"modules": [declaration()]}, catalog(stopped)).modules
    view, sent, _rows = call(
        world,
        lambda _r: reply(200, {}),
        lambda c, s: c.read(s, module, dt.date.today()),
    )
    assert sent == []
    assert view.state == "unreachable"


@pytest.mark.concept("ME-18-A3")
def test_a_v2_module_is_read_with_its_collections(world: World) -> None:
    module = probe()
    page: dict[str, Any] = {"etag": '"m-12"', "items": [], "next_page_token": None}
    answers: dict[str, dict[str, Any]] = {
        "/api/me": {
            "contract": 2,
            "module": "papaia-probe",
            "groups": {
                "notifications": {"etag": '"n-3"', "values": {"mute": False, "level": 2}},
                "reminders": {"etag": '"r-1"', "count": 0},
                "memory": {"etag": '"m-12"', "count": 0},
            },
        },
        "/api/me/reminders/items": {**page, "etag": '"r-1"'},
        "/api/me/memory/items": page,
    }
    view, sent, rows = call(
        world,
        lambda r: reply(200, answers[r.url.path]),
        lambda c, s: c.read(s, module, dt.date.today()),
    )
    assert view.state == "ok"
    notifications = next(g for g in view.groups if g.group.id == "notifications")
    assert notifications.writable and notifications.values is not None
    assert notifications.values["level"] == 2  # noqa: PLR2004
    assert all("x-papaia-correlation-id" in r.headers for r in sent)
    assert rows == []  # reading writes no audit row of the caller


@pytest.mark.concept("ME-18-A3")
@pytest.mark.parametrize("data_class", ["partner_contact", "employee", "professional_secret"])
def test_the_eight_level_scale_has_a_title_from_the_kit(data_class: str) -> None:
    title = data_class_title(data_class)
    assert title["de"] and title["en"]
    assert title["en"] != data_class


# -- the pages with a version 2 module -------------------------------------------------


def _tasks_declaration() -> dict[str, Any]:
    """A writable collection whose item fields are all form fields."""
    raw = declaration()
    raw["groups"] = [
        {
            "id": "tasks",
            "kind": "collection",
            "title": {"de": "Aufgaben", "en": "Tasks"},
            "data_class": "personal",
            "item": {
                "fields": [
                    {
                        "key": "label",
                        "type": "text",
                        "max_length": 80,
                        "title": {"de": "Bezeichnung", "en": "Label"},
                    },
                    {
                        "key": "until",
                        "type": "date",
                        "max_days": 90,
                        "title": {"de": "Bis", "en": "Until"},
                    },
                ]
            },
            "operations": ["create", "update", "delete"],
        }
    ]
    return raw


def _probe_pages(world: World) -> StandInModule:
    """The probe module of version 2 with the tasks collection, wired into the pages."""
    probe_api = StandInModule(
        idp=world.idp,
        audience="papaia-probe",
        base_path="/api/me",
        groups={"tasks": {}},
        collections={"tasks"},
        contract=2,
    )
    world.net.add("probe-api", probe_api.app())
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"].append(_tasks_declaration())
    path.write_text(json.dumps(raw), encoding="utf-8")
    (world.config_dir / "platform").mkdir()
    (world.config_dir / "platform" / "services.json").write_text(
        json.dumps(catalog_doc(PROBE)), encoding="utf-8"
    )
    return probe_api


def _create_task(world: World, form_key: str | None) -> tuple[httpx.Response, str]:
    """Sign in, open the tasks page and send its create form; the answer and the key sent."""
    until = (dt.date.today() + dt.timedelta(days=7)).isoformat()
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        page = client.get("/m/papaia-probe/tasks")
        assert page.status_code == 200
        assert 'action="/m/papaia-probe/tasks/items"' in page.text
        key = form_key or hidden(page.text, "_idempotency")
        answer = client.post(
            "/m/papaia-probe/tasks/items",
            data={
                "csrf_token": csrf(client, "/m/papaia-probe/tasks"),
                "_idempotency": key,
                "tasks.label": "Bericht",
                "tasks.until": until,
            },
        )
    return answer, key


@pytest.mark.concept("ME-18-A3")
@pytest.mark.parametrize("older_key", [None, "tok3n_0f_an-older-form"], ids=["page", "older"])
def test_an_item_is_created_in_a_v2_collection_from_its_page(
    world: World, older_key: str | None
) -> None:
    probe_api = _probe_pages(world)
    # A form rendered before the key became a UUID still saves, with a fresh key.
    r, form_key = _create_task(world, older_key)
    assert r.status_code == 303, r.text
    (post,) = [s for s in probe_api.seen if s.method == "POST"]
    assert post.path == "/api/me/tasks/items"
    assert json.loads(post.body)["label"] == "Bericht"
    assert UUID_SF.match(post.headers["idempotency-key"])
    # The page's own key is sent: a second submission of the same form is the same request.
    assert (post.headers["idempotency-key"] == f'"{form_key}"') is (older_key is None)


@pytest.mark.concept("MF-41")
@pytest.mark.parametrize(
    ("code", "text"),
    [
        ("conflict", "Laden Sie die Seite neu"),
        ("undo_expired", "Rückgängig ist nicht mehr möglich"),
    ],
)
def test_a_refused_v2_write_tells_what_to_do(world: World, code: str, text: str) -> None:
    probe_api = _probe_pages(world)
    probe_api.create_refusal = (409, code)
    r, _key = _create_task(world, None)
    assert r.status_code == 409  # noqa: PLR2004
    assert text in r.text
    assert "abgelehnt" not in r.text
