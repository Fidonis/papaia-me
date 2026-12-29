"""The assistant's module API of contract version 2 at one address, for the design run.

The tests check memory, reminders and the assistant's settings each against a
stand-in of its own. The design run (tests/design_serve.py) shows them together
as one module, as the reference system does: `papaia-assist` with the settings
group `assistant`, the memory, the reminders and the delegations it holds. This
routes each request to the stand-in of its part, unchanged:

* `{BASE}/memory_entries...` and `{BASE}/data/...` to the memory stand-in,
* `{BASE}/reminders...` to the reminders stand-in,
* anything else (the settings group, `/api/v1/me/delegations`) to a stand-in module
  with contract 2 shapes,

and answers `GET {BASE}` with the groups of all three, each read with the
caller's own token. Every part checks the token itself; nothing is merged that
a part refused.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi.responses import JSONResponse, Response

from standins.idp import IdP
from standins.memory import BASE, MemoryModule
from standins.memory import GROUP as MEMORY
from standins.module import StandInModule
from standins.reminders import GROUP as REMINDERS
from standins.reminders import RemindersModule

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

MODULE = "papaia-assist"
HTTP_OK = 200


@dataclass
class AssistantModule:
    idp: IdP
    audience: str
    # The settings group `assistant` with its default values.
    settings: dict[str, Any]
    held: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    memory: MemoryModule = field(init=False)
    reminders: RemindersModule = field(init=False)
    rest: StandInModule = field(init=False)

    def __post_init__(self) -> None:
        self.memory = MemoryModule(self.idp, self.audience)
        self.reminders = RemindersModule(self.idp, self.audience)
        self.rest = StandInModule(
            idp=self.idp,
            audience=self.audience,
            base_path=BASE,
            groups={"assistant": dict(self.settings)},
            contract=2,
            v2_shapes=True,
            held=self.held,
        )

    def app(self) -> ASGIApp:
        memory: ASGIApp = self.memory.app()
        reminders: ASGIApp = self.reminders.app()
        rest: ASGIApp = self.rest.app()
        routes: tuple[tuple[str, ASGIApp], ...] = (
            (f"{BASE}/{MEMORY}", memory),
            (f"{BASE}/data/", memory),
            (f"{BASE}/{REMINDERS}", reminders),
        )

        async def merged(scope: Scope, receive: Receive, send: Send) -> None:
            headers = {
                k.decode("latin-1"): v.decode("latin-1")
                for k, v in scope.get("headers", [])
                if k.lower() in (b"authorization", b"x-papaia-correlation-id")
            }
            groups: dict[str, Any] = {}
            for part in (rest, memory, reminders):
                transport = httpx.ASGITransport(app=part)
                async with httpx.AsyncClient(transport=transport, base_url="http://assist") as c:
                    r = await c.get(BASE, headers=headers)
                if r.status_code != HTTP_OK:
                    answer = Response(
                        r.content, r.status_code, media_type=r.headers.get("content-type")
                    )
                    await answer(scope, receive, send)
                    return
                groups.update(r.json().get("groups") or {})
            body = {"contract": 2, "module": MODULE, "groups": groups}
            await JSONResponse(body, headers={"Cache-Control": "no-store"})(scope, receive, send)

        async def asgi(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] != "http":
                await rest(scope, receive, send)
                return
            path = scope["path"]
            if scope["method"] == "GET" and path == BASE:
                await merged(scope, receive, send)
                return
            target = next((app for prefix, app in routes if path.startswith(prefix)), rest)
            await target(scope, receive, send)

        return asgi
