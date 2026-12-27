"""'Alle Daten exportieren' as a ZIP built while it is sent (MF-31), and the
partial export of the memory.

`build_archive` takes the parts of the modules one after the other and writes
`<module>.json` for each part that arrived, then `index.json` (creation time,
installation, per module its contract version, status, file and size, and the
services that are not connected) and `LIESMICH.txt` (German and English: what is
in the archive, what each status means, what is missing and whom to ask). It
knows neither sessions nor HTTP, so every way to an export builds the same file.
The archive goes to the caller chunk by chunk through a small buffer; nothing
touches the disk and the archive never claims to be complete when it is not.

The memory export takes the table `memory_entries` from the export of every
module whose summary names the memory, as the category `memory_entries` (the
table's name) or `memory` (contract version 2, the assistant), and nothing else
of it. The memory of the platform exports in a format of its own
(`papaia.memory-export/1`); its `entries` are the rows then, and what waits from the
person for the company and her teams comes along (`suggestions`, `contributions`).
"""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from collections.abc import AsyncIterable, AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.auth.session import Session
from app.core.modules import Malformed, ModuleClient, gather_exports, parse_json
from app.core.registry import Registry

MEMORY_CATEGORY = "memory_entries"
# Summary categories that hold the memory: the table's name, or `memory` (version 2).
MEMORY_CATEGORIES = (MEMORY_CATEGORY, "memory")
# The export of the core service `papaia-memory`.
PLATFORM_FORMAT = "papaia.memory-export/1"
# What that export holds of the person besides her entries.
PLATFORM_WAITING = ("suggestions", "contributions")
README = "LIESMICH.txt"
INDEX = "index.json"
# The client's result of a module export -> (status in the archive, reason).
STATUS: dict[str, tuple[str, str | None]] = {
    "included": ("ok", None),
    "none": ("missing", "no_export"),
    "invalid": ("missing", "invalid"),
    "too_large": ("truncated", "too_large"),
    "unreachable": ("unavailable", "no_answer"),
    "step_up_required": ("unavailable", "step_up_required"),
}
NO_CONTACT = {
    "de": "Kontakt nicht hinterlegt, bitte an die Verwaltung wenden",
    "en": "no contact set up, please ask the administration",
}


@dataclass(frozen=True)
class Part:
    """What one module delivered for the archive."""

    module: str
    title: Mapping[str, str]
    contract_version: int
    status: str  # ok | missing | truncated | unavailable
    raw: bytes | None = None
    reason: str | None = None


class _Sink(io.RawIOBase):
    """A write-only, non-seekable stream; zipfile then writes data descriptors."""

    def __init__(self) -> None:
        self.buffer = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        self.buffer.extend(data)
        return len(data)

    def take(self) -> bytes:
        out = bytes(self.buffer)
        self.buffer.clear()
        return out


def _size(n: int) -> str:
    for unit, factor in (("MiB", 1024 * 1024), ("KiB", 1024)):
        if n >= factor and n % factor == 0:
            return f"{n // factor} {unit}"
    return f"{n} bytes"


def _readme(
    index: Mapping[str, Any], contact: str | None, limit_bytes: int, installation: str
) -> str:
    modules: list[Mapping[str, Any]] = index["modules"]
    others: list[Mapping[str, Any]] = index["not_connected"]
    lines: list[str] = []
    for lang in ("de", "en"):
        de = lang == "de"
        who = contact or NO_CONTACT[lang]
        lines += [
            f"Meine Daten: Export aus {installation}"
            if de
            else f"My data: export from {installation}",
            ("Erstellt: " if de else "Created: ") + index["created_at"],
            "",
            "index.json: Inhaltsübersicht mit Erstellzeit, Modulen, Version des Vertrags je Modul "
            "und den Diensten, die nicht angeschlossen sind."
            if de
            else "index.json: contents with creation time, modules, contract version per module "
            "and the services that are not connected.",
            "<modul>.json: was das Modul über Sie gespeichert hat, unverändert als JSON."
            if de
            else "<module>.json: what the module keeps about you, unchanged, as JSON.",
            "",
            "status: ok = enthalten; missing = kein verwertbarer Export des Moduls; "
            "truncated = größer als die Grenze, nicht enthalten; unavailable = das Modul hat "
            "nicht geantwortet oder eine frische Anmeldung verlangt."
            if de
            else "status: ok = included; missing = no usable export from the module; "
            "truncated = larger than the limit, not included; unavailable = the module did not "
            "answer or asked for a fresh sign-in.",
            "",
        ]
        gaps = [m for m in modules if m["status"] != "ok"]
        if gaps or others:
            lines.append("Dieser Export ist unvollständig." if de else "This export is incomplete.")
        for m in gaps:
            title = m["title"].get(lang) or m["module"]
            if m["status"] == "truncated":
                lines.append(
                    f"Der Export von {title} war größer als {_size(limit_bytes)}. "
                    f"Fordern Sie ihn über {who} an."
                    if de
                    else f"The export of {title} was larger than {_size(limit_bytes)}. "
                    f"Request it through {who}."
                )
            else:
                lines.append(f"{title}: {m['status']}")
        if others:
            names = ", ".join(n["title"].get(lang) or n["id"] for n in others)
            lines.append(
                f"Nicht angeschlossen und nicht enthalten: {names}. "
                f"Auskunft erhalten Sie über {who}."
                if de
                else f"Not connected and not included: {names}. Ask {who}."
            )
        lines += [("Datenschutzkontakt: " if de else "Data protection contact: ") + who, "", ""]
    return "\n".join(lines)


