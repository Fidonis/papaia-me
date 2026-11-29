"""Dry run of the release workflow on a test tag, against a local registry.

Takes the steps of `.github/workflows/release.yml` in the same order, on this
host and for its architecture only:

1. `check_release.check(--tag)`: the tag names the project version, the
   changelog has a dated section for it, the license list names the images;
2. builds the image with the version and revision labels (`make image`);
3. scans it with the pinned scanner (`scripts/image_scan.py`), unless
   `--no-scan` is given, which the report then names;
4. starts a registry on 127.0.0.1 under its own Compose project;
5. pushes the image there and takes the digest the push reports;
6. compares that digest with the one the registry serves for the tag and,
   with `--expect-digest`, with a recorded one;
7. checks the version label of the built image;
8. signs the digest with a key made for this run only, in the payload format
   of cosign 2, and checks the signature with `scripts/verify_signature.py`.

The publish step (multi-arch push to ghcr.io and the signature with the
release key into the signature repository) needs the release key and write
access to the packages; it stays with the owner and is reported as skipped.
The release key and its password are never read. The registry, its network
and volume, and the images of the run are removed at the end, also after a
failure. The output is a JSON report without any key material.

Usage::

    uv run python scripts/release_dry_run.py --tag vX.Y.Z --project NAME --port PORT
        (--scanner REF | --no-scan) [--subnet CIDR] [--expect-digest sha256:<hex>]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import ipaddress
import json
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import check_release
import verify_signature
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY = "fidonis/papaia-me"
# A local registry for the dry run only, pinned by version and digest.
REGISTRY_IMAGE = (
    "docker.io/library/registry:2.8.3"
    "@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373"
)
REGISTRY_SERVICE = "registry"
TIMEOUT = 1800

_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_REVISION = re.compile(r"[0-9a-f]{40}")
_TAG = re.compile(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}")
_PUSHED = re.compile(r"digest: (sha256:[0-9a-f]{64})")
_MANIFEST_TYPES = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


class DryRunError(Exception):
    """A step of the dry run failed; the message names the step's finding."""


@dataclass(frozen=True)
class Plan:
    tag: str
    project: str
    port: int
    subnet: str | None
    scanner: str | None
    expect_digest: str | None
    revision: str


@dataclass(frozen=True)
class Step:
    name: str
    status: str  # "ok", "failed" or "skipped"
    detail: str = ""


@dataclass
class Report:
    steps: list[Step] = field(default_factory=list)
    digest: str | None = None
    pin: str | None = None
    key_fingerprint: str = ""

    @property
    def ok(self) -> bool:
        return all(step.status != "failed" for step in self.steps)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "digest": self.digest,
            "pin": self.pin,
            "key_fingerprint": self.key_fingerprint,
            "steps": [step.__dict__ for step in self.steps],
        }


@dataclass(frozen=True)
class Signed:
    """A signature of one digest, as `cosign download signature` prints it."""

    public_pem: bytes
    download_line: str
    fingerprint: str


class Docker(Protocol):
    def build(self, image: str, version: str, revision: str) -> None: ...
    def scan(self, image: str, scanner: str) -> None: ...
    def start_registry(self, project: str, port: int, subnet: str | None) -> None: ...
    def push(self, source: str, target: str) -> str: ...
    def registry_digest(self, port: int, repository: str, tag: str) -> str: ...
    def labels(self, image: str) -> dict[str, str]: ...
    def stop_registry(self, project: str) -> None: ...
    def remove_images(self, *images: str) -> None: ...


