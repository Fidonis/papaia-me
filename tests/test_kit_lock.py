"""The vendored kit: kit.lock, the folder and uv.lock name the same version and digest."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path

import papaia_kit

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


def test_vendored_kit_is_0_2_2() -> None:
    # The design layer, the component macros and the design checks come with 0.2.0;
    # 0.2.1 fixes the description list, the unavailable card, the welcome target and
    # the sidebar column and adds the design checks narrow-text and outline; 0.2.2
    # names the brand link by its visible text (WCAG 2.5.3).
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    assert lock["version"] == "0.2.2"
    assert lock["commit"] == "f45bf964422eecaa42f17c3bf2603f5099b747e2"
    folders = sorted(p.name for p in (ROOT / "vendor" / "papaia-kit").iterdir())
    assert folders == ["0.2.2"], "only the vendored version stays in vendor/"
    assert papaia_kit.__version__ == "0.2.2"


def test_image_installs_and_labels_the_locked_kit() -> None:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version = lock["version"]
    wheel = lock["files"][0]
    dockerfile = (ROOT / "docker" / "me" / "Dockerfile").read_text(encoding="utf-8")
    assert f"COPY vendor/papaia-kit/{version} /srv/vendor/papaia-kit/{version}\n" in dockerfile
    labels = [line for line in dockerfile.splitlines() if "platform-kit=" in line]
    assert labels == [f'LABEL de.fidonis.platform-kit="{version}"']
    requirements = (ROOT / "docker" / "me" / "requirements.txt").read_text(encoding="utf-8")
    assert f"./{wheel['path']} \\\n    --hash=sha256:{wheel['sha256']}" in requirements
    assert "papaia-kit/0.1." not in requirements