async def build_archive(
    parts: AsyncIterable[Part],
    *,
    installation: str,
    not_connected: Sequence[Mapping[str, Any]],
    contact: str | None,
    limit_bytes: int,
    now: datetime | None = None,
) -> AsyncIterator[bytes]:
    """The archive of MF-31 as chunks, built from the parts as they arrive."""
    created = (now or datetime.now(UTC)).astimezone()
    stamp = created.timetuple()[:6]
    sink = _Sink()
    index: dict[str, Any] = {
        "created_at": created.isoformat(timespec="seconds"),
        "installation": installation,
        "complete": False,
        "modules": [],
        "not_connected": [dict(n) for n in not_connected],
    }

    def entry(name: str) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name, date_time=stamp)
        info.compress_type = zipfile.ZIP_DEFLATED
        return info

    with zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        async for part in parts:
            raw = part.raw if part.status == "ok" else None
            row: dict[str, Any] = {
                "module": part.module,
                "title": dict(part.title),
                "contract_version": part.contract_version,
                "status": part.status if raw is not None or part.status != "ok" else "missing",
                "file": f"{part.module}.json" if raw is not None else None,
                # The module's exit schema is not in the catalog; the module repository has it.
                "schema": None,
                "bytes": len(raw) if raw is not None else 0,
            }
            if row["status"] != "ok":
                row["reason"] = part.reason
            index["modules"].append(row)
            if raw is not None:
                with archive.open(entry(row["file"]), mode="w") as out:
                    out.write(raw)
            del raw
            chunk = sink.take()
            if chunk:
                yield chunk
        index["complete"] = not index["not_connected"] and all(
            m["status"] == "ok" for m in index["modules"]
        )
        archive.writestr(entry(INDEX), json.dumps(index, ensure_ascii=False, indent=2))
        archive.writestr(entry(README), _readme(index, contact, limit_bytes, installation))
    yield sink.take()


async def _parts(client: ModuleClient, session: Session, registry: Registry) -> AsyncIterator[Part]:
    async for module, result, raw in gather_exports(client, session, registry.modules):
        if result == "forbidden":
            # A module the person may not use is not shown anywhere (concept 3.3).
            continue
        status, reason = STATUS.get(result, ("unavailable", "no_answer"))
        yield Part(module.module, module.title, module.api, status, raw, reason)
        del raw


def stream_export(
    client: ModuleClient,
    session: Session,
    registry: Registry,
    *,
    installation: str,
    contact: str | None,
    limit_bytes: int,
) -> AsyncIterator[bytes]:
    """The person's own export: the connected modules in the order of the registry."""
    return build_archive(
        _parts(client, session, registry),
        installation=installation,
        not_connected=[
            {"id": n.id, "title": n.title, "hint": n.hint} for n in registry.not_connected
        ],
        contact=contact,
        limit_bytes=limit_bytes,
    )


def _memory(raw: bytes) -> dict[str, list[Any]] | None:
    """The memory in a module's export as `entries`, with what else the platform's memory
    holds of the person; None when the export does not have it."""
    try:
        body = parse_json(raw)
    except Malformed:
        return None
    if isinstance(body, dict) and body.get("format") == PLATFORM_FORMAT:
        names = ("entries", *(n for n in PLATFORM_WAITING if n in body))
        found = {name: body.get(name) for name in names}
    else:
        tables = body.get("tables") if isinstance(body, dict) else None
        found = {"entries": tables.get(MEMORY_CATEGORY) if isinstance(tables, dict) else None}
    lists = {name: rows for name, rows in found.items() if isinstance(rows, list)}
    return lists if len(lists) == len(found) else None


async def memory_export(
    client: ModuleClient, session: Session, registry: Registry
) -> dict[str, Any] | None:
    """The memory of the person in every module that holds one; None when a module
    asks for a fresh sign-in (its check is the control, ME-33-A2)."""
    shown = [m for m in registry.modules if m.module not in session.hidden_modules]
    summaries = await asyncio.gather(*(client.summary(session, m) for m in shown))
    holders = [
        s.module
        for s in summaries
        if s.state == "ok" and any(c.id in MEMORY_CATEGORIES for c in s.categories)
    ]
    modules: list[dict[str, Any]] = []
    for module in holders:
        status, raw = await client.export(session, module)
        if status == "step_up_required":
            return None
        found = _memory(raw) if raw is not None else None
        if status == "included" and found is None:
            status = "missing"
        modules.append(
            {
                "module": module.module,
                "title": module.title,
                "status": status,
                **(found if found is not None else {"entries": []}),
            }
        )
        del raw
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "category": MEMORY_CATEGORY,
        "complete": all(m["status"] == "included" for m in modules),
        "modules": modules,
    }
