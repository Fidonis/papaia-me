"""The vendored kit: kit.lock, the folder and uv.lock name the same version and digest."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tomllib
from importlib.resources import files
from pathlib import Path

import papaia_kit
import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_kit_lock_folder_and_uv_lock_agree() -> None:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version = lock["version"]
    files = [entry for entry in lock["files"] if entry["path"].endswith(".whl")]
    assert files, "kit.lock lists no wheel"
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


def test_kit_lock_names_the_npm_package_with_its_digest() -> None:
    # pk-conform of the design check comes from `npm pack` of the kit's js/ folder at
    # the locked commit, vendored next to the wheel (scripts/design-tools.sh).
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version = lock["version"]
    vendored = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "vendor").rglob("*.tgz"))
    (entry,) = [e for e in lock["files"] if e["path"].endswith(".tgz")]
    assert vendored == [entry["path"]] == [f"vendor/papaia-kit/{version}/papaia-kit-{version}.tgz"]
    data = (ROOT / entry["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == entry["sha256"]

    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        names = set(tar.getnames())
        manifest = tar.extractfile("package/package.json")
        assert manifest is not None
        package = json.loads(manifest.read())
    assert package["name"] == "@papaia/kit"
    assert package["version"] == version
    assert {"package/LICENSE", "package/bin/pk-conform.ts"} <= names
    assert all(name.startswith("package/") for name in names)

    # The peers are installed in the versions the kit pins (contract/specimen.yaml).
    contract = files("papaia_kit") / "_data" / "contract"
    specimen = yaml.safe_load((contract / "specimen.yaml").read_text(encoding="utf-8"))
    design = ROOT / "scripts" / "design"
    tools = json.loads((design / "package.json").read_text(encoding="utf-8"))
    assert tools["dependencies"] == {
        "axe-core": specimen["tools"]["axe_core"],
        "playwright-core": specimen["tools"]["playwright"],
    }
    assert package["peerDependencies"] == tools["dependencies"]
    tools_lock = json.loads((design / "package-lock.json").read_text(encoding="utf-8"))
    for name, pinned in tools["dependencies"].items():
        locked = tools_lock["packages"][f"node_modules/{name}"]
        assert locked["version"] == pinned
        assert locked["integrity"].startswith("sha512-")
