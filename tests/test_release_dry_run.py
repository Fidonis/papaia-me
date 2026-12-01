"""scripts/release_dry_run.py: the release workflow on a test tag, against a local registry.

The dry run takes the steps of `.github/workflows/release.yml` in the same
order (tag check, build, scan, push, digest comparison, signature by digest,
verification) but pushes only to a registry on 127.0.0.1 that it starts itself
and signs with a key that exists only in memory for that run. Publishing to
ghcr.io with the release key stays a step of the owner and is reported as such.
These tests drive the steps with a stand-in for Docker; the live run is
`make release-dry-run`.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
from pathlib import Path
from typing import Any

import check_release
import pytest
import release_dry_run as dry
import verify_signature as vs
import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / ".github/workflows/release.yml"
DIGEST = "sha256:" + "ab" * 32
OTHER = "sha256:" + "cd" * 32


class FakeDocker:
    """Records every call; answers like Docker would for a well-built image."""

    def __init__(
        self,
        *,
        pushed: str = DIGEST,
        stored: str = DIGEST,
        version_label: str = "0.1.1",
        fail_on: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.pushed = pushed
        self.stored = stored
        self.version_label = version_label
        self.fail_on = fail_on

    def _record(self, name: str, *args: Any) -> None:
        self.calls.append((name, args))
        if name == self.fail_on:
            raise dry.DryRunError(f"{name} failed")

    def build(self, image: str, version: str, revision: str) -> None:
        self._record("build", image, version, revision)

    def scan(self, image: str, scanner: str) -> None:
        self._record("scan", image, scanner)

    def start_registry(self, project: str, port: int, subnet: str | None) -> None:
        self._record("start_registry", project, port, subnet)

    def push(self, source: str, target: str) -> str:
        self._record("push", source, target)
        return self.pushed

    def registry_digest(self, port: int, repository: str, tag: str) -> str:
        self._record("registry_digest", port, repository, tag)
        return self.stored

    def labels(self, image: str) -> dict[str, str]:
        self._record("labels", image)
        return {
            "org.opencontainers.image.version": self.version_label,
            "org.opencontainers.image.revision": "0" * 40,
        }

    def stop_registry(self, project: str) -> None:
        self._record("stop_registry", project)

    def remove_images(self, *images: str) -> None:
        self._record("remove_images", *images)


def plan(**changes: Any) -> dry.Plan:
    base: dict[str, Any] = {
        "tag": "v0.1.1",
        "project": "itk-dry",
        "port": 56940,
        "subnet": "10.211.177.0/24",
        "scanner": "docker.io/aquasec/trivy:0.76.2@sha256:" + "0" * 64,
        "expect_digest": None,
        "revision": "0" * 40,
    }
    return dry.Plan(**(base | changes))


def names(docker: FakeDocker) -> list[str]:
    return [name for name, _ in docker.calls]


# --- the steps ----------------------------------------------------------------


def test_the_dry_run_takes_the_release_steps_in_order() -> None:
    docker = FakeDocker()
    report = dry.run(plan(), docker, ROOT)
    assert report.ok, report.steps
    assert names(docker) == [
        "build",
        "scan",
        "start_registry",
        "push",
        "registry_digest",
        "labels",
        "stop_registry",
        "remove_images",
    ]
    assert [step.name for step in report.steps] == [
        "check tag",
        "build",
        "scan",
        "registry",
        "push",
        "compare digest",
        "version label",
        "sign by digest",
        "verify signature",
        "publish",
    ]
    publish = report.steps[-1]
    assert publish.status == "skipped"
    assert "owner" in publish.detail


def test_the_image_goes_only_to_the_local_registry() -> None:
    docker = FakeDocker()
    dry.run(plan(port=56941), docker, ROOT)
    (_, (source, target)) = next(c for c in docker.calls if c[0] == "push")
    assert target == "127.0.0.1:56941/fidonis/papaia-me:0.1.1"
    assert not source.startswith("ghcr.io")
    assert "ghcr.io" not in json.dumps([list(map(str, args)) for _, args in docker.calls])


def test_the_report_names_the_local_pin_and_the_key_fingerprint() -> None:
    report = dry.run(plan(), FakeDocker(), ROOT)
    assert report.pin == f"127.0.0.1:56940/fidonis/papaia-me:0.1.1@{DIGEST}"
    assert report.digest == DIGEST
    assert re.fullmatch(r"[0-9a-f]{64}", report.key_fingerprint)
    text = json.dumps(report.as_dict())
    # Kept as a substring check: key material has no clock- or id-derived look-alike.
    assert "PRIVATE KEY" not in text


def test_a_failing_tag_check_stops_before_anything_is_built(tmp_path: Path) -> None:
    for name in check_release.FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    (tmp_path / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n\n- Sign-in.\n")
    docker = FakeDocker()
    report = dry.run(plan(), docker, tmp_path)
    assert not report.ok
    assert report.steps[0].status == "failed"
    assert "CHANGELOG" in report.steps[0].detail
    assert docker.calls == []


def test_a_tag_of_another_version_fails() -> None:
    docker = FakeDocker()
    report = dry.run(plan(tag="v0.0.9"), docker, ROOT)
    assert not report.ok
    assert docker.calls == []


def test_a_registry_answer_with_another_digest_fails_and_signs_nothing() -> None:
    docker = FakeDocker(stored=OTHER)
    report = dry.run(plan(), docker, ROOT)
    assert not report.ok
    failed = next(step for step in report.steps if step.status == "failed")
    assert failed.name == "compare digest"
    assert "sign by digest" not in [step.name for step in report.steps]
    assert names(docker)[-2:] == ["stop_registry", "remove_images"]


def test_a_recorded_digest_that_differs_fails() -> None:
    report = dry.run(plan(expect_digest=OTHER), FakeDocker(), ROOT)
    assert not report.ok
    failed = next(step for step in report.steps if step.status == "failed")
    assert failed.name == "compare digest"
    assert OTHER in failed.detail


def test_a_recorded_digest_that_matches_passes() -> None:
    report = dry.run(plan(expect_digest=DIGEST), FakeDocker(), ROOT)
    assert report.ok


def test_an_image_with_another_version_label_fails() -> None:
    report = dry.run(plan(), FakeDocker(version_label="0.0.9"), ROOT)
    assert not report.ok
    failed = next(step for step in report.steps if step.status == "failed")
    assert failed.name == "version label"


@pytest.mark.parametrize("step", ["build", "scan", "start_registry", "push", "registry_digest"])
def test_the_registry_and_the_images_are_removed_after_any_failure(step: str) -> None:
    docker = FakeDocker(fail_on=step)
    report = dry.run(plan(), docker, ROOT)
    assert not report.ok
    if step in {"build", "scan"}:
        assert names(docker)[-1] == "remove_images"
        assert "stop_registry" not in names(docker)
    else:
        assert names(docker)[-2:] == ["stop_registry", "remove_images"]


def test_without_a_scanner_the_scan_is_reported_as_not_run() -> None:
    docker = FakeDocker()
    report = dry.run(plan(scanner=None), docker, ROOT)
    assert report.ok
    scan = next(step for step in report.steps if step.name == "scan")
    assert scan.status == "skipped"
    assert "scan" not in names(docker)


def test_the_release_key_is_never_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSIGN_PRIVATE_KEY", "must-not-be-used")
    monkeypatch.setenv("COSIGN_PASSWORD", "must-not-be-used")
    docker = FakeDocker()
    report = dry.run(plan(), docker, ROOT)
    assert report.ok
    # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
    assert "must-not-be-used" not in json.dumps(report.as_dict())
    assert "must-not-be-used" not in repr(docker.calls)


# --- the signature -------------------------------------------------------------


def test_the_signature_is_accepted_by_the_release_check_for_its_digest_only() -> None:
    reference = "127.0.0.1:56940/fidonis/papaia-me"
    signed = dry.sign(reference, DIGEST)
    key = vs.load_public_key(signed.public_pem)
    entries = vs.parse_download(signed.download_line)
    assert len(entries) == 1
    payload, signature = entries[0]
    vs.verify(key, payload, signature, DIGEST, reference)
    with pytest.raises(vs.SignatureError):
        vs.verify(key, payload, signature, OTHER, reference)
    with pytest.raises(vs.SignatureError):
        vs.verify(key, payload, signature, DIGEST, "ghcr.io/fidonis/papaia-me")


def test_every_run_signs_with_a_new_key() -> None:
    first = dry.sign("127.0.0.1:1/fidonis/papaia-me", DIGEST)
    second = dry.sign("127.0.0.1:1/fidonis/papaia-me", DIGEST)
    assert first.public_pem != second.public_pem
    assert b"PRIVATE" not in first.public_pem


def test_the_payload_has_the_shape_cosign_writes() -> None:
    signed = dry.sign("127.0.0.1:1/fidonis/papaia-me", DIGEST)
    line = json.loads(signed.download_line)
    payload = json.loads(base64.b64decode(line["Payload"]))
    assert payload == {
        "critical": {
            "identity": {"docker-reference": "127.0.0.1:1/fidonis/papaia-me"},
            "image": {"docker-manifest-digest": DIGEST},
            "type": "cosign container image signature",
        },
        "optional": None,
    }


# --- inputs -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["--tag", "0.1.0", "--project", "itk-x", "--port", "56940"],
        ["--tag", "v0.1.0-rc1", "--project", "itk-x", "--port", "56940"],
        ["--tag", "v0.1.1", "--project", "ITK X", "--port", "56940"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "80"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "70000"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--subnet", "nope"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--expect-digest", "x"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--scanner", "trivy"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--no-scan", "--scanner", "a"],
        ["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--unknown"],
    ],
)
def test_malformed_arguments_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        dry.parse_args(argv)
    assert exc.value.code == 2  # noqa: PLR2004


def test_a_scanner_or_an_explicit_no_scan_is_required() -> None:
    with pytest.raises(SystemExit):
        dry.parse_args(["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940"])
    args = dry.parse_args(["--tag", "v0.1.1", "--project", "itk-x", "--port", "56940", "--no-scan"])
    assert args.scanner is None


# --- the registry compose file ------------------------------------------------------


def test_the_registry_listens_on_loopback_only_and_is_pinned(tmp_path: Path) -> None:
    path = dry.registry_compose(tmp_path, "itk-dry", 56940, "10.211.177.0/24")
    spec = yaml.safe_load(path.read_text())
    assert spec["name"] == "itk-dry"
    (service,) = spec["services"].values()
    assert service["ports"] == ["127.0.0.1:56940:5000"]
    assert re.fullmatch(
        r"docker\.io/library/registry:[0-9.]+@sha256:[0-9a-f]{64}", service["image"]
    )
    assert service["container_name"].startswith("itk-dry")
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert spec["networks"]["default"]["name"].startswith("itk-dry")
    assert spec["networks"]["default"]["ipam"]["config"] == [{"subnet": "10.211.177.0/24"}]
    for volume in spec["volumes"].values():
        assert volume["name"].startswith("itk-dry")


def test_the_registry_image_is_listed_with_its_license() -> None:
    licenses = (ROOT / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
    name, tag = dry.REGISTRY_IMAGE.split("@")[0].rsplit(":", 1)
    assert f"| `{name.removeprefix('docker.io/library/')}` | {tag}," in licenses


# --- the workflow and its documentation ---------------------------------------------


def _steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load(RELEASE.read_text())
    return [step for job in workflow["jobs"].values() for step in job.get("steps", [])]


def test_the_release_compares_the_pushed_digest_with_the_registry_before_signing() -> None:
    order = [str(s.get("name", "")) + str(s.get("run", "")) for s in _steps()]
    push = next(i for i, s in enumerate(_steps()) if "build-push-action" in s.get("uses", ""))
    compare = next(i for i, s in enumerate(order) if "imagetools inspect" in s and "Compare" in s)
    sign = next(i for i, s in enumerate(order) if "cosign sign" in s)
    assert push < compare < sign


def test_the_makefile_offers_the_dry_run() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert re.search(r"^release-dry-run: .*## ", makefile, re.MULTILINE)
    assert "scripts/release_dry_run.py" in makefile


def test_the_release_doc_describes_the_pin_and_the_dry_run() -> None:
    doc = (ROOT / "docs/release.md").read_text(encoding="utf-8")
    assert "## Pinning a published image" in doc
    assert "## Dry run on a test tag" in doc
    assert "make release-dry-run" in doc