def sign(reference: str, digest: str) -> Signed:
    """Sign `digest` for `reference` with a key that exists only for this call.

    The payload is the simple signing payload cosign 2 writes; the signature is
    ECDSA P-256 over SHA-256 of the exact payload bytes, as the release key
    signs. Only the public key leaves this function.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    payload = json.dumps(
        {
            "critical": {
                "identity": {"docker-reference": reference},
                "image": {"docker-manifest-digest": digest},
                "type": verify_signature.SIGNATURE_TYPE,
            },
            "optional": None,
        },
        separators=(",", ":"),
    ).encode()
    signature = key.sign(payload, ec.ECDSA(hashes.SHA256()))
    public = key.public_key()
    pem = public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    der = public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    line = json.dumps(
        {
            "Base64Signature": base64.b64encode(signature).decode(),
            "Payload": base64.b64encode(payload).decode(),
            "Cert": None,
            "Chain": None,
            "Bundle": None,
            "RFC3161Timestamp": None,
        }
    )
    return Signed(public_pem=pem, download_line=line, fingerprint=hashlib.sha256(der).hexdigest())


class _StepError(Exception):
    """A step found a deviation: (step, detail)."""


@dataclass(frozen=True)
class _Names:
    version: str
    local: str
    reference: str
    target: str


def _check_and_sign(plan: Plan, docker: Docker, report: Report, names: _Names) -> None:
    """Push, digest comparison, version label, signature by digest and its check."""
    pushed = docker.push(names.local, names.target)
    if not _DIGEST.fullmatch(pushed):
        raise _StepError("push", "the push reported no digest")
    report.steps.append(Step("push", "ok", names.target))

    step = "compare digest"
    try:
        stored = docker.registry_digest(plan.port, REPOSITORY, names.version)
    except DryRunError as exc:
        raise _StepError(step, str(exc)) from exc
    if stored != pushed:
        raise _StepError(step, f"registry serves {stored}, the push reported {pushed}")
    if plan.expect_digest is not None and plan.expect_digest != pushed:
        raise _StepError(step, f"recorded digest {plan.expect_digest} differs from {pushed}")
    report.digest = pushed
    report.pin = f"{names.target}@{pushed}"
    report.steps.append(Step(step, "ok", pushed))

    label = docker.labels(names.local).get("org.opencontainers.image.version")
    if label != names.version:
        raise _StepError("version label", f"label org.opencontainers.image.version is {label!r}")
    report.steps.append(Step("version label", "ok", names.version))

    signed = sign(names.reference, pushed)
    report.key_fingerprint = signed.fingerprint
    report.steps.append(Step("sign by digest", "ok", "key of this run only"))

    try:
        key = verify_signature.load_public_key(signed.public_pem)
        entries = verify_signature.parse_download(signed.download_line)
        for payload, signature in entries:
            verify_signature.verify(key, payload, signature, pushed, names.reference)
    except verify_signature.SignatureError as exc:
        raise _StepError("verify signature", str(exc)) from exc
    report.steps.append(Step("verify signature", "ok", f"{len(entries)} signature(s)"))


def run(plan: Plan, docker: Docker, root: Path = ROOT) -> Report:
    """The steps of the release workflow; the registry and images are always removed."""
    report = Report()
    errors = check_release.check(root, plan.tag)
    if errors:
        report.steps.append(Step("check tag", "failed", "; ".join(errors)))
        return report
    version = check_release.project_version(root)
    report.steps.append(Step("check tag", "ok", f"{plan.tag} names version {version}"))

    reference = f"127.0.0.1:{plan.port}/{REPOSITORY}"
    names = _Names(
        version=version,
        local=f"{plan.project}-papaia-me:{version}",
        reference=reference,
        target=f"{reference}:{version}",
    )
    registry_started = False
    step = "build"
    try:
        docker.build(names.local, version, plan.revision)
        report.steps.append(Step("build", "ok", names.local))

        step = "scan"
        if plan.scanner is None:
            report.steps.append(Step("scan", "skipped", "--no-scan given"))
        else:
            docker.scan(names.local, plan.scanner)
            report.steps.append(Step("scan", "ok", "no fixable HIGH or CRITICAL finding"))

        step = "registry"
        registry_started = True
        docker.start_registry(plan.project, plan.port, plan.subnet)
        report.steps.append(Step("registry", "ok", f"127.0.0.1:{plan.port}"))

        step = "push"
        _check_and_sign(plan, docker, report, names)
        report.steps.append(
            Step(
                "publish",
                "skipped",
                "multi-arch push to ghcr.io and the signature with the release key "
                "need the owner's release key and package write access",
            )
        )
    except _StepError as exc:
        name, detail = exc.args
        report.steps.append(Step(name, "failed", detail))
    except DryRunError as exc:
        report.steps.append(Step(step, "failed", str(exc)))
    finally:
        if registry_started:
            docker.stop_registry(plan.project)
        docker.remove_images(names.local, names.target)
    return report


# --- Docker on this host -------------------------------------------------------------


def registry_compose(folder: Path, project: str, port: int, subnet: str | None) -> Path:
    """Compose file of the local registry: loopback port, read-only, own network and volume."""
    spec: dict[str, Any] = {
        "name": project,
        "services": {
            REGISTRY_SERVICE: {
                "image": REGISTRY_IMAGE,
                "container_name": f"{project}-registry",
                "ports": [f"127.0.0.1:{port}:5000"],
                "read_only": True,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "volumes": [f"{REGISTRY_SERVICE}:/var/lib/registry"],
            }
        },
        "networks": {
            "default": {"name": f"{project}-net"}
            | ({"ipam": {"config": [{"subnet": subnet}]}} if subnet else {})
        },
        "volumes": {REGISTRY_SERVICE: {"name": f"{project}-registry"}},
    }
    path = folder / "compose.yaml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return path


def _run(*args: str, timeout: int = TIMEOUT) -> str:
    try:
        done = subprocess.run(  # noqa: S603 - fixed program, checked arguments
            list(args), capture_output=True, text=True, check=False, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DryRunError(f"{args[0]} {args[1]}: {type(exc).__name__}") from exc
    if done.returncode != 0:
        raise DryRunError(f"{args[0]} {args[1]} failed: {done.stderr.strip()[-400:]}")
    return done.stdout


class HostDocker:
    """The Docker of this host; every resource carries the project's name."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.compose: Path | None = None

    def build(self, image: str, version: str, revision: str) -> None:
        _run(
            "docker", "build", "-f", str(ROOT / "docker/me/Dockerfile"),
            "--build-arg", f"VERSION={version}", "--build-arg", f"REVISION={revision}",
            "-t", image, str(ROOT),
        )  # fmt: skip

    def scan(self, image: str, scanner: str) -> None:
        _run(
            sys.executable, str(ROOT / "scripts/image_scan.py"),
            "--scanner", scanner, "--image", image,
        )  # fmt: skip

    def start_registry(self, project: str, port: int, subnet: str | None) -> None:
        self.compose = registry_compose(self.folder, project, port, subnet)
        _run("docker", "compose", "-f", str(self.compose), "up", "-d", "--wait", timeout=180)

    def push(self, source: str, target: str) -> str:
        _run("docker", "tag", source, target)
        out = _run("docker", "push", target)
        found = _PUSHED.findall(out)
        if not found:
            raise DryRunError("docker push printed no digest")
        return str(found[-1])

    def registry_digest(self, port: int, repository: str, tag: str) -> str:
        url = f"http://127.0.0.1:{port}/v2/{repository}/manifests/{tag}"
        request = urllib.request.Request(  # noqa: S310 - fixed loopback http address
            url, method="HEAD", headers={"Accept": _MANIFEST_TYPES}
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
                digest = answer.headers.get("Docker-Content-Digest", "")
        except (urllib.error.URLError, OSError) as exc:
            raise DryRunError(f"registry: {type(exc).__name__}") from exc
        if not _DIGEST.fullmatch(digest):
            raise DryRunError("registry: no digest for the tag")
        return str(digest)

    def labels(self, image: str) -> dict[str, str]:
        out = _run("docker", "image", "inspect", "--format", "{{json .Config.Labels}}", image)
        data = json.loads(out or "null")
        return {str(k): str(v) for k, v in (data or {}).items()}

    def stop_registry(self, project: str) -> None:
        if self.compose is not None:
            _run("docker", "compose", "-f", str(self.compose), "down", "-v", timeout=180)

    def remove_images(self, *images: str) -> None:
        for image in images:
            subprocess.run(  # noqa: S603 - fixed program, image names of this run
                ["docker", "image", "rm", "--force", image],  # noqa: S607
                capture_output=True,
                check=False,
                timeout=120,
            )


# --- command line ----------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True, help="test tag vX.Y.Z (not pushed anywhere)")
    parser.add_argument("--project", required=True, help="Compose project and name prefix")
    parser.add_argument("--port", required=True, type=int, help="registry port on 127.0.0.1")
    parser.add_argument("--subnet", help="IPv4 subnet of the registry's network (CIDR)")
    parser.add_argument("--expect-digest", help="recorded digest the push must match")
    scan = parser.add_mutually_exclusive_group(required=True)
    scan.add_argument("--scanner", help="scanner image, pinned by digest (Makefile SCAN_IMAGE)")
    scan.add_argument("--no-scan", action="store_true", help="skip the scan; the report says so")
    args = parser.parse_args(argv)
    if not _TAG.fullmatch(args.tag):
        parser.error("tag must be vX.Y.Z")
    if not _PROJECT.fullmatch(args.project):
        parser.error("project must match [a-z0-9][a-z0-9_-]*")
    if not 1024 <= args.port <= 65535:  # noqa: PLR2004
        parser.error("port must lie in 1024..65535")
    if args.subnet is not None:
        try:
            ipaddress.IPv4Network(args.subnet)
        except ValueError:
            parser.error("subnet must be an IPv4 network in CIDR form")
    if args.expect_digest is not None and not _DIGEST.fullmatch(args.expect_digest):
        parser.error("expect-digest must be sha256:<64 lowercase hex>")
    if args.scanner is not None and "@sha256:" not in args.scanner:
        parser.error("scanner must be pinned by digest")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    revision = _run("git", "-C", str(ROOT), "rev-parse", "HEAD").strip()
    if not _REVISION.fullmatch(revision):
        print("release-dry-run: cannot read the commit", file=sys.stderr)
        return 2
    plan = Plan(
        tag=args.tag,
        project=args.project,
        port=args.port,
        subnet=args.subnet,
        scanner=args.scanner,
        expect_digest=args.expect_digest,
        revision=revision,
    )
    with tempfile.TemporaryDirectory(prefix="release-dry-run-") as tmp:
        report = run(plan, HostDocker(Path(tmp)))
    print(json.dumps(report.as_dict(), indent=2))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
