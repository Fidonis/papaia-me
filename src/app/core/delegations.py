"""Delegations held for the person by Flow and the assistant ("In meinem Namen", MF-17).

The area holds no delegation (D-09): it asks each holder with the person's own
token which delegations it holds for her and asks it to revoke one. Only Flow
(`flow.*`) and the assistant (`assist.*`) may hold delegations (kit
`contract/exposes.md`, section Delegation), so the holders are a fixed table
and a purpose of another holder in an answer is dropped.

Both holders serve their delegations at one address of their own on the service
of their personal-settings entry (`DELEGATIONS`). The kit contract names no such
route, so it is not derived from the base path: that path is each module's own
choice and changes with the version of the settings contract (Flow declares
`/api/v1/me/settings`, the assistant `/api/v2/me`):

* `GET /api/v1/me/delegations`: a list (or `{"delegations": [...]}`) of
  `{id, purposes[], granted_at, last_redeemed_at?, state?}`; times as RFC 3339
  with offset or as seconds since the epoch.
* `DELETE /api/v1/me/delegations/{id}/{purpose}`: revokes one purpose (RFC 7009 at the
  holder), takes effect within 300 s (KE-12).

Expiry dates come from the installation's delegation lifetime in the platform
catalog with the kit's `DelegationLifetime`, never from a number of the area
or of the holder (E-22, `contract/platform-services.md` 2.6): a changed setting
changes the page without a code change.

Service identities (ME-14-A4) come from the platform catalog alone: a connected
system (`kind: mcp`) whose `identity` admits `service` may be called without a
person by the clients its `azp` approves. The page names, per system, the module
each such client belongs to, as information without a control. A client belongs
to the module whose add-on name (the catalog entry's `provider` without the
`papaia-` prefix) starts its id, as in `flow-engine` or `papaia-studio-gateway`;
a client the catalog names no module for is "another service of the
installation". Client ids, audiences, addresses and scopes never reach the page.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from papaia_kit.catalog import Catalog
from papaia_kit.catalog.delegations import DelegationLifetime, default_lifetime

from app.core.registry import Module, Registry

log = logging.getLogger(__name__)

# Where Flow (ADR 0139 there) and the assistant (ADR 0039 there) serve them.
DELEGATIONS = "/api/v1/me/delegations"
DELEGATION_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_ROWS = 100
# Seconds since the epoch the area accepts: from 2000 to 2100.
EPOCH_MIN, EPOCH_MAX = 946_684_800, 4_102_444_800
TIME_MAX = 64
# Shown as the end where working it out goes beyond the calendar: 31 December 9999.
CALENDAR_END = dt.datetime(9999, 12, 31, 12, tzinfo=dt.UTC)
PURPOSE_MAX = 64


@dataclass(frozen=True)
class Holder:
    """A module that may hold delegations: its surface in the catalog (grant page
    `<surface>:delegation`) and the prefix of its purposes."""

    surface: str
    prefix: str
    # The delegation ends after the idle period when unused, shown as its own line
    # ("Läuft ab am <Datum>, wenn ungenutzt", UXA-S14).
    shows_idle: bool


# Registry module name (with or without the `papaia-` prefix) -> holder.
HOLDERS: Mapping[str, Holder] = {
    "flow": Holder("flow", "flow.", shows_idle=True),
    "assist": Holder("assistant", "assist.", shows_idle=False),
}

# The purposes of the kit and their fixed sentences (MF-17, UXA-P08, SIC §1.10);
# English is the source language, German comes from the catalogue.
PURPOSES = ("assist.event", "assist.tools", "assist.room-check", "flow.run")


def holder_of(module: Module) -> Holder | None:
    name = module.module.removeprefix("papaia-")
    return HOLDERS.get(name)


def holders(registry: Registry) -> list[tuple[Module, Holder]]:
    """The modules of the registry that hold delegations, in registry order."""
    out: list[tuple[Module, Holder]] = []
    for module in registry.modules:
        holder = holder_of(module)
        if holder is not None and module.supported:
            out.append((module, holder))
    return out


def lifetime_of(catalog: Catalog | None, security_profile: str) -> DelegationLifetime:
    """The lifetime in force: the catalog's, else the contract default of the profile."""
    if catalog is not None:
        return catalog.delegation_lifetime
    return default_lifetime(security_profile)


@dataclass(frozen=True)
class Grant:
    """One purpose of one delegation, as one row of the page."""

    module: str
    id: str
    purpose: str
    granted_at: dt.datetime
    last_used_at: dt.datetime | None
    # "Gilt bis": the end however often it is used.
    valid_until: dt.datetime
    # "Läuft ab am <Datum>, wenn ungenutzt": only where the holder shows it.
    idle_until: dt.datetime | None


@dataclass
class HolderView:
    module: Module
    holder: Holder
    # ok | unreachable | forbidden | invalid
    state: str
    grants: list[Grant] = field(default_factory=list)


