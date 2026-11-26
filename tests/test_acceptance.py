"""The stack-agnostic suites of tests/acceptance (ME-19-A1, ME-31-A1, TS-15 rule 2).

Both suites take only addresses and test persons. Here they run against a stub
stack (the area with stand-in modules and a stand-in provider): green against
modules that keep the contract, red against a module that breaks it.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from acceptance.me_suite import Person, run_me_suite
from acceptance.module_check import ModuleTarget, check_module, main
from app.core.registry import Declaration, parse_declaration
from app.main import create_app
from conftest import PUBLIC_URL, World
from standins.idp import CLIENT_ID, ISSUER, PASSWORDS, PEOPLE, IdP
from standins.module import StandInModule
from standins.net import Hosts

FIXTURES = Path(__file__).parent / "fixtures"
FLOW_URL = "http://flow-api:8444/api/v1/me/settings"
ANNA = PEOPLE["anna"].sub


def declaration(name: str) -> Declaration:
    registry = yaml.safe_load((FIXTURES / "registry.yaml").read_text(encoding="utf-8"))
    entry = next(m for m in registry["modules"] if m["module"] == name)
    return parse_declaration(entry)


def person_token(idp: IdP, audience: str, *, signed_in_ago: int = 0) -> str:
    now = int(time.time())
    return idp.sign(
        {
            "iss": ISSUER,
            "sub": ANNA,
            "aud": audience,
            "azp": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "auth_time": now - signed_in_ago,
        }
    )


def flow_module(idp: IdP, **change: Any) -> StandInModule:
    values: dict[str, Any] = {
        "idp": idp,
        "audience": "flow",
        "base_path": "/api/v1/me/settings",
        "style": "flow",
        "groups": {
            "notifications": {"channels": ["mail"], "quiet_hours": False, "digest": "off"},
            "deputies": {},
        },
        "collections": {"deputies"},
        "sensitive": {"deputies"},
        "fresh_export": True,
        "item_keys": {"deputies": {"delegate", "folder", "until"}},
    }
    values.update(change)
    module = StandInModule(**values)
    # The test person holds one deputy, so the item operations can be checked.
    module.items[(ANNA, "deputies")] = [
        {"id": "i1", "state": "active", "fields": {"delegate": "p-ben", "until": "2099-01-01"}}
    ]
    module.people["p-ben"] = "Ben Muster"
    return module


def run_check(idp: IdP, app: Any, decl: Declaration, url: str = FLOW_URL) -> Any:
    target = ModuleTarget(
        url=url,
        declaration=decl,
        token=person_token(idp, decl_audience(decl)),
        stale_token=person_token(idp, decl_audience(decl), signed_in_ago=3600),
    )
    with TestClient(app, base_url=url) as client:
        return check_module(client, target)


def decl_audience(decl: Declaration) -> str:
    return {"flow": "flow", "assist": "assist-api", "probe": "probe"}[decl.module]


def failed(result: Any) -> set[str]:
    return {f"{c.group}/{c.name}" for c in result.failed}


# -- ME-19-A1: the conformance program for a module API ----------------------------------


def test_module_check_passes_against_a_module_that_keeps_the_contract() -> None:
    idp = IdP()
    result = run_check(idp, flow_module(idp).app(), declaration("flow"))
    assert result.ok, [c for c in result.failed]
    names = {f"{c.group}/{c.name}" for c in result.cases}
    # Every declared group is read, each operation is checked with its contract form,
    # including conflict, field error and fresh sign-in.
    assert {
        "module/read",
        "module/unauthorized",
        "notifications/replace",
        "notifications/conflict",
        "notifications/precondition",
        "notifications/field-error",
        "deputies/items",
        "deputies/conflict",
        "deputies/precondition",
        "deputies/field-error",
        "deputies/fresh-login",
        "data/summary",
        "data/export-fresh-login",
    } <= names


def test_module_check_passes_against_a_second_module() -> None:
    idp = IdP()
    assist = StandInModule(
        idp=idp,
        audience="assist-api",
        base_path="/api/v1/me/personal-settings",
        style="assist",
        groups={
            "assistant": {
                "name": "Fido",
                "proactivity": 2,
                "topics": ["mail"],
                "focus_time": None,
                "holiday": None,
            }
        },
        fresh_export=True,
    )
    result = run_check(
        idp,
        assist.app(),
        declaration("assist"),
        url="http://assist-api:8000/api/v1/me/personal-settings",
    )
    assert result.ok, [c for c in result.failed]


def test_module_check_fails_when_a_stale_version_is_not_refused() -> None:
    idp = IdP()
    inner = flow_module(idp).app()

    async def drops_if_match(scope: Any, receive: Any, send: Any) -> None:
        # A faulty module: it ignores If-Match and answers as if none was sent.
        if scope["type"] == "http":
            scope = dict(scope)
            scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"if-match"]
        await inner(scope, receive, send)

    result = run_check(idp, drops_if_match, declaration("flow"))
    assert not result.ok
    assert {"notifications/conflict", "deputies/conflict"} <= failed(result)


def test_module_check_fails_when_an_unknown_key_is_saved() -> None:
    idp = IdP()
    module = flow_module(idp, raw_write=b'{"values": {}, "etag": "\\"v-9\\""}')
    result = run_check(idp, module.app(), declaration("flow"))
    assert "notifications/field-error" in failed(result)


def test_module_check_fails_without_a_fresh_sign_in() -> None:
    idp = IdP()
    module = flow_module(idp, step_up_window=10**9, fresh_export=False)
    result = run_check(idp, module.app(), declaration("flow"))
    assert {"deputies/fresh-login", "data/export-fresh-login"} <= failed(result)


def test_module_check_fails_on_a_read_outside_the_contract() -> None:
    idp = IdP()
    module = flow_module(idp, raw_body=b'{"groups": []}')
    result = run_check(idp, module.app(), declaration("flow"))
    assert "module/read" in failed(result)


def test_module_check_holds_version_2_to_the_kit_schema() -> None:
    """A module that declares version 2 but answers in the shapes of version 1 fails."""
    idp = IdP()
    decl = parse_declaration(
        {
            "personal_settings": {
                "api": 2,
                "module": "probe",
                "title": {"de": "Probe", "en": "Probe"},
                "exposes": "probe.me",
                "data": {
                    "summary": "/api/v1/me/data/summary",
                    "export": "/api/v1/me/data/export",
                    "erasure": "none",
                    "categories": [{"id": "settings", "erasure": "none"}],
                },
                "groups": [
                    {
                        "id": "answers",
                        "title": {"de": "Antworten", "en": "Answers"},
                        "data_class": "personal",
                        "settings": [
                            {
                                "key": "detail",
                                "type": "boolean",
                                "default": False,
                                "title": {"de": "Ausführlich", "en": "Detailed"},
                            }
                        ],
                    }
                ],
            }
        }
    )
    module = StandInModule(
        idp=idp,
        audience="probe",
        base_path="/api/me",
        groups={"answers": {"detail": False}},
        contract=2,
    )
    result = run_check(idp, module.app(), decl, url="http://probe:8080/api/me")
    assert {"answers/replace", "answers/conflict"} <= failed(result)
    v2 = StandInModule(
        idp=idp,
        audience="probe",
        base_path="/api/me",
        groups={"answers": {"detail": False}},
        contract=2,
        v2_shapes=True,
        fresh_export=True,
    )
    result = run_check(idp, v2.app(), decl, url="http://probe:8080/api/me")
    assert result.ok, [c for c in result.failed]


def test_module_check_cli_ends_with_failed_and_never_prints_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    declaration_file = tmp_path / "personal-settings.yaml"
    registry = yaml.safe_load((FIXTURES / "registry.yaml").read_text(encoding="utf-8"))
    entry = next(m for m in registry["modules"] if m["module"] == "docs")
    declaration_file.write_text(yaml.safe_dump({"personal_settings": entry}), encoding="utf-8")
    idp = IdP()
    token = person_token(idp, "papaia-docs")
    monkeypatch.setenv("PAPAIA_ME_TOKEN", token)
    monkeypatch.setenv("PAPAIA_ME_STALE_TOKEN", token)
    junit = tmp_path / "junit.xml"
    # Nothing listens there: every case fails, and the program says so.
    code = main(
        [
            "--url",
            "http://127.0.0.1:9/api/v1/me/settings",
            "--declaration",
            str(declaration_file),
            "--junit",
            str(junit),
            "--timeout",
            "0.5",
        ]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "failed" in out
    # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
    assert token not in out
    assert token not in junit.read_text(encoding="utf-8")


def test_module_check_cli_refuses_a_missing_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PAPAIA_ME_TOKEN", raising=False)
    declaration_file = tmp_path / "d.yaml"
    declaration_file.write_text("{}", encoding="utf-8")
    assert main(["--url", FLOW_URL, "--declaration", str(declaration_file)]) == 2


# -- ME-31-A1: the area in a stack, driven like a browser without scripts ------------------


@pytest.fixture
def stack(world: World) -> Iterator[Hosts]:
    app = create_app(world.settings, transport=world.net)
    with (
        TestClient(app, base_url=PUBLIC_URL) as me,
        TestClient(world.idp.app(), base_url="http://idp.test") as idp,
    ):
        yield Hosts({"me.test": me, "idp.test": idp})


def test_me_suite_passes_in_a_stub_stack(stack: Hosts) -> None:
    with httpx.Client(transport=stack) as browser:
        result = run_me_suite(browser, PUBLIC_URL, [Person("anna", PASSWORDS["anna"])])
    assert result.ok, [c for c in result.failed]
    names = {f"{c.group}/{c.name}" for c in result.cases}
    assert {
        "anna/sign-in",
        "anna/overview",
        "anna/flow.notifications read",
        "anna/flow.notifications save",
        "anna/assist.assistant read",
        "anna/assist.assistant save",
        "anna/flow.deputies read",
        "anna/export",
        "anna/sign-out",
    } <= names


def test_me_suite_fails_when_a_module_breaks_its_answers(world: World, stack: Hosts) -> None:
    world.assist.reject = {"name": "not_allowed"}
    with httpx.Client(transport=stack) as browser:
        result = run_me_suite(browser, PUBLIC_URL, [Person("anna", PASSWORDS["anna"])])
    assert not result.ok
    assert "anna/assist.assistant save" in failed(result)


def test_me_suite_fails_with_a_wrong_password(stack: Hosts) -> None:
    with httpx.Client(transport=stack) as browser:
        result = run_me_suite(browser, PUBLIC_URL, [Person("anna", "not-the-password")])
    assert not result.ok
    assert "anna/sign-in" in failed(result)
    # Without a session nothing else can pass; the suite stops for this person.
    assert {f"{c.group}/{c.name}" for c in result.cases} == {"anna/sign-in"}


def test_me_suite_fails_when_the_area_does_not_answer() -> None:
    with httpx.Client(transport=Hosts({})) as browser:
        result = run_me_suite(browser, PUBLIC_URL, [Person("anna", PASSWORDS["anna"])])
    assert [f"{c.group}/{c.name}" for c in result.failed] == ["anna/reachable"]
