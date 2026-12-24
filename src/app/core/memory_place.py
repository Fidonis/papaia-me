"""Which memory an installation has, and where the area shows it.

The memory of the platform is the core service `papaia-memory` (`platform_memory`), a
module of the registry like any other. While the core renders it, `/memory` is its page,
and the memory an add-on keeps for itself (`memory`) is a part of that page.
"""

from __future__ import annotations

from app.core.registry import Module, Registry

MODULE = "papaia-memory"
AUDIENCE = "papaia-memory"
CONTRACT = 2


def of(registry: Registry, hidden: set[str]) -> Module | None:
    """The memory of the platform, while the core renders it and lets the person in."""
    module = next((m for m in registry.modules if m.module == MODULE), None)
    if module is None or module.module in hidden:
        return None
    fits = module.api == CONTRACT and module.endpoint.audience == AUDIENCE
    return module if fits else None


def is_own(module: Module) -> bool:
    return module.module == MODULE and module.endpoint.audience == AUDIENCE


def page_of(group_id: str) -> str:
    """The part of the page that shows a group of the declaration."""
    parts = {"learning": "/memory/settings", "proposals": "/memory/proposals"}
    return parts.get(group_id, "/memory")


def addon_page(registry: Registry, hidden: set[str]) -> str:
    """Where the memory of an add-on is shown: `/memory`, or a part of that page while
    the platform keeps a memory itself."""
    return "/memory" if of(registry, hidden) is None else "/memory/assistant"