def moment(raw: object) -> dt.datetime | None:
    """A time of the holder: RFC 3339 with offset, or seconds since the epoch."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        if not math.isfinite(raw) or not EPOCH_MIN <= raw <= EPOCH_MAX:
            return None
        return dt.datetime.fromtimestamp(raw, dt.UTC)
    if isinstance(raw, str) and 0 < len(raw) <= TIME_MAX and raw.isascii():
        try:
            value = dt.datetime.fromisoformat(raw)
        except ValueError:
            return None
        return value if value.utcoffset() is not None else None
    return None


def parse_grants(
    body: object, module: Module, holder: Holder, lifetime: DelegationLifetime
) -> list[Grant] | None:
    """The rows of a holder's answer; None when the answer is outside the shape.

    A row the area cannot read is left out with a log line naming the module,
    never a value; a purpose of another holder is dropped (one client per purpose).
    """
    rows = body.get("delegations") if isinstance(body, dict) else body
    if not isinstance(rows, list):
        return None
    out: list[Grant] = []
    skipped = 0
    for raw in rows[:MAX_ROWS]:
        grants = _row(raw, module, holder, lifetime)
        if grants is None:
            skipped += 1
            continue
        out.extend(grants)
    if skipped:
        log.warning("me.delegation_rows_skipped module=%s count=%d", module.module, skipped)
    out.sort(key=lambda g: (g.granted_at, g.purpose))
    return out


def _end(work_out: Callable[..., dt.datetime], *times: dt.datetime | None) -> dt.datetime:
    """When a delegation ends; the last day of the calendar where the end lies beyond it. The
    row is never left out for that: what acts in the person's name stands on the page."""
    try:
        return work_out(*times)
    except OverflowError:
        return CALENDAR_END


def _row(
    raw: object, module: Module, holder: Holder, lifetime: DelegationLifetime
) -> list[Grant] | None:
    if not isinstance(raw, dict):
        return None
    did, purposes = raw.get("id"), raw.get("purposes")
    if not isinstance(did, str) or not DELEGATION_ID.match(did):
        return None
    if raw.get("state", "active") != "active":
        return []
    if not isinstance(purposes, list) or not purposes:
        return None
    if not all(isinstance(p, str) and 0 < len(p) <= PURPOSE_MAX for p in purposes):
        return None
    granted, raw_used = moment(raw.get("granted_at")), raw.get("last_redeemed_at")
    used = None if raw_used is None else moment(raw_used)
    if granted is None or (raw_used is not None and used is None):
        return None
    if used is not None and used < granted:
        return None
    out: list[Grant] = []
    for purpose in dict.fromkeys(purposes):
        if purpose not in PURPOSES or not purpose.startswith(holder.prefix):
            log.warning("me.delegation_foreign_purpose module=%s", module.module)
            continue
        out.append(
            Grant(
                module=module.module,
                id=did,
                purpose=purpose,
                granted_at=granted,
                last_used_at=used,
                valid_until=(
                    _end(lifetime.max_expires_at, granted)
                    if holder.shows_idle
                    else _end(lifetime.expires_at, granted, used)
                ),
                idle_until=_end(lifetime.expires_at, granted, used) if holder.shows_idle else None,
            )
        )
    return out


@dataclass(frozen=True)
class ServiceSystem:
    """A connected system that admits a service identity, with the modules acting there."""

    id: str
    title: Mapping[str, str]
    # Titles of the modules whose clients may act without a person, in catalog
    # order of the clients; None stands for clients the catalog names no module for.
    services: tuple[Mapping[str, str] | None, ...]


def _module_names(catalog: Catalog) -> list[tuple[str, Mapping[str, str]]]:
    """(add-on name, title) of the modules with a surface, longest name first."""
    out: dict[str, Mapping[str, str]] = {}
    for entry in catalog.entries.values():
        if entry.kind != "ui":
            continue
        name = entry.provider.removeprefix("core:").removeprefix("papaia-")
        title = entry.data.get("title")
        if name and isinstance(title, Mapping):
            out.setdefault(name, title)
    return sorted(out.items(), key=lambda item: (-len(item[0]), item[0]))


def _module_of(client: str, names: list[tuple[str, Mapping[str, str]]]) -> Mapping[str, str] | None:
    bare = client.removeprefix("papaia-")
    for name, title in names:
        if bare == name or bare.startswith(name + "-"):
            return title
    return None


def service_identities(catalog: Catalog | None) -> list[ServiceSystem]:
    """Per connected system that admits a service identity, who may act there without a
    person (ME-14-A4), ordered by entry id; systems without an approved client are left out."""
    if catalog is None:
        return []
    names = _module_names(catalog)
    out: list[ServiceSystem] = []
    for entry in sorted(catalog.entries.values(), key=lambda e: e.id):
        data = entry.data
        if entry.kind != "mcp" or "service" not in (data.get("identity") or ()):
            continue
        services: list[Mapping[str, str] | None] = []
        for client in data.get("azp") or ():
            title = _module_of(client, names) if isinstance(client, str) else None
            if title not in services:
                services.append(title)
        if not services:
            continue
        # Named modules first, "another service" once at the end.
        named = [t for t in services if t is not None]
        unnamed: list[Mapping[str, str] | None] = [None] if None in services else []
        out.append(ServiceSystem(entry.id, data["title"], (*named, *unnamed)))
    return out


def find(views: list[HolderView], module: str, did: str, purpose: str) -> Grant | None:
    for view in views:
        for grant in view.grants:
            if (grant.module, grant.id, grant.purpose) == (module, did, purpose):
                return grant
    return None
