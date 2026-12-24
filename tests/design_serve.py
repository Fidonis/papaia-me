"""Serve Mein Bereich with the stand-ins of the tests, for the kit's browser checks.

`pk-conform --design` (and the screenshots of a pull request) need the area in a
browser with a signed-in person. This runs the area on 127.0.0.1 with the same
stand-ins as the tests (identity provider, modules, prefs, catalog of the
reference system with Anna's roles), signs Anna in once through the code flow
and writes the session cookie as a Playwright storage state. It is a test tool:
the stand-in keys are the tests' own and the address is the loopback only.

Usage:
  uv run --locked python tests/design_serve.py --port PORT --storage-state FILE

The process serves until it is stopped; the storage state is written once the
area answers and Anna is signed in.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn
import yaml
from fastapi import FastAPI
from papaia_kit.catalog import content_hash
from platform_memory_world import HOST as MEMORY_HOST
from platform_memory_world import SALES
from platform_memory_world import catalog_entry as memory_entry
from platform_memory_world import declaration as memory_declaration
from platform_memory_world import service as memory_service
from test_connection_registry import ACCOUNTS, MANDATES, USES, registry_entry, tls_settings
from test_connection_registry import HOST as REGISTRY_HOST
from test_connections import DOCS_WRITE, PAPERLESS, QDRANT, TEAM_READ
from test_contract_v2 import declaration, me_entry
from test_memory import MEMORY_GROUP, THREE
from test_reminders import REMINDERS_GROUP, annas
from test_shell_pages import ANNA_ROLES, tasks_app, write_catalog

from app.main import create_app
from conftest import FIXTURES, World, make_settings, make_world
from standins.assistant import MODULE, AssistantModule
from standins.connect import StandInRegistry
from standins.idp import PEOPLE
from standins.mcp import StandInMcp
from standins.memory import BASE, Entry
from standins.pki import make_pki
from standins.platform_memory import Own, SharedEntry, Suggested

HOST = "127.0.0.1"
PERSON = "anna"
# The assistant's module API of contract version 2 (memory, reminders, settings).
ASSIST_HOST = "assist-me"
ASSIST_ADDRESS = f"http://{ASSIST_HOST}:8080{BASE}"
# Delegations Anna gave Flow and the assistant (synthetic ids of the stand-ins).
FLOW_DELEGATION = "flow-anna-1"
ASSIST_DELEGATION = "assist-anna-1"
GRANTED = "2026-11-01T08:00:00+00:00"
LAST_USE = "2026-11-20T09:30:00+00:00"
ASSISTANT_SUMMARY = {
    "de": "Mails sortieren, Termine finden und Zusagen im Blick behalten.",
    "en": "Sort mail, find slots and keep track of commitments.",
}
ASSISTANT_SETTINGS = {
    "name": "Fido",
    "proactivity": 2,
    "topics": ["mail"],
    "focus_time": None,
    "holiday": None,
}


def build(config_root: Path, port: int) -> tuple[FastAPI, World]:
    """The area and its stand-ins, reached at http://127.0.0.1:<port>."""
    if not 1024 <= port <= 65535:  # noqa: PLR2004
        raise ValueError("port must be between 1024 and 65535")
    world = make_world(config_root)
    PEOPLE[PERSON].roles = ANNA_ROLES
    # Demo values, so the pages show what a person with some history sees (synthetic).
    anna = PEOPLE[PERSON].sub
    world.flow.set(
        anna, "notifications", {"channels": ["mail"], "quiet_hours": True, "digest": "daily"}
    )
    world.flow.items[(anna, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "sales", "until": "2026-12-23"},
        }
    ]
    world.flow.held = {
        anna: [
            {
                "id": FLOW_DELEGATION,
                "purposes": ["flow.run"],
                "granted_at": GRANTED,
                "last_redeemed_at": LAST_USE,
                "state": "active",
            }
        ]
    }
    world.net.add("flow-api", world.flow.app())
    assistant = AssistantModule(world.idp, MODULE, ASSISTANT_SETTINGS)
    assistant.rest.set(anna, "assistant", {**ASSISTANT_SETTINGS, "proactivity": 3})
    assistant.memory.entries[anna] = [Entry(**vars(e)) for e in THREE]
    assistant.reminders.reminders[anna] = annas()
    assistant.held[anna] = [
        {
            "id": ASSIST_DELEGATION,
            "purposes": ["assist.event", "assist.tools"],
            "granted_at": GRANTED,
            "last_redeemed_at": None,
        }
    ]
    world.net.add(ASSIST_HOST, assistant.app())
    # The memory of the platform beside the assistant's own.
    memory = memory_service(world)
    memory.gather = {"company": "review", "team": "auto"}
    memory.contributions = {
        PEOPLE[PERSON].sub: [
            Own("Rechnungen gehen über DATEV.", expires="2027-01-20"),
            Own("Der Innendienst hat montags um neun eine Runde.", expires="2027-01-21"),
        ]
    }
    memory.versions.append(
        SharedEntry(SALES.id, "Angebote stehen in Pipedrive.", "fact", expires="2027-03-24")
    )
    memory.suggestions.append(
        Suggested(SALES.id, "", "Reisekosten laufen über Circula.", "fact", source="gathered")
    )
    world.net.add(MEMORY_HOST, memory.app())
    write_registry(world.config_dir)
    for host, audience, scopes in (
        ("paperless-mcp", "mcp-paperless", DOCS_WRITE),
        ("qdrant-mcp", "mcp-qdrant", TEAM_READ),
    ):
        world.net.add(host, StandInMcp(world.idp, audience, {anna: scopes}).app())
    world.net.add("flow-tasks", tasks_app([]))
    world.net.down.add("data-tasks")
    # The connection registry with one linked account of Anna's (ME-13, synthetic).
    world.net.add(
        REGISTRY_HOST,
        StandInRegistry(
            world.idp,
            accounts={anna: [dict(a) for a in ACCOUNTS]},
            mandates={anna: [{**m, "granted_at": GRANTED} for m in MANDATES]},
            uses={anna: [dict(u) for u in USES]},
        ).app(),
    )
    services = write_catalog(world.config_dir)
    add_service_system(services)
    add_entries(
        services,
        me_entry("assist.me", ASSIST_ADDRESS, MODULE),
        memory_entry(),
        PAPERLESS,
        QDRANT,
        registry_entry(),
    )
    describe(services, "assistant", ASSISTANT_SUMMARY)
    world.settings = tls_settings(
        make_settings(world.config_dir, public_url=f"http://{HOST}:{port}"),
        make_pki(config_root / "pki"),
    )
    return create_app(world.settings, transport=world.net), world


