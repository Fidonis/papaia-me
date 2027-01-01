"""What a module may point at in its own part of the area: itself, and nothing else.

A module of contract version 2 is known by its `me` entry in the platform catalog. Surfaces of
the same provider are its own pages. Two things follow from that and from nothing a module
sends:

* **A link.** A read-only text that is an address of the module itself is shown as a button. The
  address has to be `https` and to match scheme, host and port of one of its surfaces exactly.
  Any other address stays text: a module could otherwise lead a person from her own area to a
  page that only looks like a sign-in.
  Where an installation puts several modules on one host under different paths, "the module
  itself" means that whole host.
* **The grant page.** A collection with the role `delegation` holds what the person allowed the
  module to do in her name. The page on which she grants it is the target `delegation` of the
  module's own surface.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from urllib.parse import urlsplit

from papaia_kit.catalog import Catalog, Surface
from papaia_kit.ui.address import delegation_url

from app.core.delegations import holder_of
from app.core.registry import Group, Module

ROLE = "delegation"
TARGET = "delegation"
LINK_MAX = 2000
# Visible ASCII without quotes, angle brackets and the backslash browsers read as a slash.
_ADDRESS = re.compile(r"https://[!#-;=?-\[\]^-~]+")
_PORTS = {"https": 443, "http": 80}

Origin = tuple[str, str, int]


def _origin(address: str) -> Origin | None:
    """(scheme, host, port) of an absolute address; None with a user part or without a host."""
    try:
        parts = urlsplit(address)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme not in _PORTS or not host or "@" in parts.netloc:
        return None
    return parts.scheme, host, _PORTS[parts.scheme] if port is None else port


def own_surfaces(catalog: Catalog | None, module: Module) -> Iterator[Surface]:
    """The running surfaces of the provider of the module's `me` entry."""
    entry = catalog.entry(module.exposes) if catalog is not None and module.exposes else None
    if catalog is None or entry is None:
        return
    for surface in sorted(catalog.surfaces, key=lambda s: (s.order, s.id)):
        owner = catalog.entry(surface.entry_id)
        if owner is not None and owner.provider == entry.provider and surface.running:
            yield surface


def own_link(catalog: Catalog | None, module: Module, value: object) -> Surface | None:
    """The module's surface `value` is an address of, or None: then it is no link."""
    if not isinstance(value, str) or len(value) > LINK_MAX or not _ADDRESS.fullmatch(value):
        return None
    origin = _origin(value)
    if origin is None:
        return None
    return next((s for s in own_surfaces(catalog, module) if _origin(s.public_url) == origin), None)


def is_grant(module: Module, group: Group) -> bool:
    """A collection of what a module may do in the person's name. The role alone does not say
    so: a collection that names persons holds who stands in for her, and stays where it is.
    Flow and the assistant are asked at a route of their own (app.core.delegations)."""
    return (
        group.role == ROLE
        and group.collection
        and module.api >= 2  # noqa: PLR2004 - contract generation
        and holder_of(module) is None
        and not any(f.type == "person" for f in group.fields)
    )


def grant_page(catalog: Catalog | None, module: Module, return_to: str) -> str | None:
    """Where the person grants it: at the module itself, by the catalog. None without a target."""
    if catalog is None:
        return None
    for surface in own_surfaces(catalog, module):
        address = delegation_url(catalog, surface.id, return_to)
        # The name of a surface is resolved in the whole catalog, so the result is measured.
        if address is not None and _origin(address) == _origin(surface.public_url):
            return address
    return None
