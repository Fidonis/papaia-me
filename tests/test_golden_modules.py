"""Replay of the answers Flow and Assist recorded on their own routes (contract 3).

tests/golden/<module>/ holds copies of the modules' recorded exchanges and of
their declarations; scripts/check_golden.py checks the copies against the
digests and source states pinned in tests/golden/<module>/PIN. Each test
lets the area's module client meet one recorded exchange: the request the
area sends must be the one the module recorded, and the area must understand
the recorded answer. Recorded by the modules over their
own test apps, not on a live system.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from app.auth.session import Session
from app.core.fields import from_module
from app.core.modules import QUERY_MIN, GroupView, Item, ModuleClient, Person
from app.core.registry import Module, load_registry, parse_module
from conftest import World

GOLDEN = Path(__file__).parent / "golden"
TODAY = dt.datetime.now(dt.UTC).date()
_DAY = re.compile(r"<today\+(\d+)>")
_ITEM = re.compile(r"<item-(\d+)>")


def fill(text: str) -> str:
    """Put real values for the placeholders of Flow's recordings (its README)."""
    text = _DAY.sub(lambda m: (TODAY + dt.timedelta(days=int(m.group(1)))).isoformat(), text)
    return _ITEM.sub(lambda m: f"item-{m.group(1)}", text)


def exchange(module: str, name: str) -> dict[str, Any]:
    raw = (GOLDEN / module / f"{name}.json").read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(fill(raw))
    return loaded


def declaration(module: str) -> Module:
    name = {"flow": "papaia-app.yaml", "assist": "personal-settings.yaml"}[module]
    raw = yaml.safe_load((GOLDEN / module / name).read_text(encoding="utf-8"))
    return parse_module(raw["personal_settings"])


class Keeper:
    async def module_token(self, _session: Session, audience: str) -> str:
        return f"token-for-{audience}"


class Replay:
    """Answers each request with the next recorded exchange and keeps what was sent."""

    def __init__(self, module: str, *names: str) -> None:
        self.queue = [exchange(module, n) for n in names]
        self.sent: list[tuple[dict[str, Any], httpx.Request]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        recorded = self.queue.pop(0)
        self.sent.append((recorded, request))
        headers = {k: v for k, v in recorded["headers"].items() if k != "content-length"}
        return httpx.Response(
            recorded["status"], headers=headers, content=json.dumps(recorded["body"]).encode()
        )

    def check(self) -> None:
        """Every request is the one the module recorded: method, path, body, headers."""
        assert self.queue == []
        for recorded, request in self.sent:
            want = recorded["request"]
            assert request.method == want["method"]
            assert request.url.raw_path.decode() == want["path"]
            sent_body = json.loads(request.content) if request.content else None
            assert sent_body == want.get("body")
            names = {k.lower() for k in want.get("headers", {})}
            for name in names:
                assert name in request.headers, name
            if "if-match" in names:
                assert request.headers["if-match"] == want["headers"].get(
                    "if-match", want["headers"].get("If-Match")
                )


def run(world: World, replay: Replay, call: Callable[[ModuleClient, Session], Any]) -> Any:
    async def go() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(replay)) as http:
            client = ModuleClient(world.settings, http, Keeper())  # type: ignore[arg-type]
            return await call(client, session())

    result = asyncio.run(go())
    replay.check()
    return result


def session() -> Session:
    now = dt.datetime.now(dt.UTC).timestamp()
    return Session(
        id="s",
        sub="p",
        name="P",
        created=now,
        seen=now,
        auth_time=int(now),
        refresh_token="r",
        access_token="a",
        access_expires_at=now + 300,
    )


def group(view_groups: list[GroupView], gid: str) -> GroupView:
    return next(g for g in view_groups if g.group.id == gid)


def form_values(gv: GroupView, body: dict[str, Any]) -> dict[str, Any]:
    """The values as the area holds them after reading `body` from the module."""
    by_key = {f.key: f for f in gv.fields}
    return {k: from_module(by_key[k], v, TODAY) for k, v in body.items()}


