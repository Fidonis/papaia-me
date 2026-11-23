"""scripts/check_golden.py: the copies under tests/golden/ match their pins.

Each case runs the script as a program over a copy of the repository layout
(the script and tests/golden/), so the exit code is the one CI sees.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
FLOW = "Fidonis/papaia-flow"
GIT: tuple[str, ...] = ("git", "-c", "user.name=Test", "-c", "user.email=test@example.org")
GIT += ("-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main")


@dataclass(frozen=True)
class Run:
    code: int
    out: str
    err: str


def run(repo: Path, *args: str) -> Run:
    done = subprocess.run(
        [sys.executable, str(repo / "scripts/check_golden.py"), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return Run(done.returncode, done.stdout, done.stderr)


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def this_repository(tmp_path: Path) -> Path:
    """The script and the real copies with their pins."""
    repo = tmp_path / "me"
    (repo / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/check_golden.py", repo / "scripts/check_golden.py")
    shutil.copytree(ROOT / "tests/golden", repo / "tests/golden")
    return repo


def git(checkout: Path, *args: str) -> str:
    done = subprocess.run(
        [*GIT, "-C", str(checkout), *args], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def provider(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, str]:
    """A git checkout standing in for Flow, with `files` in one commit."""
    checkout = tmp_path / "flow"
    checkout.mkdir()
    git(checkout, "init", "-q")
    for rel, data in files.items():
        (checkout / rel).parent.mkdir(parents=True, exist_ok=True)
        (checkout / rel).write_bytes(data)
    git(checkout, "add", "-A")
    git(checkout, "commit", "-q", "-m", "recorded answers")
    return checkout, git(checkout, "rev-parse", "HEAD")


def small_repository(tmp_path: Path, pin: str, copies: dict[str, bytes]) -> Path:
    """The script and one module directory tests/golden/flow/ with `copies` and `pin`."""
    repo = tmp_path / "me"
    (repo / "scripts").mkdir(parents=True)
    shutil.copyfile(ROOT / "scripts/check_golden.py", repo / "scripts/check_golden.py")
    module = repo / "tests/golden/flow"
    module.mkdir(parents=True)
    for name, data in copies.items():
        (module / name).write_bytes(data)
    (module / "PIN").write_text(pin, encoding="utf-8")
    return repo


def pin_line(data: bytes, name: str, commit: str, rel: str, repository: str = FLOW) -> str:
    return f"{digest(data)}  {name}  {repository}@{commit}:{rel}\n"


GET = b'{"request": {"method": "GET"}}\n'
COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.concept("ME-29-A3")
def test_the_copies_of_this_repository_match_their_pins() -> None:
    result = run(ROOT)
    assert result.code == 0, result.err
    for module in ("flow", "assist", "core"):
        assert f"check_golden: {module}:" in result.out


def pins(module: str) -> list[list[str]]:
    lines = (ROOT / "tests/golden" / module / "PIN").read_text(encoding="utf-8").splitlines()
    return [line.split() for line in lines if line and not line.startswith("#")]


@pytest.mark.concept("ME-29-A2")
def test_the_records_of_flow_assistant_and_core_are_pinned_to_fixed_states() -> None:
    """Each neighbour's copies name that neighbour's repository at one full commit."""
    repositories = {"flow": FLOW, "assist": "Fidonis/papaia-assist", "core": "Fidonis/papaia"}
    for module, repository in repositories.items():
        sources = {line[2].split(":", 1)[0] for line in pins(module)}
        assert len(sources) == 1, module
        (source,) = sources
        name, _, commit = source.partition("@")
        assert name == repository and len(commit) == 40  # noqa: PLR2004
    core = {line[1] for line in pins("core")}
    assert core == {"0020-mein-bereich-and-the-preference-store-as-core-profile.md"}


@pytest.mark.concept("ME-29-A3")
def test_the_copy_of_flows_manifest_is_its_add_on_manifest_of_the_pinned_state() -> None:
    manifest = [line for line in pins("flow") if line[1] == "papaia-app.yaml"]
    assert len(manifest) == 1
    assert manifest[0][2].endswith(":deploy/papaia-addon/papaia-app.yaml")


@pytest.mark.concept("ME-29-A2")
def test_an_altered_copy_of_the_cores_records_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    record = (
        repo / "tests/golden/core/0020-mein-bereich-and-the-preference-store-as-core-profile.md"
    )
    record.write_text(
        record.read_text(encoding="utf-8").replace("generation 8", "generation 9"), encoding="utf-8"
    )
    result = run(repo)
    assert result.code == 1
    assert f"core: tests/golden/core/{record.name} does not match its pin" in result.err


@pytest.mark.concept("ME-29-A3")
def test_copies_of_two_states_of_one_module_fail_the_run(tmp_path: Path) -> None:
    other = "f" * 40
    pin = pin_line(GET, "get.json", COMMIT, "a/get.json") + pin_line(
        b"{}\n", "put.json", other, "a/put.json"
    )
    repo = small_repository(tmp_path, pin, {"get.json": GET, "put.json": b"{}\n"})
    result = run(repo)
    assert result.code == 1
    assert f"flow: pins of {FLOW} name 2 commits" in result.err


def test_every_module_directory_carries_a_pin_for_every_copy() -> None:
    for module in sorted(p for p in (ROOT / "tests/golden").iterdir() if p.is_dir()):
        pinned = {
            line.split()[1]
            for line in (module / "PIN").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        }
        assert pinned == {p.name for p in module.iterdir() if p.name != "PIN"}


@pytest.mark.concept("ME-29-A2")
def test_an_altered_copy_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    copy = repo / "tests/golden/flow/get.json"
    copy.write_bytes(copy.read_bytes().replace(b'"etag"', b'"etag" ', 1))
    result = run(repo)
    assert result.code == 1
    assert "flow: tests/golden/flow/get.json does not match its pin" in result.err


def test_a_changed_declaration_fails_the_run(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    with (repo / "tests/golden/assist/papaia-app.yaml").open("a", encoding="utf-8") as fh:
        fh.write("# edited by hand\n")
    result = run(repo)
    assert result.code == 1
    assert "assist: tests/golden/assist/papaia-app.yaml does not match its pin" in result.err


def test_a_copy_without_pin_and_a_pin_without_copy_fail(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    (repo / "tests/golden/flow/new.json").write_text("{}\n", encoding="utf-8")
    (repo / "tests/golden/assist/papaia-app.yaml").unlink()
    result = run(repo)
    assert result.code == 1
    assert "flow: tests/golden/flow/new.json is not pinned" in result.err
    assert "assist: tests/golden/assist/papaia-app.yaml is pinned but missing" in result.err


def test_a_module_directory_without_pin_fails(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    (repo / "tests/golden/flow/PIN").unlink()
    result = run(repo)
    assert result.code == 1
    assert "flow: tests/golden/flow/PIN missing" in result.err


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (f"sha256:{'0' * 63}  get.json  {FLOW}@{COMMIT}:a/get.json", "not a pin line"),
        (f"sha256:{'0' * 64}  get.json  {FLOW}@{COMMIT[:12]}:a/get.json", "not a pin line"),
        (f"sha256:{'0' * 64}  get.json  {FLOW}@{COMMIT}:../get.json", "path"),
        (f"sha256:{'0' * 64}  get.json  {FLOW}@{COMMIT}:/etc/get.json", "path"),
        (f"sha256:{'0' * 64}  get.json  Fidonis/other@{COMMIT}:a/get.json", "unknown repository"),
        (f"sha256:{'0' * 64}  PIN  {FLOW}@{COMMIT}:a/PIN", "file name"),
        (f"sha256:{'0' * 64}  get.json  {FLOW}@{COMMIT}:a/get.json extra", "not a pin line"),
    ],
)
def test_a_malformed_pin_line_fails(tmp_path: Path, line: str, reason: str) -> None:
    repo = small_repository(tmp_path, line + "\n", {"get.json": GET})
    result = run(repo)
    assert result.code == 1
    assert "tests/golden/flow/PIN:1:" in result.err
    assert reason in result.err


def test_a_copy_pinned_twice_fails(tmp_path: Path) -> None:
    line = pin_line(GET, "get.json", COMMIT, "a/get.json")
    repo = small_repository(tmp_path, line + line, {"get.json": GET})
    result = run(repo)
    assert result.code == 1
    assert "tests/golden/flow/PIN:2: get.json is pinned twice" in result.err


def test_a_symlinked_copy_fails(tmp_path: Path) -> None:
    repo = small_repository(tmp_path, pin_line(GET, "get.json", COMMIT, "a/get.json"), {})
    (tmp_path / "elsewhere.json").write_bytes(GET)
    (repo / "tests/golden/flow/get.json").symlink_to(tmp_path / "elsewhere.json")
    result = run(repo)
    assert result.code == 1
    assert "tests/golden/flow/get.json is not a regular file" in result.err


@pytest.mark.concept("ME-29-A2")
def test_the_pin_is_checked_against_the_pinned_commit_not_the_checkout(tmp_path: Path) -> None:
    checkout, commit = provider(tmp_path, {"rec/get.json": GET})
    pin = "# recorded answers of Flow\n" + pin_line(GET, "get.json", commit, "rec/get.json")
    repo = small_repository(tmp_path, pin, {"get.json": GET})
    # The checkout moves on; the pin still names the recorded state.
    (checkout / "rec/get.json").write_bytes(b"{}\n")
    git(checkout, "commit", "-q", "-am", "newer answers")
    result = run(repo, "--flow", str(checkout))
    assert result.code == 0, result.err
    assert f"flow: 1 pins of {FLOW} found" in result.out


def test_a_pin_that_does_not_belong_to_its_commit_fails(tmp_path: Path) -> None:
    checkout, commit = provider(tmp_path, {"rec/get.json": b"{}\n"})
    repo = small_repository(
        tmp_path, pin_line(GET, "get.json", commit, "rec/get.json"), {"get.json": GET}
    )
    result = run(repo, "--flow", str(checkout))
    assert result.code == 1
    assert f"get.json differs from {FLOW}@{commit[:12]}:rec/get.json" in result.err


def test_a_pinned_commit_missing_from_the_checkout_fails(tmp_path: Path) -> None:
    checkout, _commit = provider(tmp_path, {"rec/get.json": GET})
    repo = small_repository(
        tmp_path, pin_line(GET, "get.json", COMMIT, "rec/get.json"), {"get.json": GET}
    )
    result = run(repo, "--flow", str(checkout))
    assert result.code == 1
    assert f"rec/get.json not found at {COMMIT[:12]}" in result.err


def test_update_takes_the_files_at_the_head_commit_of_the_checkout(tmp_path: Path) -> None:
    checkout, old = provider(tmp_path, {"rec/get.json": GET})
    header = "# recorded answers of Flow\n"
    core = pin_line(b"x\n", "registry.yaml", COMMIT, "r.yaml", "Fidonis/papaia")
    pin = header + pin_line(GET, "get.json", old, "rec/get.json") + core
    repo = small_repository(tmp_path, pin, {"get.json": GET, "registry.yaml": b"x\n"})
    newer = b'{"request": {"method": "GET", "headers": {}}}\n'
    (checkout / "rec/get.json").write_bytes(newer)
    git(checkout, "commit", "-q", "-am", "newer answers")
    # Not committed: the working tree of the checkout plays no part.
    (checkout / "rec/get.json").write_bytes(b"dirty\n")
    head = git(checkout, "rev-parse", "HEAD")

    result = run(repo, "--update", "--flow", str(checkout))

    assert result.code == 0, result.err
    module = repo / "tests/golden/flow"
    assert (module / "get.json").read_bytes() == newer
    expected = header + pin_line(newer, "get.json", head, "rec/get.json") + core
    assert (module / "PIN").read_text(encoding="utf-8") == expected
    assert run(repo, "--flow", str(checkout)).code == 0


def test_update_needs_a_checkout(tmp_path: Path) -> None:
    repo = this_repository(tmp_path)
    result = run(repo, "--update")
    assert result.code == 2
    assert "--update needs --flow, --assist or --core" in result.err
