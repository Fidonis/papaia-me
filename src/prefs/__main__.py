"""Entry point of the service `prefs` in the image: `python -m prefs` (port 8080)."""

from __future__ import annotations

import uvicorn

from prefs.main import create_app

PORT = 8080


def main() -> None:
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
