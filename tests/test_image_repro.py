"""scripts/image_repro.py: two cold builds of one commit, compared by index digest."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from image_repro import build_command, differences, read_layout, reproduce

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "image_repro.py"
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def _put(layout: Path, data: dict[str, object]) -> str:
    raw = json.dumps(data, sort_keys=True).encode()
    digest = hashlib.sha256(raw).hexdigest()
    (layout / "blobs" / "sha256").mkdir(parents=True, exist_ok=True)
    (layout / "blobs" / "sha256" / digest).write_bytes(raw)
    return f"sha256:{digest}"


def make_layout(layout: Path, layer_tag: str = "same") -> None:
    entries = []
    for arch in ("amd64", "arm64"):
        config = _put(layout, {"architecture": arch})
        layers = [
            {"digest": "sha256:" + hashlib.sha256(f"base-{arch}".encode()).hexdigest()},
            {"digest": "sha256:" + hashlib.sha256(f"{layer_tag}-{arch}".encode()).hexdigest()},
        ]
        manifest = _put(
            layout, {"mediaType": MANIFEST, "config": {"digest": config}, "layers": layers}
        )
        entries.append(
            {
                "mediaType": MANIFEST,
                "digest": manifest,
                "platform": {"os": "linux", "architecture": arch},
            }
        )
    index = _put(layout, {"mediaType": INDEX, "manifests": entries})
    (layout / "index.json").write_text(
        json.dumps({"manifests": [{"mediaType": INDEX, "digest": index}]}), encoding="utf-8"
    )


def test_a_layout_is_read_per_platform(tmp_path: Path) -> None:
    make_layout(tmp_path)
    image = read_layout(tmp_path)
    assert sorted(image.manifests) == ["linux/amd64", "linux/arm64"]
    assert all(len(layers) == 2 for layers in image.layers.values())


def test_equal_builds_have_no_difference(tmp_path: Path) -> None:
    make_layout(tmp_path / "a")
    make_layout(tmp_path / "b")
    first, second = read_layout(tmp_path / "a"), read_layout(tmp_path / "b")
    assert first.index == second.index
    assert differences(first, second) == []


def test_a_differing_layer_is_named_per_platform(tmp_path: Path) -> None:
    make_layout(tmp_path / "a", "one")
    make_layout(tmp_path / "b", "two")
    first, second = read_layout(tmp_path / "a"), read_layout(tmp_path / "b")
    lines = differences(first, second)
    assert [line.split(" ")[:3] for line in lines if " layer " in line] == [
        ["linux/amd64:", "layer", "2"],
        ["linux/arm64:", "layer", "2"],
    ]
    assert not any(" layer 1 " in line for line in lines)


def test_a_foreign_digest_is_refused(tmp_path: Path) -> None:
    (tmp_path / "index.json").write_text(
        json.dumps({"manifests": [{"mediaType": INDEX, "digest": "sha256:../../etc"}]})
    )
    with pytest.raises(Exception, match="unexpected digest"):
        read_layout(tmp_path)


def test_the_build_is_cold_for_both_platforms_without_attestations(tmp_path: Path) -> None:
    command = build_command(
        tmp_path / "src", tmp_path / "out", "0.1.0", "c" * 40, epoch="1795638341", builder=None
    )
    assert command[:3] == ["docker", "buildx", "build"]
    assert "--no-cache" in command
    assert command[command.index("--platform") + 1] == "linux/amd64,linux/arm64"
    assert "SOURCE_DATE_EPOCH=1795638341" in command
    assert "--provenance=false" in command
    assert "--sbom=false" in command
    output = command[command.index("--output") + 1].split(",")
    assert {"type=oci", "tar=false", "rewrite-timestamp=true", "oci-mediatypes=true"} <= set(output)
    assert "push=true" not in output
    assert "--builder" not in command
    with_builder = build_command(tmp_path, tmp_path, "0.1.0", "c" * 40, epoch="1", builder="fresh")
    assert with_builder[with_builder.index("--builder") + 1] == "fresh"


def _fake_builds(tags: list[str]) -> tuple[list[dict[str, object]], object]:
    seen: list[dict[str, object]] = []

    def run(args: Sequence[str], env: Mapping[str, str] | None) -> None:
        output = args[args.index("--output") + 1]
        dest = Path(next(p for p in output.split(",") if p.startswith("dest="))[5:])
        source = Path(args[-1])
        seen.append({"env": dict(env or {}), "args": list(args), "source": sorted(
            p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()
        )})  # fmt: skip
        make_layout(dest, tags[len(seen) - 1])

    return seen, run


def test_two_equal_builds_of_head_pass_with_the_commit_time(tmp_path: Path) -> None:
    seen, run = _fake_builds(["same", "same"])
    summary = reproduce("HEAD", tmp_path / "work", None, run=run)  # type: ignore[arg-type]
    head_time = subprocess.run(
        ["git", "log", "-1", "--format=%ct", "HEAD"], cwd=ROOT, capture_output=True, text=True,
        check=True,
    ).stdout.strip()  # fmt: skip
    assert summary["same"] is True
    assert summary["source_date_epoch"] == int(head_time)
    assert len(seen) == 2
    for build in seen:
        assert build["env"]["SOURCE_DATE_EPOCH"] == head_time  # type: ignore[index]
        assert f"SOURCE_DATE_EPOCH={head_time}" in build["args"]  # type: ignore[operator]
    tracked = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=ROOT, capture_output=True,
        text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert seen[0]["source"] == sorted(tracked)


def test_two_different_builds_fail(tmp_path: Path) -> None:
    _, run = _fake_builds(["one", "two"])
    summary = reproduce("HEAD", tmp_path / "work", None, run=run)  # type: ignore[arg-type]
    assert summary["same"] is False
    assert summary["index"][0] != summary["index"][1]
    assert any(" layer 2 " in line for line in summary["differences"])


def test_the_command_refuses_unsafe_arguments(tmp_path: Path) -> None:
    (tmp_path / "x").write_text("x")
    for args in (["--ref", "HEAD; rm -rf /"], ["--builder", "a b"], ["--work", str(tmp_path)]):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
        )
        assert result.returncode == 2, args