# -- declarations -----------------------------------------------------------------------


@pytest.mark.concept("3.1")
@pytest.mark.parametrize("module", ["flow", "assist"])
def test_the_declaration_of_the_module_is_read_in_full(module: str) -> None:
    m = declaration(module)
    assert all(g.supported for g in m.groups)
    assert all(f.supported for g in m.groups for f in g.fields)


@pytest.mark.concept("3.1", "3.5")
def test_the_registry_the_core_renders_is_read() -> None:
    registry = load_registry(GOLDEN / "core" / "registry.yaml")
    assert registry.rejected == ()
    # The core's recording also renders sections of its own test add-ons.
    assert registry.module("assist") == declaration("assist")
    ids = [n.id for n in registry.not_connected]
    assert "chat" in ids and "identity" in ids
    assert all(n.title["de"] and n.title["en"] for n in registry.not_connected)


# -- Flow -------------------------------------------------------------------------------


@pytest.fixture
def flow() -> Module:
    return declaration("flow")


def read_flow(world: World, flow: Module) -> list[GroupView]:
    replay = Replay("flow", "get", "items")
    view = run(world, replay, lambda c, s: c.read(s, flow, TODAY))
    assert view.state == "ok"
    groups: list[GroupView] = view.groups
    return groups


@pytest.mark.concept("3.1", "3.3")
def test_flow_read_takes_every_group_and_the_deputy(world: World, flow: Module) -> None:
    groups = read_flow(world, flow)
    notifications, deputies = group(groups, "notifications"), group(groups, "deputies")
    assert (notifications.state, notifications.dropped) == ("ok", ())
    assert notifications.values is not None and notifications.values["channels"] == ["mail"]
    channels = next(f for f in notifications.fields if f.key == "channels")
    assert [o.value for o in channels.options or ()] == ["mail"]
    assert (deputies.state, deputies.dropped) == ("ok", ())
    folder = next(f for f in deputies.fields if f.key == "folder")
    assert [o.value for o in folder.options or ()] == ["/sales"]
    [item] = deputies.items or []
    assert (item.id, item.state, item.operations) == ("item-1", "active", ("end", "renew"))
    assert item.values["delegate"] == "P-xaver"
    assert item.display["delegate"] == "Xaver Ernst"
    assert item.etag


@pytest.mark.concept("3.2")
def test_flow_put_sends_the_recorded_body_and_understands_each_answer(
    world: World, flow: Module
) -> None:
    gv = group(read_flow(world, flow), "notifications")
    for name, status in [("put-200", "ok"), ("put-412", "stale")]:
        recorded = exchange("flow", name)
        values = form_values(gv, recorded["request"]["body"])
        etag = recorded["request"]["headers"]["if-match"]
        replay = Replay("flow", name)

        def put(c: ModuleClient, s: Session, v: dict[str, Any] = values, e: str = etag) -> Any:
            return c.put_group(s, flow, gv.group, v, e)

        result = run(world, replay, put)
        assert result.status == status
    replay = Replay("flow", "put-428")
    result = run(
        world,
        replay,
        lambda c, s: c._write(  # noqa: SLF001 - the area always sends If-Match; replay the answer
            s,
            flow,
            op="write",
            method="PUT",
            path="/api/v1/me/settings/notifications",
            body=exchange("flow", "put-428")["request"]["body"],
        ),
    )
    assert result.status == "stale"
    recorded = exchange("flow", "put-422")
    replay = Replay("flow", "put-422")
    result = run(
        world,
        replay,
        lambda c, s: c._write(  # noqa: SLF001 - values the area would refuse itself
            s,
            flow,
            op="write",
            method="PUT",
            path=recorded["request"]["path"],
            body=recorded["request"]["body"],
            if_match=recorded["request"]["headers"]["if-match"],
        ),
    )
    assert result.status == "invalid"
    assert result.errors == {
        "digest": "required",
        "channels": "invalid_choice",
        "mute_info": "invalid",
    }


