"""'Alles exportieren' as a ZIP built while it is sent (concept 3.5).

One JSON file per module plus `index.json` that says which modules are in it,
which were unreachable and which platform services do not take part, so the
archive never claims to be complete. The archive is written into a small
buffer that is handed to the browser chunk by chunk; nothing touches the disk.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from collections.abc import AsyncIterator
from typing import Any

from app.auth.session import Session
from app.core.modules import ModuleClient, gather_exports
from app.core.registry import Registry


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
