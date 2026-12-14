"""Tasks of an add-on on the overview: its name and its link come from the catalog.

An add-on that serves the task routes (papaia-kit#109) answers in its add-on name
(`espocrm`), while its interface in the catalog has an id of its own (`crm`). The
overview shows the surface's title as the source and links into that surface.
"""

from __future__ import annotations

import json
from types import MappingProxyType
from typing import Any

from papaia_kit import tasks as pk_tasks
from papaia_kit.catalog import Catalog, content_hash, parse_services

from app.core.tasks import shown


def _entry(**fields: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"version": "0.1.0", "identity": ["person"], "trust": "addon"}
    entry.update(fields)
    entry["content_hash"] = content_hash(entry)
    return entry


def _catalog() -> Catalog:
    crm_ui = _entry(
        id="espocrm.web",
        provider="espocrm",
        kind="ui",
        title={"de": "CRM", "en": "CRM"},
        state="running",
        ui=[
            {
                "id": "crm",
                "title": {"de": "Kundenverwaltung", "en": "Customers"},
                "icon": "briefcase",
                "order": 40,
                "public_url": "https://crm.example.test/",
                "visible_for_roles": ["espocrm-user"],
                "opens_in": "new_tab",
            }
        ],
    )
    flow_ui = _entry(
        id="flow.console",
        provider="papaia-flow",
        kind="ui",
        title={"de": "Flow", "en": "Flow"},
        state="running",
        ui=[
            {
                "id": "flow",
                "title": {"de": "Flow", "en": "Flow"},
                "icon": "flow",
                "order": 30,
                "public_url": "https://flow.example.test/",
                "visible_for_roles": [],
                "opens_in": "same_tab",
            }
        ],
    )
    doc = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-12-14T10:00:00Z",
        "addon_api": 7,
        "identity": {
            "issuer": "https://id.test/realms/papaia",
            "token_endpoint_internal": "http://keycloak:8080/realms/papaia/token",
            "jwks_uri_internal": "http://keycloak:8080/realms/papaia/certs",
        },
        "services": [crm_ui, flow_ui],
        "models": [],
    }
    return parse_services(json.dumps(doc).encode())


def _item(source: str, number: int, href: str) -> dict[str, Any]:
    return {
        "format": "papaia.task-item/1",
        "id": f"{source}:task:{number}",
        "source": source,
        "kind": "review",
        "title": {"de": f"Aufgabe {number}", "en": f"Task {number}"},
        "href": href,
        "due_at": None,
    }


def _collected(*items: dict[str, Any]) -> pk_tasks.Collected:
    return pk_tasks.Collected(
        tasks=items,
        count=len(items),
        overdue=0,
        unavailable=(),
        revisions=MappingProxyType({}),
    )


def test_an_addon_task_shows_its_surface_title_and_links_into_it() -> None:
    collected = _collected(
        _item("flow", 1, "/runs/1"), _item("espocrm", 2, "/"), _item("unknown", 3, "/x")
    )
    de = shown(collected, _catalog(), "de")
    assert [(t.source, t.href) for t in de.items] == [
        ("Flow", "https://flow.example.test/runs/1"),
        ("Kundenverwaltung", "https://crm.example.test/"),
        ("unknown", None),
    ]
    en = shown(collected, _catalog(), "en")
    assert [t.source for t in en.items] == ["Flow", "Customers", "unknown"]
