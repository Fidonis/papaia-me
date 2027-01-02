"""'Meine Aufgaben' on the overview: one list, one count, from the kit's collector.

The list is merged in exactly one place, `papaia_kit.tasks.collect()` (RE-71,
PLT-81); the area shows its items and its count and keeps nothing. The
collector exchanges the person's token once per installed source for exactly
that source's audience and reads only `GET /api/v1/me/tasks` and
`/api/v1/me/tasks/summary`. Sources that do not answer are left out with the
kit's hint line; nothing older is shown in their place. A task is never
decided here: each item links to its source.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from papaia_kit import tasks as pk_tasks
from papaia_kit.catalog import Catalog, Surface
from papaia_kit.errors import normalize_correlation_id
from papaia_kit.exchange import ExchangeClient, ExchangeError

from app.auth.oidc import ProviderUnavailableError
from app.auth.session import Session
from app.auth.tokens import SessionEnded, TokenKeeper
from app.i18n import gettext_for


class LoopGetTransport:
    """The collector's transport over an HTTP client of the area's event loop.

    The collector is synchronous and reads its sources in worker threads; each
    request goes back to the loop that owns the client, without redirects, with
    the platform's trust and at most the kit's body limit.
    """

    def __init__(self, http: httpx.AsyncClient, loop: asyncio.AbstractEventLoop) -> None:
        self.http = http
        self.loop = loop

    async def _get(self, url: str, headers: Mapping[str, str], seconds: float) -> tuple[int, bytes]:
        try:
            async with self.http.stream("GET", url, headers=dict(headers), timeout=seconds) as r:
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > pk_tasks.MAX_BODY:
                        raise OSError("task source answer too large")
                return r.status_code, body
        except httpx.HTTPError as exc:
            raise OSError(f"task source request failed: {exc.__class__.__name__}") from None

    def get(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        future = asyncio.run_coroutine_threadsafe(self._get(url, headers, timeout), self.loop)
        return future.result(timeout + 1)


@dataclass(frozen=True)
class TaskItem:
    title: str
    source: str
    href: str | None
    due_at: str | None


@dataclass(frozen=True)
class MyTasks:
    items: tuple[TaskItem, ...]
    count: int
    overdue: int
    hints: tuple[str, ...]


def _surface(catalog: Catalog, source: str) -> Surface | None:
    """The interface a source's tasks open in.

    Flow, Data and Studio have a surface of their own name. An add-on that serves
    tasks (papaia-kit#109) answers in its add-on name, `espocrm` for the CRM, and
    its surface carries an id of its own (`crm`): the first surface, by order, of an
    entry of that add-on.
    """
    named = catalog.surface(source)
    if named is not None:
        return named
    for surface in sorted(catalog.surfaces, key=lambda s: (s.order, s.id)):
        entry = catalog.entry(surface.entry_id)
        if entry is not None and entry.provider == source:
            return surface
    return None


def _href(catalog: Catalog, item: Mapping[str, Any]) -> str | None:
    """The task's address in its source: the source's public address plus `href`."""
    surface = _surface(catalog, str(item["source"]))
    href = str(item["href"])
    if surface is None or not href.startswith("/") or href.startswith("//"):
        return None
    return surface.public_url.rstrip("/") + href


def _label(collected: pk_tasks.Collected, catalog: Catalog, source: str, lang: str) -> str:
    """The source's name as the area shows it: the kit's, so an item and the hint of a
    source that did not answer name it alike; for a source the collection does not list,
    the title of the add-on's surface, else the name itself."""
    for known in (*collected.sources, *pk_tasks.SOURCES):
        if known.name == source:
            return known.title(lang)
    surface = _surface(catalog, source)
    if surface is not None:
        title = surface.title.get(lang) or surface.title.get("de")
        if isinstance(title, str) and title:
            return title
    return source


def shown(collected: pk_tasks.Collected, catalog: Catalog, lang: str) -> MyTasks:
    items = tuple(
        TaskItem(
            title=str(item["title"][lang]),
            source=_label(collected, catalog, str(item["source"]), lang),
            href=_href(catalog, item),
            due_at=item.get("due_at"),
        )
        for item in collected.tasks
    )
    return MyTasks(items, collected.count, collected.overdue, collected.hints(lang))


async def my_tasks(
    session: Session,
    *,
    catalog: Catalog | None,
    keeper: TokenKeeper,
    http: httpx.AsyncClient,
    lang: str,
    require_https: bool = False,
) -> MyTasks:
    """The person's tasks from every installed source, or none without a catalog."""
    if catalog is None:
        return MyTasks((), 0, 0, ())
    try:
        subject = await keeper.area_token(session)
    except ProviderUnavailableError:
        _ = gettext_for(lang)
        return MyTasks((), 0, 0, (_("Your tasks cannot be read right now."),))
    # A module the person has no role for has no tasks for them: it is not asked,
    # so it shows no "not reachable" line either (papaia-kit task_sources_for).
    sources = pk_tasks.task_sources_for(catalog, session.roles)
    exchange: ExchangeClient = keeper.exchange_client
    transport = LoopGetTransport(http, asyncio.get_running_loop())
    try:
        collected = await asyncio.to_thread(
            pk_tasks.collect,
            subject,
            catalog=catalog,
            exchange=exchange,
            http=transport,
            sources=sources,
            # Under kritis no exchanged token goes to a source in clear text.
            require_https=require_https,
            correlation_id=normalize_correlation_id(None),
        )
    except ExchangeError as exc:
        # The collector raises only what concerns the person: sign in again.
        raise SessionEnded("the provider no longer accepts the session") from exc
    return shown(collected, catalog, lang)
