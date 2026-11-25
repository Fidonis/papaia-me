"""scripts/check_image_bytecode.py: byte code in the image is hash-based, both services start."""

from __future__ import annotations

import json
import py_compile
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from check_image_bytecode import check_image, classify, scan, throwaway_pki
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_image_bytecode.py"
MODES = {
    "timestamp": py_compile.PycInvalidationMode.TIMESTAMP,
    "unchecked-hash": py_compile.PycInvalidationMode.UNCHECKED_HASH,
    "checked-hash": py_compile.PycInvalidationMode.CHECKED_HASH,
}


def compiled(folder: Path, name: str, mode: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / f"{name}.py"
    source.write_text("VALUE = 1\n", encoding="utf-8")
    target = folder / "__pycache__" / f"{name}.cpython-312.pyc"
    py_compile.compile(str(source), cfile=str(target), invalidation_mode=MODES[mode], doraise=True)
    return target


@pytest.mark.parametrize("mode", sorted(MODES))
def test_the_header_flags_name_the_invalidation_mode(tmp_path: Path, mode: str) -> None:
    pyc = compiled(tmp_path, "m", mode)
    assert classify(pyc.read_bytes()[:16]) == mode


def test_a_short_or_foreign_header_is_invalid() -> None:
    assert classify(b"\x00" * 8) == "invalid"
    assert classify(b"abcdefghijklmnop") == "invalid"
    assert classify(b"\xcb\r\r\n" + (4).to_bytes(4, "little") + b"\x00" * 8) == "invalid"


def test_hash_based_byte_code_passes(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    compiled(site / "a", "one", "unchecked-hash")
    compiled(site / "b", "two", "checked-hash")
    report = scan(site, [tmp_path / "srv" / "app"])
    assert report["ok"] is True
    assert report["counts"] == {"unchecked-hash": 1, "checked-hash": 1}


def test_one_timestamp_based_file_fails_and_is_named(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    compiled(site / "a", "one", "unchecked-hash")
    stale = compiled(site / "b", "two", "timestamp")
    report = scan(site, [])
    assert report["ok"] is False
    assert report["not_hash_based"] == [f"{stale}: timestamp"]
    assert report["not_hash_based_total"] == 1


def test_byte_code_in_the_service_sources_fails(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    compiled(site, "one", "unchecked-hash")
    stray = compiled(tmp_path / "srv" / "app", "main", "unchecked-hash")
    report = scan(site, [tmp_path / "srv" / "app", tmp_path / "srv" / "prefs"])
    assert report["ok"] is False
    assert report["bytecode_in_sources"] == [str(stray)]


def test_no_byte_code_at_all_fails(tmp_path: Path) -> None:
    (tmp_path / "site-packages").mkdir()
    assert scan(tmp_path / "site-packages", [])["ok"] is False


def test_the_scan_runs_from_stdin_as_inside_the_image(tmp_path: Path) -> None:
    site = tmp_path / "site-packages"
    compiled(site, "one", "timestamp")
    result = subprocess.run(
        [sys.executable, "-", "scan", "--site-packages", str(site), "--no-bytecode", str(tmp_path)],
        input=SCRIPT.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)["counts"] == {"timestamp": 1}


class FakeDocker:
    def __init__(self, scan_report: dict[str, object], healthy: set[str]) -> None:
        self.calls: list[list[str]] = []
        self.scan_report = scan_report
        self.healthy = healthy

    def __call__(self, args: Sequence[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
        call = list(args)
        self.calls.append(call)
        out = ""
        code = 0
        if call[:2] == ["docker", "run"] and "scan" in call:
            assert stdin is not None
            assert "def scan(" in stdin
            out = json.dumps(self.scan_report)
            code = 0 if self.scan_report.get("ok") else 1
        elif call[:2] == ["docker", "exec"]:
            code = 0 if call[2] in self.healthy else 1
        return subprocess.CompletedProcess(call, code, out, "")


OK_REPORT = {"ok": True, "pyc": 3, "counts": {"unchecked-hash": 3}}


def test_the_image_check_starts_both_services_in_a_sandbox_and_removes_them() -> None:
    docker = FakeDocker(OK_REPORT, {"itk-x-me-web", "itk-x-prefs"})
    assert check_image("papaia-me:test", "itk-x", run=docker, sleep=lambda _: None) == []
    runs = [c for c in docker.calls if c[:2] == ["docker", "run"]]
    assert [c[c.index("--name") + 1] for c in runs] == ["itk-x-scan", "itk-x-me-web", "itk-x-prefs"]
    for call in runs:
        for flag in ("--read-only", "--cap-drop", "no-new-privileges:true"):
            assert flag in call
        assert call[call.index("--network") + 1] == "none"
    prefs = runs[2]
    assert prefs[prefs.index("--entrypoint") + 1 :][:4] == [
        "python",
        "papaia-me:test",
        "-m",
        "prefs",
    ]
    removed = [c[-1] for c in docker.calls if c[:3] == ["docker", "rm", "-f"]]
    assert removed == ["itk-x-me-web", "itk-x-prefs"]


def test_timestamp_byte_code_and_a_silent_service_fail_and_are_still_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = {"ok": False, "pyc": 2, "counts": {"timestamp": 1, "unchecked-hash": 1}}
    docker = FakeDocker(bad, {"itk-x-me-web"})
    clock = iter(range(0, 10_000, 30))
    monkeypatch.setattr("check_image_bytecode.time.monotonic", lambda: next(clock))
    problems = check_image("papaia-me:test", "itk-x", run=docker, sleep=lambda _: None)
    assert problems[0].startswith("byte code: ")
    assert '"timestamp": 1' in problems[0]
    assert problems[1].startswith("prefs: /healthz did not answer")
    assert len(problems) == 2
    removed = [c[-1] for c in docker.calls if c[:3] == ["docker", "rm", "-f"]]
    assert removed == ["itk-x-me-web", "itk-x-prefs"]


def test_the_generated_start_values_are_never_printed(capsys: pytest.CaptureFixture[str]) -> None:
    docker = FakeDocker(OK_REPORT, {"itk-x-me-web", "itk-x-prefs"})
    check_image("papaia-me:test", "itk-x", run=docker, sleep=lambda _: None)
    secrets_given = [
        a.split("=", 1)[1] for c in docker.calls for a in c if a.startswith("ME_SESSION_SECRET=")
    ]
    assert secrets_given
    assert all(s not in capsys.readouterr().out for s in secrets_given)


def test_the_command_refuses_unsafe_names() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "image", "--image", "x; rm -rf /", "--name", "itk-x"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2


def test_prefs_gets_a_throwaway_certificate_folder_that_is_removed_afterwards() -> None:
    seen: dict[str, list[str]] = {}

    class Recording(FakeDocker):
        def __call__(
            self, args: Sequence[str], stdin: str | None
        ) -> subprocess.CompletedProcess[str]:
            call = list(args)
            if call[:2] == ["docker", "run"] and "prefs" in call:
                mount = call[call.index("-v") + 1]
                folder, target, mode = mount.split(":")
                assert (target, mode) == ("/run/secrets", "ro")
                seen[folder] = sorted(p.name for p in Path(folder).iterdir())
            return super().__call__(args, stdin)

    docker = Recording(OK_REPORT, {"itk-x-me-web", "itk-x-prefs"})
    assert check_image("papaia-me:test", "itk-x", run=docker, sleep=lambda _: None) == []
    ((folder, names),) = seen.items()
    assert names == ["audit-client.crt", "audit-client.key", "platform-ca.crt"]
    assert not Path(folder).exists()


def test_the_throwaway_client_certificate_matches_its_key_and_ca(tmp_path: Path) -> None:
    throwaway_pki(tmp_path)
    ca = x509.load_pem_x509_certificate((tmp_path / "platform-ca.crt").read_bytes())
    client = x509.load_pem_x509_certificate((tmp_path / "audit-client.crt").read_bytes())
    key = serialization.load_pem_private_key(
        (tmp_path / "audit-client.key").read_bytes(), password=None
    )
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    assert client.public_key() == key.public_key()
    client.verify_directly_issued_by(ca)
    assert client.subject.rfc4514_string() == "CN=papaia-me"