def assistant_declaration() -> dict[str, Any]:
    """The assistant's declaration of contract version 2: its settings, the memory
    and the reminders, at the catalog entry `assist.me` (synthetic, like the rest)."""
    fixture = yaml.safe_load((FIXTURES / "registry.yaml").read_text(encoding="utf-8"))
    v1 = next(m for m in fixture["modules"] if m["module"] == "assist")
    settings = json.loads(json.dumps(v1["groups"][0]))
    for f in settings["settings"]:
        if "pattern" in f:
            f["pattern"] = "^" + f["pattern"] + "$"
    raw = declaration()
    raw["module"] = MODULE
    raw["exposes"] = "assist.me"
    raw["title"] = {"de": "Assistant", "en": "Assistant"}
    raw["groups"] = [
        settings,
        json.loads(json.dumps(MEMORY_GROUP)),
        json.loads(json.dumps(REMINDERS_GROUP)),
    ]
    raw["data"] = {
        "summary": f"{BASE}/data/summary",
        "export": f"{BASE}/data/export",
        "erasure": "self",
        "categories": [
            {"id": "memory", "erasure": "self", "erasure_endpoint": f"{BASE}/data/memory/erase"}
        ],
    }
    return raw


def write_registry(config_dir: Path) -> None:
    """The registry of the tests with the assistant as one module of contract version 2."""
    path = config_dir / "personal-settings" / "registry.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["modules"] = [
        assistant_declaration() if m["module"] == "assist" else m for m in doc["modules"]
    ] + [memory_declaration()]
    path.write_text(json.dumps(doc), encoding="utf-8")


