"""Purpose and retention from every connected module, and Flow's delegation revocation,
against the modules' own recordings (ME-09, ME-14).

'Meine Daten' shows per category what the data is for and how long it is kept
(ME-09-A1). The area does not invent these texts: a module that leaves them out
is shown as "nicht angegeben". This contract test makes the gap visible on this
side: every module with a copy of its declaration under tests/golden/ that
declares a data summary must have a recorded summary there, and every category
of it must carry purpose and retention in German and English. A refreshed copy
that loses one fails here, and so does a new module copied without a summary.

The revocation of Flow's delegation (`flow.run`, ME-14-A2 and A5) is replayed
against Flow's recordings: the area sends the per-purpose form without a body
and without a fresh sign-in, understands the answer and writes one audit row
with the correlation id of the call.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path
from typing import Any

import httpx
import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from test_data import categories
from test_golden_modules import GOLDEN, Keeper, Replay, declaration, exchange, fill, run, session
from value_checks import assert_values_absent

from app.audit import AuditLog
from app.core.delegations import DELEGATIONS, HOLDERS, lifetime_of
from app.core.modules import ModuleClient, Summary
from app.core.registry import Module
from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, sign_in

FIXTURES = Path(__file__).parent / "fixtures"
LANGUAGES = ("de", "en")
# Every module whose declaration is copied under tests/golden/ is a connected module.
CONNECTED = sorted(p.parent.name for p in GOLDEN.glob("*/papaia-app.yaml"))
SUMMARY = "summary"


def gaps(summary: Summary, recorded: dict[str, Any]) -> list[str]:
    """What the summary lacks: a category the area dropped, a purpose or retention the
    module left out in one of the languages, or one the area could not read. Empty
    when the summary is complete. The recording is checked as sent, because the area
    shows one language in place of a missing other one."""
    if summary.state != "ok":
        return [f"summary state {summary.state}"]
    found: list[str] = []
    raw = [c for c in recorded["body"].get("categories", []) if isinstance(c, dict)]
    if not raw:
        found.append("no category")
    read = {c.id: c for c in summary.categories}
    if list(read) != [c.get("id") for c in raw]:
        found.append(f"categories read {list(read)}, recorded {[c.get('id') for c in raw]}")
    for category in raw:
        cid = category.get("id")
        for name in ("purpose", "retention"):
            text = category.get(name)
            for language in LANGUAGES:
                value = text.get(language) if isinstance(text, dict) else None
                if not isinstance(value, str) or not value.strip():
                    found.append(f"{cid}: {name} ({language}) missing")
            if cid in read and not getattr(read[cid], name):
                found.append(f"{cid}: {name} not read by the area")
    return found


def read_summary(world: World, module: Module, recorded: dict[str, Any]) -> Summary:
    replay = Replay(module.module)
    replay.queue = [recorded]
    summary: Summary = run(world, replay, lambda c, s: c.summary(s, module))
    return summary


# -- purpose and retention ----------------------------------------------------------------


def test_flow_and_assist_are_connected() -> None:
    """The modules whose copies this repository keeps; both state their data (ME-09-A1)."""
    assert {"flow", "assist"} <= set(CONNECTED)


@pytest.mark.concept("3.5")
@pytest.mark.parametrize("name", CONNECTED)
def test_every_category_of_every_connected_module_states_purpose_and_retention(
    world: World, name: str
) -> None:
    module = declaration(name)
    assert module.data.summary is not None, f"{name} declares no data summary"
    assert (GOLDEN / name / f"{SUMMARY}.json").is_file(), f"{name}: no recorded summary"
    recorded = exchange(name, SUMMARY)
    # The recording answers the path the declaration names (Replay checks the request).
    assert recorded["request"]["path"] == module.data.summary
    assert recorded["body"].get("contract") == module.api
    assert gaps(read_summary(world, module, recorded), recorded) == []


@pytest.mark.concept("3.5")
def test_a_summary_without_purpose_or_retention_fails_the_contract(world: World) -> None:
    """The check itself: a recording that leaves purpose or a language of the
    retention out is named, category by category."""
    recorded = json.loads(
        fill((FIXTURES / "summary-without-purpose.json").read_text(encoding="utf-8"))
    )
    found = gaps(read_summary(world, declaration("flow"), recorded), recorded)
    assert found == [
        "runs: purpose (de) missing",
        "runs: purpose (en) missing",
        "runs: purpose not read by the area",
        "settings: retention (en) missing",
    ]


@pytest.mark.concept("3.5")
def test_meine_daten_shows_the_recorded_purpose_and_retention(world: World) -> None:
    """ME-09-A1: the page shows what Flow and Assist record, never "nicht angegeben"."""
    for name, standin, host in (
        ("flow", world.flow, "flow-api"),
        ("assist", world.assist, "assist-api"),
    ):
        world.net.add(host, answering(standin.summary_path, exchange(name, SUMMARY), standin.app()))
    with TestClient(
        create_app(world.settings, transport=world.net),
        base_url=PUBLIC_URL,
        follow_redirects=False,
    ) as client:
        sign_in(client, world.idp, "anna")
        page = BeautifulSoup(client.get("/data").text, "html.parser")
    for name, title in (("flow", "Abläufe"), ("assist", "Assistant")):
        rows = categories(card(page, title))
        recorded = exchange(name, SUMMARY)["body"]["categories"]
        assert list(rows) == [c["title"]["de"] for c in recorded]
        for c in recorded:
            row = rows[c["title"]["de"]]
            assert (row["Anzahl"], row["Wozu"], row["Aufbewahrung"]) == (
                str(c["count"]),
                c["purpose"]["de"],
                c["retention"]["de"],
            )
            assert "nicht angegeben" not in row.values()


def card(page: BeautifulSoup, title: str) -> Tag:
    h3 = page.find("h3", string=title)
    assert isinstance(h3, Tag), title
    found = h3.find_parent("article")
    assert isinstance(found, Tag), title
    return found


ASGI = Callable[
    [MutableMapping[str, Any], Callable[[], Awaitable[Any]], Callable[[Any], Awaitable[None]]],
    Awaitable[None],
]


def answering(path: str, recorded: dict[str, Any], rest: Any) -> ASGI:
    """The stand-in module, except that its summary answers with the recorded body."""

    async def app(
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[Any]],
        send: Callable[[Any], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http" or scope["path"] != path or scope["method"] != "GET":
            await rest(scope, receive, send)
            return
        body = json.dumps(recorded["body"]).encode()
        headers = [(k.encode(), v.encode()) for k, v in recorded["headers"].items()]
        headers.append((b"content-length", str(len(body)).encode()))
        await send(
            {"type": "http.response.start", "status": recorded["status"], "headers": headers}
        )
        await send({"type": "http.response.body", "body": body})

    return app


# -- the delegations of both holders (ME-14) ------------------------------------------------

# The holder, its name in the area, and what its recording holds.
RECORDED = {
    "flow": ("flow", ["flow.run"]),
    "assist": ("assist", ["assist.event", "assist.tools"]),
}


@pytest.mark.concept("3.6")
@pytest.mark.parametrize("name", RECORDED)
def test_the_area_asks_each_holder_where_its_real_declaration_and_routes_say(
    world: World, name: str
) -> None:
    """The holder's own manifest gives the service, its own recording the address.

    Assist declares its settings at `/api/v2/me` and serves the delegations at
    `/api/v1/me/delegations`: an address derived from the declared base path met
    a 404 there, and "In my name" called the assistant unreachable."""
    module = declaration(name)
    holder, purposes = RECORDED[name]
    recorded = exchange(name, "delegations")
    replay = Replay(name, "delegations")
    lifetime = lifetime_of(None, world.settings.security_profile)
    view = run(world, replay, lambda c, s: c.delegations(s, module, HOLDERS[holder], lifetime))
    [(_, request)] = replay.sent
    assert (request.method, request.url.path) == ("GET", recorded["request"]["path"])
    assert request.url.host == module.endpoint.service
    assert view.state == "ok"
    assert [g.purpose for g in view.grants] == purposes


@pytest.mark.concept("3.6")
def test_the_assistants_delegation_is_withdrawn_per_purpose(world: World) -> None:
    """Assist answers a withdrawal with 204 and no body, a foreign one with 404."""
    assist = declaration("assist")
    done = exchange("assist", "delegation-revoke-204")
    assert done["status"] == 204 and done["body"] is None
    delegation_id, purpose = done["request"]["path"].rsplit("/", 2)[1:]
    replay = Replay("assist", "delegation-revoke-204")
    assert revoke(world, replay, assist, delegation_id, purpose).status == "ok"
    other = exchange("assist", "delegation-revoke-404")["request"]["path"].rsplit("/", 2)[1]
    replay = Replay("assist", "delegation-revoke-404")
    assert revoke(world, replay, assist, other, purpose).status == "refused"


def test_flow_lists_the_delegation_it_holds_for_the_person(world: World) -> None:
    flow = declaration("flow")
    holder = HOLDERS["flow"]
    assert exchange("flow", "delegations")["request"]["path"] == DELEGATIONS
    lifetime = lifetime_of(None, world.settings.security_profile)
    view = run(
        world,
        Replay("flow", "delegations"),
        lambda c, s: c.delegations(s, flow, holder, lifetime),
    )
    assert view.state == "ok"
    [grant] = view.grants
    recorded = exchange("flow", "delegations")["body"]["delegations"][0]
    assert (grant.module, grant.id, grant.purpose) == (flow.module, recorded["id"], "flow.run")
    assert grant.granted_at.isoformat() == recorded["granted_at"]
    assert grant.last_used_at is None


@pytest.mark.concept("3.6")
def test_flow_delegation_is_revoked_per_purpose_without_a_fresh_sign_in(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """ME-14-A2/A5: the per-purpose DELETE, no body, an Idempotency-Key, the session's
    sign-in as it is; one audit row with the call's correlation id."""
    caplog.set_level("INFO", logger="papaia.audit")
    flow = declaration("flow")
    recorded = exchange("flow", "delegation-revoke-200")
    delegation_id = recorded["body"]["delegation"]["id"]
    replay = Replay("flow", "delegation-revoke-200")
    result = revoke(world, replay, flow, delegation_id)
    assert result.status == "ok"
    assert recorded["body"]["delegation"]["state"] == "revoked"
    [(_, request)] = replay.sent
    assert request.content == b""
    assert request.headers["idempotency-key"]
    assert request.headers["x-papaia-correlation-id"] == result.correlation_id
    [row] = [r for r in audit_rows(caplog) if r.get("operation") == "me.delegation_revoke"]
    assert (row["result"], row["correlation_id"]) == ("allowed", result.correlation_id)
    assert_values_absent(row, (delegation_id,))


@pytest.mark.concept("3.6")
def test_another_persons_delegation_is_refused_and_audited(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    flow = declaration("flow")
    recorded = exchange("flow", "delegation-revoke-404")
    other = recorded["request"]["path"].rsplit("/", 2)[1]
    result = revoke(world, Replay("flow", "delegation-revoke-404"), flow, other)
    assert result.status == "refused"
    [row] = [r for r in audit_rows(caplog) if r.get("operation") == "me.delegation_revoke"]
    assert (row["result"], row["correlation_id"]) == ("denied", result.correlation_id)


# Signed in a day ago: far outside every step-up window (ME-14-A5).
STALE_SIGN_IN = 24 * 3600


def revoke(
    world: World, replay: Replay, module: Module, delegation_id: str, purpose: str = "flow.run"
) -> Any:
    audit = AuditLog(world.settings.client_id)
    stale = dataclasses.replace(session(), auth_time=int(time.time()) - STALE_SIGN_IN)

    async def go() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(replay)) as http:
            client = ModuleClient(world.settings, http, Keeper(), audit=audit)  # type: ignore[arg-type]
            return await client.revoke_delegation(stale, module, delegation_id, purpose)

    result = asyncio.run(go())
    replay.check()
    return result
