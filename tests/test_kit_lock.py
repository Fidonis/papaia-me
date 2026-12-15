"""The vendored kit: kit.lock, the folder and uv.lock name the same version and digest."""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import tarfile
import tomllib
from importlib import metadata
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


# Release build record of kit 0.4.0, the release with the shell in the look of the
# manager (MIT): the build of the tagged commit with `make release`, checked
# with `make release-verify TAG=v0.4.0`. A build of the same version from another
# commit differs only in commit, source_date_epoch and checksums.
KIT_RELEASE = {
    "version": "0.4.0",
    "commit": "0327a36243ff414018b6253446c5c4c343dc2729",
    "source_date_epoch": 1797373050,
    "files": {
        "vendor/papaia-kit/0.4.0/papaia_kit-0.4.0-py3-none-any.whl": (
            "b303b52b9d0cb2f4fc4def2f4f2800a23052d6a0c710dff00981b714a5d6fc68"
        ),
        "vendor/papaia-kit/0.4.0/papaia-kit-0.4.0.tgz": (
            "eceed8a1d3919cfda61929d2b40dc59a9dadcd73140c16efece7db110f8602e7"
        ),
    },
}

# The superseded build of 0.1.0 (commit and checksums), built from its parts so
# that this file does not name it. Only history lines in CHANGELOG.md may.
_SUPERSEDED = (
    "0ce" + "412759e840ce6f8dfce0c6ad14e7180ac8a55",
    "6ce" + "3870703605ec0a710256abe74d94c29e2f8bbac681294477471ef36419299",
    "492" + "5ab93bfe883623cd37ac314dff00dc655d2944dbc10ebc70d540f287e9c5d",
)

# Kit versions that were never released: the internal milestones before the first
# public release. A file that names one of them next to the kit is stale. 0.1.1
# and 0.2.0 were released later, so the series 0.1.x and 0.2.x are real ones.
_INTERNAL = r"0\.1\.[2-9]|0\.2\.[1-9]"
_KIT_LINE = re.compile(
    rf"(?<![a-z])kit(?![a-z]).*?(?<![0-9.])({_INTERNAL})(?![0-9])", re.IGNORECASE
)
_KIT_PATH = re.compile(rf"papaia[-_]kit[-_/=]+({_INTERNAL})(?![0-9])")


def test_vendored_kit_is_the_release_0_4_0() -> None:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    assert lock["version"] == KIT_RELEASE["version"]
    assert lock["commit"] == KIT_RELEASE["commit"]
    assert lock["source_date_epoch"] == KIT_RELEASE["source_date_epoch"]
    assert {e["path"]: e["sha256"] for e in lock["files"]} == KIT_RELEASE["files"]
    for path, digest in KIT_RELEASE["files"].items():
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest, path
    folders = sorted(p.name for p in (ROOT / "vendor" / "papaia-kit").iterdir())
    assert folders == ["0.4.0"], "only the vendored version stays in vendor/"
    assert papaia_kit.__version__ == "0.4.0"
    assert metadata.version("papaia-kit") == "0.4.0"


def test_no_file_names_the_superseded_kit_build() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode()
    prefixes = tuple(value[:7] for value in _SUPERSEDED)
    found = []
    for name in filter(None, tracked.split("\0")):
        path = ROOT / name
        if name == "CHANGELOG.md" or name.startswith("vendor/") or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if any(prefix in line for prefix in prefixes):
                found.append(f"{name}:{number}")
    assert found == []


def test_vendored_kit_is_mit_licensed() -> None:
    assert metadata.metadata("papaia-kit")["License-Expression"] == "MIT"
    rows = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8").splitlines()
    wheel = [r for r in rows if r.startswith("| papaia-kit |")]
    npm = [r for r in rows if r.startswith("| @papaia/kit ")]
    assert len(wheel) == 1 and wheel[0].startswith("| papaia-kit | 0.4.0 | MIT |")
    assert len(npm) == 1 and npm[0].startswith("| @papaia/kit (npm package, 0.4.0) | MIT |")


def test_no_file_names_an_internal_kit_version() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout.decode()
    found = []
    for name in filter(None, tracked.split("\0")):
        path = ROOT / name
        if name.startswith("vendor/") or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if _KIT_PATH.search(line) or _KIT_LINE.search(line):
                found.append(f"{name}:{number}")
    assert found == []


def test_internal_kit_version_patterns() -> None:
    # Built from their parts, so that this file names no internal version itself.
    internal = [f"0.{minor}.{patch}" for minor, patch in ((1, 2), (1, 5), (2, 1), (2, 2), (2, 9))]
    for number in internal:
        for line in (
            f"- Kit {number} vendored",
            f"COPY vendor/papaia-kit/{number} /srv",
            f'"papaia-kit=={number}",',
            f"./vendor/papaia-kit/{number}/papaia_kit-{number}-py3-none-any.whl",
            f"(`papaia_kit.exchange` {number}, vendored",
        ):
            assert _KIT_PATH.search(line) or _KIT_LINE.search(line), line
    for line in (
        "- Kit 0.1.0 vendored",
        "COPY vendor/papaia-kit/0.1.0 /srv",
        "- Kit 0.2.0 vendored",
        "- Kit 0.3.1 vendored",
        "- Kit 0.4.0 vendored",
        "papaia-kit==0.1.1",
        "kit 0.2.x and 0.1.x",
        'compose.replace("papaia-me:0.1.0", "papaia-me:0.1.1")',
        "| jsonschema | 4.26.0 | MIT | Transitive (papaia-kit: audit) |",
        "kit 10.2.1 or 0.2.10",
        f"a toolkit {internal[3]}",
    ):
        assert not (_KIT_PATH.search(line) or _KIT_LINE.search(line)), line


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
    assert requirements.count("vendor/papaia-kit/") == 1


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
