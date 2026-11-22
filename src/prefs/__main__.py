"""Entry point of the service `prefs` in the image: `python -m prefs` (port 8080)."""

from __future__ import annotations

import logging
import os

import uvicorn

from app import envcontract
from prefs.main import create_app

PORT = 8080


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    # ME-26-A2: a variable given but not read is named at start, without its value.
    envcontract.report(os.environ, "prefs")
    uvicorn.run(
        create_app(),
        host="0.0.0.0",  # noqa: S104 - inside the container; reached only over the platform network
        port=PORT,
        # One worker: the kit runs exactly one audit delivery loop per source.
        workers=1,
        server_header=False,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