def describe(path: Path, surface: str, summary: dict[str, str]) -> None:
    """The catalog's sentence for a surface, as the module declares it (`ui[].summary`)."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    for entry in doc["services"]:
        for ui in entry.get("ui", []):
            if ui["id"] == surface:
                ui["summary"] = summary
                entry.pop("content_hash")
                entry["content_hash"] = content_hash(entry)
    path.write_text(json.dumps(doc), encoding="utf-8")


def add_entries(path: Path, *entries: dict[str, Any]) -> None:
    """Further catalog entries: the assistant's `me` entry and two connections."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["services"].extend(entries)
    path.write_text(json.dumps(doc), encoding="utf-8")


def add_service_system(path: Path) -> None:
    """A connected system that only services of the installation call (ME-14-A4), so
    "In meinem Namen" shows its information section; synthetic, like the rest."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    entry: dict[str, Any] = {
        "id": "mailbox.import",
        "provider": "mailbox",
        "version": "1.0.0",
        "kind": "mcp",
        "title": {"de": "Postfach-Import", "en": "Mailbox import"},
        "identity": ["service"],
        "trust": "addon",
        "state": "running",
        "address": "http://mailbox-mcp:8000/mcp",
        "audience": "mcp-mailbox",
        "azp": ["flow-engine", "papaia-studio-gateway"],
        "operations": [],
    }
    entry["content_hash"] = content_hash(entry)
    doc["services"].append(entry)
    path.write_text(json.dumps(doc), encoding="utf-8")


def sign_in(base_url: str, world: World, username: str = PERSON) -> httpx.Cookies:
    """Run the code flow against the served area; the provider answers in process."""
    with httpx.Client(base_url=base_url, follow_redirects=False, timeout=10) as client:
        r = client.get("/auth/login", params={"next": "/"})
        if r.status_code != 302:  # noqa: PLR2004
            raise RuntimeError(f"login answered {r.status_code}")
        code, state = world.idp.authorize(r.headers["location"], username)
        r = client.get("/auth/callback", params={"code": code, "state": state})
        if r.status_code != 302:  # noqa: PLR2004
            raise RuntimeError(f"callback answered {r.status_code}")
        return client.cookies


def storage_state(cookies: httpx.Cookies) -> dict[str, Any]:
    """Playwright's storage state with the area's cookies for the loopback address."""
    return {
        "cookies": [
            {
                "name": cookie.name,
                "value": cookie.value or "",
                "domain": HOST,
                "path": cookie.path or "/",
                "expires": -1,
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            }
            for cookie in cookies.jar
        ],
        "origins": [],
    }


def _wait(base_url: str, seconds: float = 20) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if httpx.get(base_url + "/healthz", timeout=1).status_code == 200:  # noqa: PLR2004
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise RuntimeError("the area did not answer")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--storage-state", type=Path, required=True)
    args = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="me-design-") as root:
        app, world = build(Path(root), args.port)
        base_url = f"http://{HOST}:{args.port}"
        server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=args.port, log_level="warning"))

        def login() -> None:
            _wait(base_url)
            state = storage_state(sign_in(base_url, world))
            args.storage_state.write_text(json.dumps(state), encoding="utf-8")
            print(f"design-serve: {base_url} ready, {PERSON} signed in", flush=True)

        threading.Thread(target=login, daemon=True).start()
        server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
