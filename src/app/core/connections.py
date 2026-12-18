"""'Meine Anbindungen': the connections of the catalog and the person's rights (MF-16).

Which connections exist comes from the platform catalog only (PLT-02): every
entry of kind `mcp` that accepts persons is one row, so an add-on installed
through the catalog appears without a change here and disappears with its
entry. The rights come from the connection itself through its standard
operation `describe_access` (V-05, PLT-10), asked with the person's token
exchanged for exactly that connection's audience, never with a service right.

The answer is shown, never acted on: every connection decides on every
request itself (security 2.3). Only the summary sentence reaches the page; the
ids and patterns of the answer are technical names and stay out of it (ME-12-A5),
and nothing is kept beyond the request, so a withdrawn right shows on the next
load. An answer outside the contract is no basis for a guess: the row says
that no rights information is available.

A token exchange for the connection's audience the provider refuses with
`forbidden_or_not_found` (no pairing `papaia-me -> <audience>` approved yet) is
`not_released`, not `unreachable`: the connection may well answer, the area is
just not allowed to ask it, and trying again later does not help. The same
classification as the page "Benachrichtigungen" for `papaia-prefs`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum

import httpx
from papaia_kit.catalog import Catalog
from papaia_kit.correlation import new_correlation_id
from papaia_kit.errors import ErrorClass

from app.auth.oidc import ModuleTokenError, OIDCError
from app.auth.session import Session
from app.auth.tokens import TokenKeeper
from app.config import Settings
from app.core.mcp import Unanswered, call_tool

access_log = logging.getLogger("app.access")

OPERATION = "describe_access"
RIGHTS = frozenset({"read", "write", "delete"})
WRITING = frozenset({"write", "delete"})
SCOPE_KEYS = frozenset({"resource_type", "ids_or_pattern", "rights"})
MAX_SCOPES = 500
MAX_IDS = 1000
MAX_NAME = 256


class Access(StrEnum):
    READ_WRITE = "read_write"
    READ_ONLY = "read_only"
    PARTLY = "partly"
    NONE = "none"
    UNAVAILABLE = "unavailable"
    # The area may not ask the connection yet; its answer follows the approval.
    PENDING = "pending"


class State(StrEnum):
    CONNECTED = "connected"
    UNREACHABLE = "unreachable"
    NO_ACCESS = "no_access"
    # The provider refuses the exchange for the connection's audience (no pairing yet).
    NOT_RELEASED = "not_released"


@dataclass(frozen=True)
class Connection:
    id: str
    title: Mapping[str, str]
    kind: Mapping[str, str] | None
    url: str
    audience: str
    running: bool
    describes: bool


@dataclass(frozen=True)
class Card:
    connection: Connection
    state: State
    access: Access


def connections_of(catalog: Catalog) -> list[Connection]:
    """Every `mcp` entry of the catalog that accepts persons, ordered by id."""
    out: list[Connection] = []
    for entry in sorted(catalog.entries.values(), key=lambda e: e.id):
        data = entry.data
        address, audience = data.get("address"), data.get("audience")
        if entry.kind != "mcp" or "person" not in (data.get("identity") or ()):
            continue
        if not isinstance(address, str) or not isinstance(audience, str):
            continue
        kind = data.get("description")
        out.append(
            Connection(
                id=entry.id,
                title=dict(data["title"]),
                kind=dict(kind) if isinstance(kind, Mapping) else None,
                url=address,
                audience=audience,
                running=entry.state is None or entry.state.value == "running",
                describes=OPERATION in (data.get("standard_operations") or ()),
            )
        )
    return out


def _name(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_NAME


def _scope_level(scope: object) -> str | None:
    """`rw`, `ro` or `""` (no right) for one scope; None when it is outside the contract."""
    if not isinstance(scope, dict) or set(scope) != SCOPE_KEYS:
        return None
    ids, rights = scope["ids_or_pattern"], scope["rights"]
    if not _name(scope["resource_type"]):
        return None
    if not _name(ids) and not (
        isinstance(ids, list) and len(ids) <= MAX_IDS and all(_name(i) for i in ids)
    ):
        return None
    if not isinstance(rights, list) or not all(isinstance(r, str) for r in rights):
        return None
    if len(set(rights)) != len(rights) or not set(rights) <= RIGHTS:
        return None
    if WRITING & set(rights):
        return "rw"
    return "ro" if rights else ""


def rights_of(payload: object) -> Access:
    """The summary of a `describe_access` answer; anything outside V-05 is no answer."""
    if not isinstance(payload, dict) or set(payload) != {"scopes", "as_of"}:
        return Access.UNAVAILABLE
    scopes, as_of = payload["scopes"], payload["as_of"]
    if not isinstance(as_of, str) or not isinstance(scopes, list) or len(scopes) > MAX_SCOPES:
        return Access.UNAVAILABLE
    levels = [_scope_level(s) for s in scopes]
    if any(level is None for level in levels):
        return Access.UNAVAILABLE
    held = {level for level in levels if level}
    if held == {"rw"}:
        return Access.READ_WRITE
    if held == {"ro"}:
        return Access.READ_ONLY
    return Access.PARTLY if held else Access.NONE


class ConnectionReader:
    """Asks each connection for the person's rights, in parallel and bounded."""

    def __init__(
        self,
        settings: Settings,
        http_for: Callable[[str], httpx.AsyncClient],
        keeper: TokenKeeper,
    ) -> None:
        self.s = settings
        self.http_for = http_for
        self.keeper = keeper

    async def cards(self, session: Session, connections: list[Connection]) -> list[Card]:
        return list(await asyncio.gather(*(self.card(session, c) for c in connections)))

    async def card(self, session: Session, connection: Connection) -> Card:
        card = await self._card(session, connection)
        # Who, which connection, which result; never a token, scope or name.
        access_log.info(
            "sub=%s connection=%s op=%s result=%s/%s",
            session.sub,
            connection.id,
            OPERATION,
            card.state.value,
            card.access.value,
        )
        return card

    async def _card(self, session: Session, connection: Connection) -> Card:
        unreachable = Card(connection, State.UNREACHABLE, Access.UNAVAILABLE)
        if not connection.running:
            return unreachable
        if not connection.describes:
            return Card(connection, State.CONNECTED, Access.UNAVAILABLE)
        if not connection.url.startswith("https://") and (
            self.s.security_profile == "kritis" or not connection.url.startswith("http://")
        ):
            return unreachable
        try:
            token = await self.keeper.module_token(session, connection.audience)
        except ModuleTokenError as exc:
            if exc.error_class == ErrorClass.FORBIDDEN_OR_NOT_FOUND:
                # Not a fault that passes: the provider does not release the audience to
                # the area (the refusal is already in the audit log of the exchange).
                return Card(connection, State.NOT_RELEASED, Access.PENDING)
            return unreachable
        except OIDCError:
            return unreachable
        try:
            payload, refused = await asyncio.wait_for(
                self._describe(connection, token), self.s.module_timeout
            )
        except Unanswered:
            return unreachable
        except (TimeoutError, httpx.HTTPError):
            return unreachable
        if refused == "forbidden_or_not_found":
            return Card(connection, State.NO_ACCESS, Access.NONE)
        if refused is not None:
            return Card(connection, State.CONNECTED, Access.UNAVAILABLE)
        access = rights_of(payload)
        if access is Access.NONE:
            return Card(connection, State.NO_ACCESS, Access.NONE)
        return Card(connection, State.CONNECTED, access)

    async def _describe(self, connection: Connection, token: str) -> tuple[object, str | None]:
        return await call_tool(
            self.http_for(connection.id),
            connection.url,
            token,
            OPERATION,
            {},
            correlation_id=new_correlation_id(),
            max_bytes=self.s.max_response_bytes,
        )
