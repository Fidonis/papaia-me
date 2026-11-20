"""A network of stand-ins: requests are routed by host to in-process ASGI apps.

A host listed as down raises a connection error, like a container that is not
running; a host that is not known at all raises too, so a request to anything
the test did not set up fails loudly.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx


class Network(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.hosts: dict[str, httpx.ASGITransport] = {}
        self.down: set[str] = set()
        self.seen: list[httpx.Request] = []
        self.on_request: Callable[[httpx.Request], None] | None = None

    def add(self, host: str, app: object) -> None:
        self.hosts[host] = httpx.ASGITransport(app=app)  # type: ignore[arg-type]

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.on_request is not None:
            self.on_request(request)
        host = request.url.host
        if host in self.down or host not in self.hosts:
            raise httpx.ConnectError(f"{host} is not reachable", request=request)
        return await self.hosts[host].handle_async_request(request)
