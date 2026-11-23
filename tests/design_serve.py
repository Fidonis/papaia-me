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
from fastapi import FastAPI
from papaia_kit.catalog import content_hash
from test_shell_pages import ANNA_ROLES, tasks_app, write_catalog

from app.main import create_app
from conftest import World, make_settings, make_world
from standins.idp import PEOPLE

HOST = "127.0.0.1"
PERSON = "anna"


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
    world.assist.set(
        anna,
        "assistant",
        {"name": "Fido", "proactivity": 2, "topics": ["mail"], "focus_time": None, "holiday": None},
    )
    world.net.add("flow-tasks", tasks_app([]))
    world.net.down.add("data-tasks")
    services = write_catalog(world.config_dir)
    add_service_system(services)
    world.settings = make_settings(world.config_dir, public_url=f"http://{HOST}:{port}")
    return create_app(world.settings, transport=world.net), world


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
