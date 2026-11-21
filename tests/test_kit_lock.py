"""The vendored kit: kit.lock, the folder and uv.lock name the same version and digest."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_kit_lock_folder_and_uv_lock_agree() -> None:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version = lock["version"]
    files = lock["files"]
    assert files, "kit.lock lists no file"
    vendored = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "vendor").rglob("*.whl"))
    assert vendored == sorted(entry["path"] for entry in files)

    uv_lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    (kit,) = [p for p in uv_lock["package"] if p["name"] == "papaia-kit"]
    assert kit["version"] == version
    assert kit["source"] == {"path": files[0]["path"]}
    for entry in files:
        path = ROOT / entry["path"]
        assert f"/{version}/" in entry["path"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        assert digest == entry["sha256"]
        assert {"filename": path.name, "hash": f"sha256:{digest}"} in [
            {"filename": w["filename"], "hash": w["hash"]} for w in kit.get("wheels", [])
        ]

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert f"papaia-kit=={version}" in pyproject["project"]["dependencies"]
    assert pyproject["tool"]["uv"]["sources"]["papaia-kit"] == {"path": files[0]["path"]}