@pytest.mark.concept("3.3", "3.6")
def test_flow_deputy_is_named_renewed_and_ended(world: World, flow: Module) -> None:
    gv = group(read_flow(world, flow), "deputies")
    recorded = exchange("flow", "item-create-201")
    body = recorded["request"]["body"]
    by_key = {f.key: f for f in gv.fields}
    # A person is written as its id; the area holds it as that id.
    values = {
        k: (v if by_key[k].type == "person" else from_module(by_key[k], v, TODAY))
        for k, v in body.items()
    }
    for name, status in [("item-create-403-step-up", "step_up"), ("item-create-201", "ok")]:
        replay = Replay("flow", name)
        key = exchange("flow", name)["request"]["headers"]["idempotency-key"]

        def create(c: ModuleClient, s: Session, k: str = key) -> Any:
            return c.create_item(s, flow, gv.group, values, fields=gv.fields, idempotency_key=k)

        result = run(world, replay, create)
        assert result.status == status
    [item] = gv.items or []
    item = Item(
        id=item.id,
        state=item.state,
        values=item.values,
        display=item.display,
        etag=exchange("flow", "item-renew-201")["request"]["headers"]["if-match"],
        operations=item.operations,
    )
    until = next(f for f in gv.fields if f.key == "until")
    renewed = exchange("flow", "item-renew-201")["request"]["body"]["until"]
    result = run(
        world,
        Replay("flow", "item-renew-201"),
        lambda c, s: c.operate_item(
            s,
            flow,
            gv.group,
            item,
            operation="renew",
            values={"until": from_module(until, renewed, TODAY)},
            fields=(until,),
        ),
    )
    assert result.status == "ok"
    ended = Item(
        id="item-2",
        state="active",
        values=item.values,
        display=item.display,
        etag=exchange("flow", "item-end-200")["request"]["headers"]["if-match"],
        operations=("end", "renew"),
    )
    result = run(
        world,
        Replay("flow", "item-end-200"),
        lambda c, s: c.operate_item(s, flow, gv.group, ended, operation="end", values={}),
    )
    assert result.status == "ok"


@pytest.mark.concept("3.6")
def test_flow_early_refusals_are_understood(world: World, flow: Module) -> None:
    view = run(world, Replay("flow", "get-401"), lambda c, s: c.read(s, flow, TODAY))
    assert view.state == "forbidden"
    recorded = exchange("flow", "item-create-409-conflict")
    deputies = next(g for g in flow.groups if g.id == "deputies")
    result = run(
        world,
        Replay("flow", "item-create-409-conflict"),
        lambda c, s: c._write(  # noqa: SLF001 - a key reused for another request
            s,
            flow,
            op="create",
            method="POST",
            path=recorded["request"]["path"],
            body=recorded["request"]["body"],
            idempotency_key=recorded["request"]["headers"]["idempotency-key"],
        ),
    )
    assert deputies.collection
    # Nothing was written; the person is told the step does not fit and reloads.
    assert result.status == "not_now"
    created = exchange("flow", "item-create-201")
    assert created["headers"]["location"] == "/api/v1/me/settings/deputies/items/item-1"


@pytest.mark.concept("3.3")
def test_flow_person_search_is_understood(world: World, flow: Module) -> None:
    deputies = next(g for g in flow.groups if g.id == "deputies")
    found = run(world, Replay("flow", "persons"), lambda c, s: c.persons(s, flow, deputies, "xa"))
    assert found.status == "ok"
    # Flow shows a part of the login next to the name, so two persons of the same name
    # differ in the picker; the area shows that display as sent.
    assert found.persons == [Person("P-xaver", "Xaver Ernst (xa…st)")]
    assert [p.display for p in found.persons] == [
        p["display"] for p in exchange("flow", "persons")["body"]["persons"]
    ]
    # The bound Flow refuses is the bound the area keeps itself: it never sends that query.
    refused = exchange("flow", "persons-400")
    short = refused["request"]["path"].split("q=", 1)[1]
    assert len(short) < QUERY_MIN
    assert refused["body"]["contract_code"] == "malformed_request"
    nothing = run(world, Replay("flow"), lambda c, s: c.persons(s, flow, deputies, short))
    assert nothing.status == "too_short"


