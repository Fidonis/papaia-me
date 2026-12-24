"""A world with the memory of the platform: the declaration and catalog entry the core
renders, the service's stand-in, and people with entries, teams and suggestions (all
synthetic). The tests and the design server use it alike."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from test_contract_v2 import catalog_doc, me_entry

from conftest import FIXTURES, World
from standins.idp import PEOPLE
from standins.platform_memory import (
    AUDIENCE,
    BASE,
    Own,
    PlatformMemory,
    SharedEntry,
    Suggested,
    Team,
)

ANNA = PEOPLE["anna"].sub
BEN = PEOPLE["ben"].sub
HOST = "papaia-memory"
ENTRY = "memory.me"
SALES = Team("3f0c7a52-1111-4000-8000-000000000001", "Vertrieb", "/vertrieb")
INSIDE = Team("3f0c7a52-1111-4000-8000-000000000002", "Innendienst", "/vertrieb/innendienst")
FIELD = Team("3f0c7a52-1111-4000-8000-000000000003", "Außendienst", "/vertrieb/aussendienst")
OTHER = Team("3f0c7a52-1111-4000-8000-000000000004", "Einkauf", "/einkauf")


def declaration() -> dict[str, Any]:
    raw = yaml.safe_load((FIXTURES / "platform-memory.yaml").read_text(encoding="utf-8"))
    section: dict[str, Any] = raw["personal_settings"]
    return section


def catalog_entry(**extra: object) -> dict[str, Any]:
    """The catalog entry of kind `me` the core renders for its profile `memory`."""
    address = f"http://{HOST}:8080{BASE}"
    return me_entry(ENTRY, address, AUDIENCE, provider="core:memory", trust="platform", **extra)


def install(world: World, *declarations: dict[str, Any], entries: tuple[Any, ...] = ()) -> None:
    """The registry and the catalog with the memory and whatever else is given."""
    registry = world.config_dir / "personal-settings" / "registry.yaml"
    registry.write_text(
        json.dumps({"registry": 1, "modules": [*declarations, declaration()]}), "utf-8"
    )
    folder: Path = world.config_dir / "platform"
    folder.mkdir(exist_ok=True)
    doc = catalog_doc(*entries, catalog_entry())
    (folder / "services.json").write_text(json.dumps(doc), "utf-8")


def service(world: World) -> PlatformMemory:
    """The stand-in with Anna, who keeps the team Vertrieb, and Ben, a member of it."""
    m = PlatformMemory(world.idp)
    m.teams = [SALES, INSIDE, FIELD, OTHER]
    m.members = {ANNA: [INSIDE.id], BEN: [SALES.id]}
    m.editors = {SALES.id: {ANNA}}
    m.own[ANNA] = [
        Own("Antworten gern in Stichpunkten.", "rule", at="2026-12-01T08:00:00Z"),
        Own("Arbeitet halbtags, dienstags bis donnerstags.", "fact", origin="said"),
        Own("Tabellen lieber als Fließtext.", "rule", module="work", origin="learned"),
        Own("Betreut die Kunden in Niederbayern.", "fact", module="chat"),
    ]
    old = m.own[ANNA][1]
    m.own[ANNA] += [
        Own(
            "Arbeitet seit Dezember in Vollzeit.",
            "fact",
            origin="learned",
            state="proposed",
            replaces=old.id,
            at="2026-12-22T10:30:00Z",
        ),
        Own(
            "Möchte Zahlen immer mit Quelle.",
            "rule",
            origin="learned",
            state="proposed",
            at="2026-12-23T15:05:00Z",
        ),
    ]
    m.own[BEN] = [Own("Ben trinkt keinen Kaffee.")]
    m.versions = [
        SharedEntry(None, "Kundendaten nie in Beispielen verwenden.", "rule", binding=True),
        SharedEntry(None, "Wir sprechen Kunden mit Sie an.", "rule"),
        SharedEntry(None, "Der Firmensitz ist Passau.", "fact", data_class="public"),
        SharedEntry(SALES.id, "Preise nennen wir nur nach Freigabe.", "rule", binding=True),
        SharedEntry(SALES.id, "Angebote enden mit dem Liefertermin.", "rule", author=BEN),
        SharedEntry(SALES.id, "Rabattstaffel B gilt bis März.", "fact", data_class="confidential"),
        SharedEntry(INSIDE.id, "Die Hotline ist von 8 bis 16 Uhr besetzt.", "fact"),
    ]
    m.suggestions = [
        Suggested(None, ANNA, "Reisekosten stehen im Handbuch, Kapitel 4.", "fact"),
        Suggested(SALES.id, BEN, "Skonto erwähnen wir nur auf Nachfrage."),
    ]
    return m


def connect(world: World) -> PlatformMemory:
    m = service(world)
    world.net.add(HOST, m.app())
    install(world)
    return m
