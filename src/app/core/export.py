"""'Alles exportieren' as a ZIP built while it is sent (concept 3.5), and the
partial export of the memory.

One JSON file per module plus `index.json` that says which modules are in it,
which were unreachable and which platform services do not take part, so the
archive never claims to be complete. The archive is written into a small
buffer that is handed to the browser chunk by chunk; nothing touches the disk.

The memory export takes the category `memory_entries` from the export of every
module whose summary names that category (`tables.<category>` of the export,
where the category id is the table's name) and nothing else of it.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

from app.auth.session import Session
from app.core.modules import Malformed, ModuleClient, gather_exports, parse_json
from app.core.registry import Registry

MEMORY_CATEGORY = "memory_entries"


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


async def stream_export(
    client: ModuleClient, session: Session, registry: Registry
) -> AsyncIterator[bytes]:
    sink = _Sink()
    stamp = time.localtime()[:6]
    index: dict[str, Any] = {
        "complete": False,
        "note": "Only modules connected to the personal settings area are included.",
        "modules": [],
        "not_connected": [
            {"id": n.id, "title": n.title, "hint": n.hint} for n in registry.not_connected
        ],
    }
    with zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        async for module, status, raw in gather_exports(client, session, registry.modules):
            if status == "forbidden":
                # A module the person may not use is not shown anywhere (concept 3.3).
                continue
            index["modules"].append(
                {
                    "module": module.module,
                    "title": module.title,
                    "status": status,
                    "erasure": module.data.erasure,
                }
            )
            if raw is not None:
                info = zipfile.ZipInfo(f"{module.module}.json", date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                with archive.open(info, mode="w") as entry:
                    entry.write(raw)
                del raw
            chunk = sink.take()
            if chunk:
                yield chunk
        info = zipfile.ZipInfo("index.json", date_time=stamp)
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, json.dumps(index, ensure_ascii=False, indent=2))
    yield sink.take()


def _entries(raw: bytes) -> list[Any] | None:
    """The rows of the memory category in a module's export, or None."""
    try:
        body = parse_json(raw)
    except Malformed:
        return None
    tables = body.get("tables") if isinstance(body, dict) else None
    rows = tables.get(MEMORY_CATEGORY) if isinstance(tables, dict) else None
    return rows if isinstance(rows, list) else None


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
        if s.state == "ok" and any(c.id == MEMORY_CATEGORY for c in s.categories)
    ]
    modules: list[dict[str, Any]] = []
    for module in holders:
        status, raw = await client.export(session, module)
        if status == "step_up_required":
            return None
        rows = _entries(raw) if raw is not None else None
        if status == "included" and rows is None:
            status = "missing"
        modules.append(
            {
                "module": module.module,
                "title": module.title,
                "status": status,
                "entries": rows if rows is not None else [],
            }
        )
        del raw
    return {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "category": MEMORY_CATEGORY,
        "complete": all(m["status"] == "included" for m in modules),
        "modules": modules,
    }
