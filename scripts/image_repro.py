"""Build the image twice from a clean export and compare the index digests.

Local only; nothing is pushed or tagged. Steps:

1. `git archive <ref>` into an empty folder (no untracked or ignored file
   reaches the build), `SOURCE_DATE_EPOCH` = commit time of `<ref>`.
2. Two builds with `docker buildx build --no-cache` for `linux/amd64` and
   `linux/arm64`, each into its own OCI layout, with `rewrite-timestamp=true`,
   OCI media types, `--provenance=false --sbom=false` and the commit time as
   build argument and environment variable.
3. The digests of both image indexes must be equal. On a difference the
   platform manifests, configs and layers that differ are printed.

The summary names the commit, the commit time, both index digests and the
manifest digest per platform. The platform manifests of a release
(`docker buildx imagetools inspect --raw <pin>`) must equal these; the index
of a release also lists its attestation manifests and so has its own digest.

Usage:
    uv run python scripts/image_repro.py [--ref HEAD] [--builder NAME] [--work DIR]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = "docker/me/Dockerfile"
PLATFORMS = ("linux/amd64", "linux/arm64")
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./~^-]{0,127}$")

Runner = Callable[[Sequence[str], Mapping[str, str] | None], None]


class ReproError(Exception):
    pass


@dataclass(frozen=True)
class Image:
    """One OCI layout: index digest and, per platform, manifest, config and layers."""

    index: str
    manifests: dict[str, str]
    configs: dict[str, str]
    layers: dict[str, list[str]]


def _blob(layout: Path, digest: str) -> dict[str, Any]:
    if not _DIGEST.match(digest):
        raise ReproError(f"unexpected digest {digest!r} in {layout}")
    data = json.loads((layout / "blobs" / "sha256" / digest.removeprefix("sha256:")).read_bytes())
    if not isinstance(data, dict):
        raise ReproError(f"{digest} in {layout} is not a JSON object")
    return data


def read_layout(layout: Path) -> Image:
    top = json.loads((layout / "index.json").read_text(encoding="utf-8"))
    entries = [m for m in top.get("manifests", []) if m.get("mediaType") in INDEX_TYPES]
    if len(entries) != 1:
        raise ReproError(f"{layout}: expected one image index, found {len(entries)}")
    index_digest = str(entries[0]["digest"])
    manifests: dict[str, str] = {}
    configs: dict[str, str] = {}
    layers: dict[str, list[str]] = {}
    for entry in _blob(layout, index_digest).get("manifests", []):
        platform = entry.get("platform", {})
        name = f"{platform.get('os')}/{platform.get('architecture')}"
        if platform.get("variant"):
            name += f"/{platform['variant']}"
        manifest = _blob(layout, str(entry["digest"]))
        manifests[name] = str(entry["digest"])
        configs[name] = str(manifest["config"]["digest"])
        layers[name] = [str(layer["digest"]) for layer in manifest.get("layers", [])]
    return Image(index_digest, manifests, configs, layers)


def differences(first: Image, second: Image) -> list[str]:
    lines: list[str] = []
    for platform in sorted(set(first.manifests) | set(second.manifests)):
        if first.manifests.get(platform) == second.manifests.get(platform):
            continue
        lines.append(
            f"{platform}: manifest {first.manifests.get(platform)} != "
            f"{second.manifests.get(platform)}"
        )
        if first.configs.get(platform) != second.configs.get(platform):
            lines.append(
                f"{platform}: config {first.configs.get(platform)} != "
                f"{second.configs.get(platform)}"
            )
        one, two = first.layers.get(platform, []), second.layers.get(platform, [])
        for number in range(max(len(one), len(two))):
            a = one[number] if number < len(one) else None
            b = two[number] if number < len(two) else None
            if a != b:
                lines.append(f"{platform}: layer {number + 1} {a} != {b}")
    return lines


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argument list, no shell
        ["git", *args],  # noqa: S607
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def export(commit: str, target: Path) -> None:
    """The tracked files of `commit`, nothing else."""
    target.mkdir(parents=True)
    archive = target.parent / "source.tar"
    with archive.open("wb") as handle:
        subprocess.run(  # noqa: S603
            ["git", "archive", "--format=tar", commit],  # noqa: S607
            cwd=REPO_ROOT,
            stdout=handle,
            check=True,
        )
    with tarfile.open(archive) as tar:
        tar.extractall(target, filter="data")
    archive.unlink()


def build_command(
    source: Path, layout: Path, version: str, commit: str, *, epoch: str, builder: str | None
) -> list[str]:
    return [
        "docker", "buildx", "build",
        *(["--builder", builder] if builder else []),
        "--no-cache",
        "--platform", ",".join(PLATFORMS),
        "-f", str(source / DOCKERFILE),
        "--build-arg", f"VERSION={version}",
        "--build-arg", f"REVISION={commit}",
        "--build-arg", f"SOURCE_DATE_EPOCH={epoch}",
        "--provenance=false", "--sbom=false",
        "--output",
        f"type=oci,dest={layout},tar=false,rewrite-timestamp=true,oci-mediatypes=true",
        str(source),
    ]  # fmt: skip


def _run(args: Sequence[str], env: Mapping[str, str] | None) -> None:
    subprocess.run(list(args), env=dict(env) if env else None, check=True)  # noqa: S603


def reproduce(ref: str, work: Path, builder: str | None, run: Runner = _run) -> dict[str, Any]:
    commit = _git("rev-parse", "--verify", f"{ref}^{{commit}}")
    epoch = _git("log", "-1", "--format=%ct", commit)
    project = tomllib.loads(_git("show", f"{commit}:pyproject.toml"))
    version = str(project["project"]["version"])
    source = work / "source"
    export(commit, source)
    env = {**os.environ, "SOURCE_DATE_EPOCH": epoch}
    images: list[Image] = []
    for number in (1, 2):
        layout = work / f"build-{number}"
        print(f"image-repro: build {number} of {commit} (SOURCE_DATE_EPOCH={epoch})", flush=True)
        run(build_command(source, layout, version, commit, epoch=epoch, builder=builder), env)
        images.append(read_layout(layout))
    first, second = images
    return {
        "commit": commit,
        "source_date_epoch": int(epoch),
        "platforms": list(PLATFORMS),
        "index": [first.index, second.index],
        "manifests": first.manifests,
        "same": first.index == second.index,
        "differences": differences(first, second),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--builder")
    parser.add_argument("--work", type=Path, help="empty or missing folder for export and layouts")
    args = parser.parse_args(argv)
    if not _REF.match(args.ref) or (args.builder and not _NAME.match(args.builder)):
        parser.error("--ref and --builder must be plain names")
    if args.work is not None and args.work.exists() and any(args.work.iterdir()):
        parser.error(f"--work {args.work} is not empty")
    with tempfile.TemporaryDirectory(prefix="image-repro-") as temporary:
        work = args.work or Path(temporary)
        work.mkdir(parents=True, exist_ok=True)
        try:
            summary = reproduce(args.ref, work, args.builder)
        except (ReproError, subprocess.CalledProcessError, OSError, KeyError) as error:
            print(f"image-repro: failed: {error}", file=sys.stderr)
            return 2
    print(json.dumps(summary, indent=2))
    for line in summary["differences"]:
        print(f"image-repro: {line}")
    if not summary["same"]:
        print(f"image-repro: index digests differ: {summary['index'][0]} != {summary['index'][1]}")
        return 1
    print(f"image-repro: ok, both builds give {summary['index'][0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