@pytest.mark.concept("3.5")
def test_flow_summary_is_titled(world: World, flow: Module) -> None:
    summary = run(world, Replay("flow", "summary"), lambda c, s: c.summary(s, flow))
    recorded = exchange("flow", "summary")["body"]["categories"]
    assert summary.state == "ok"
    assert [(c.id, c.title, c.count) for c in summary.categories] == [
        (c["id"], c["title"], c["count"]) for c in recorded
    ]


# -- Assist -----------------------------------------------------------------------------


@pytest.fixture
def assist() -> Module:
    return declaration("assist")


def read_assist(world: World, assist: Module) -> list[GroupView]:
    view = run(world, Replay("assist", "get"), lambda c, s: c.read(s, assist, TODAY))
    assert view.state == "ok"
    groups: list[GroupView] = view.groups
    return groups


@pytest.mark.concept("3.1")
def test_assist_read_takes_every_group_and_keeps_level_numbers(
    world: World, assist: Module
) -> None:
    groups = read_assist(world, assist)
    assert [(g.group.id, g.state, g.dropped) for g in groups] == [
        (g.id, "ok", ()) for g in assist.groups
    ]
    approvals = group(groups, "approvals")
    mark = next(f for f in approvals.fields if f.key == "mail_mark")
    recorded = exchange("assist", "get")["body"]["groups"]["approvals"]["runtime"]["options"]
    assert [o.value for o in mark.options or ()] == [str(o["value"]) for o in recorded["mail_mark"]]
    assert mark.wire == "int"


@pytest.mark.concept("3.2", "3.6")
@pytest.mark.parametrize(
    ("name", "gid", "status"),
    [
        ("put-200", "assistant", "ok"),
        ("put-412", "assistant", "stale"),
        ("put-403-step-up", "approvals", "step_up"),
    ],
)
def test_assist_put_sends_the_recorded_body_and_understands_the_answer(
    world: World, assist: Module, name: str, gid: str, status: str
) -> None:
    gv = group(read_assist(world, assist), gid)
    recorded = exchange("assist", name)
    values = form_values(gv, recorded["request"]["body"])
    assert None not in values.values()
    etag = recorded["request"]["headers"]["If-Match"]
    result = run(
        world, Replay("assist", name), lambda c, s: c.put_group(s, assist, gv.group, values, etag)
    )
    assert result.status == status


@pytest.mark.concept("3.2", "3.4")
@pytest.mark.parametrize(
    ("name", "status", "errors"),
    [
        ("put-428", "stale", {}),
        ("put-422", "invalid", {"person": "invalid", "tone": "invalid_choice"}),
    ],
)
def test_assist_refusals_are_understood(
    world: World, assist: Module, name: str, status: str, errors: dict[str, str]
) -> None:
    recorded = exchange("assist", name)["request"]
    if_match = recorded["headers"].get("If-Match")
    result = run(
        world,
        Replay("assist", name),
        lambda c, s: c._write(  # noqa: SLF001 - requests the area would not send itself
            s,
            assist,
            op="write",
            method="PUT",
            path=recorded["path"],
            body=recorded["body"],
            if_match=if_match,
        ),
    )
    assert result.status == status
    assert result.errors == errors
    if errors:
        assert result.messages["tone"] == "The request is not valid."


@pytest.mark.concept("3.5")
def test_assist_summary_is_titled(world: World, assist: Module) -> None:
    summary = run(world, Replay("assist", "summary"), lambda c, s: c.summary(s, assist))
    recorded = exchange("assist", "summary")["body"]["categories"]
    assert summary.state == "ok"
    assert [(c.id, c.title, c.count) for c in summary.categories] == [
        (c["id"], c["title"], c["count"]) for c in recorded
    ]
