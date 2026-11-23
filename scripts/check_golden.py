"""Check the copies under tests/golden/ against their pins.

The answers of Flow and Assist and the declarations of the modules are recorded
in the modules' own repositories; this repository replays copies of them
(tests/test_golden_modules.py). Each directory tests/golden/<module>/ holds the
copies and a file PIN. A line of PIN names one copy, the SHA-256 digest of its
bytes and the fixed state of the module it was taken from:

    sha256:<64 hex>  <file>  <repository>@<40 hex commit>:<path in the repository>

Lines starting with `#` and empty lines are comments.

Without options the check reads only this repository: every copy is pinned,
every pinned copy is present and its digest equals the pin, and the copies a
directory takes from one repository name one commit of it, so they are one
state of that module and not a mix. An altered copy fails the run. No checkout
of another module is looked for.

With --flow, --assist or --core DIR (a git checkout of that module) the check
also reads every file pinned to that repository at its pinned commit and
compares it with the pin, so a pin that does not belong to the state it names
fails too. The working tree and the checked-out branch of DIR play no part.

With --update the files pinned to the given checkouts are taken from their HEAD
commit: the copies are written anew and their PIN lines name that commit.

    python scripts/check_golden.py [--update] [--flow DIR] [--assist DIR] [--core DIR]

Exit code 0: all pins hold; 1: a pin does not hold; 2: wrong usage.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
PIN = "PIN"

# Option name -> repository a pin may name.
REPOSITORIES = {
    "flow": "Fidonis/papaia-flow",
    "assist": "Fidonis/papaia-assist",
    "core": "Fidonis/papaia",
}
MAX_PIN_BYTES = 64 * 1024
MAX_COPY_BYTES = 16 * 1024 * 1024

_LINE = re.compile(
    r"sha256:(?P<digest>[0-9a-f]{64})  (?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,127})  "
    r"(?P<repository>[A-Za-z0-9-]+/[A-Za-z0-9._-]+)@(?P<commit>[0-9a-f]{40})"
    r":(?P<path>[A-Za-z0-9._/-]{1,512})"
)


@dataclass(frozen=True)
class Pin:
    digest: str  # hex, without the prefix
    name: str
    repository: str
    commit: str
    path: str
    line: int

    def text(self) -> str:
        return f"sha256:{self.digest}  {self.name}  {self.repository}@{self.commit}:{self.path}"

    def source(self) -> str:
        return f"{self.repository}@{self.commit[:12]}:{self.path}"


@dataclass
class Module:
    directory: Path
    lines: list[str]  # the PIN file, line by line, for --update
    pins: list[Pin]

    @property
    def name(self) -> str:
        return self.directory.name


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def shown(path: Path) -> str:
    return str(path.relative_to(ROOT))


def parse_line(text: str, number: int, where: str) -> tuple[Pin | None, str | None]:
    """The pin of one line, or the reason it is not one."""
    found = _LINE.fullmatch(text)
    if found is None:
        return None, f"{where}:{number}: not a pin line"
    pin = Pin(line=number, **found.groupdict())
    if pin.name == PIN:
        return None, f"{where}:{number}: file name {PIN} is reserved"
    if pin.repository not in REPOSITORIES.values():
        return None, f"{where}:{number}: unknown repository {pin.repository}"
    parts = PurePosixPath(pin.path).parts
    if pin.path.startswith("/") or any(p in {".", ".."} for p in parts) or "//" in pin.path:
        return None, f"{where}:{number}: path must be relative, without . or .."
    return pin, None


def read_module(directory: Path, problems: list[str]) -> Module | None:
    pin_file = directory / PIN
    where = shown(pin_file)
    if pin_file.is_symlink() or not pin_file.is_file():
        problems.append(f"{directory.name}: {where} missing")
        return None
    data = pin_file.read_bytes()
    if len(data) > MAX_PIN_BYTES:
        problems.append(f"{directory.name}: {where} larger than {MAX_PIN_BYTES} bytes")
        return None
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        problems.append(f"{directory.name}: {where} is not UTF-8")
        return None
    pins: list[Pin] = []
    seen: set[str] = set()
    for number, text in enumerate(lines, start=1):
        if not text.strip() or text.startswith("#"):
            continue
        pin, problem = parse_line(text, number, where)
        if pin is None:
            problems.append(f"{directory.name}: {problem}")
        elif pin.name in seen:
            problems.append(f"{directory.name}: {where}:{number}: {pin.name} is pinned twice")
        else:
            seen.add(pin.name)
            pins.append(pin)
    return Module(directory, lines, pins)


def modules(problems: list[str]) -> list[Module]:
    found: list[Module] = []
    if not GOLDEN.is_dir():
        problems.append(f"{shown(GOLDEN)} missing")
        return found
    for entry in sorted(GOLDEN.iterdir()):
        if entry.is_dir() and not entry.is_symlink():
            module = read_module(entry, problems)
            if module is not None:
                found.append(module)
        else:
            problems.append(f"{shown(entry)} is not in a module directory")
    return found


def check_one_state(module: Module, problems: list[str]) -> None:
    """The copies a directory takes from one repository come from one commit of it."""
    commits: dict[str, set[str]] = {}
    for pin in module.pins:
        commits.setdefault(pin.repository, set()).add(pin.commit)
    for repository, found in sorted(commits.items()):
        if len(found) > 1:
            shown_commits = ", ".join(sorted(c[:12] for c in found))
            problems.append(
                f"{module.name}: pins of {repository} name {len(found)} commits ({shown_commits});"
                " one state only"
            )


def check_copies(module: Module, problems: list[str]) -> None:
    """Every copy pinned, every pinned copy present and equal to its digest."""
    pinned = {pin.name for pin in module.pins}
    for entry in sorted(module.directory.iterdir()):
        if entry.name != PIN and entry.name not in pinned:
            problems.append(f"{module.name}: {shown(entry)} is not pinned")
    for pin in module.pins:
        copy = module.directory / pin.name
        if copy.is_symlink() or (copy.exists() and not copy.is_file()):
            problems.append(f"{module.name}: {shown(copy)} is not a regular file")
        elif not copy.exists():
            problems.append(f"{module.name}: {shown(copy)} is pinned but missing")
        elif copy.stat().st_size > MAX_COPY_BYTES:
            problems.append(f"{module.name}: {shown(copy)} larger than {MAX_COPY_BYTES} bytes")
        elif sha256(copy.read_bytes()) != pin.digest:
            problems.append(f"{module.name}: {shown(copy)} does not match its pin")


def git_blob(checkout: Path, revision: str, path: str) -> bytes | None:
    """The file `path` at `revision` of the checkout, or None if it is not there."""
    done = subprocess.run(
        ["git", "-C", str(checkout), "cat-file", "blob", f"{revision}:{path}"],
        capture_output=True,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def head(checkout: Path) -> str | None:
    done = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "--verify", "HEAD^{commit}"],
        capture_output=True,
        text=True,
        check=False,
    )
    commit = done.stdout.strip()
    return commit if done.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", commit) else None


def check_sources(module: Module, repository: str, checkout: Path, problems: list[str]) -> int:
    """Pins of `repository` against their commits in the checkout; returns how many."""
    count = 0
    for pin in module.pins:
        if pin.repository != repository:
            continue
        count += 1
        data = git_blob(checkout, pin.commit, pin.path)
        if data is None:
            problems.append(
                f"{module.name}: {pin.path} not found at {pin.commit[:12]} in {checkout}"
            )
        elif sha256(data) != pin.digest:
            problems.append(f"{module.name}: {pin.name} differs from {pin.source()}")
    return count


def take(
    module: Module, repository: str, checkout: Path, commit: str, problems: list[str]
) -> list[tuple[Pin, bytes]]:
    """New pins and contents of the files of `repository` at `commit` of the checkout."""
    taken: list[tuple[Pin, bytes]] = []
    for pin in module.pins:
        if pin.repository != repository:
            continue
        copy = module.directory / pin.name
        if copy.is_symlink() or (copy.exists() and not copy.is_file()):
            problems.append(f"{module.name}: {shown(copy)} is not a regular file")
            continue
        data = git_blob(checkout, commit, pin.path)
        if data is None:
            problems.append(f"{module.name}: {pin.path} not found at {commit[:12]} in {checkout}")
        else:
            taken.append((replace(pin, digest=sha256(data), commit=commit), data))
    return taken


def update(found: list[Module], checkouts: dict[str, Path], problems: list[str]) -> None:
    """Take the pinned files from the HEAD commits; nothing is written if one is missing."""
    plan: list[tuple[Module, list[tuple[Pin, bytes]], Path]] = []
    for repository, checkout in checkouts.items():
        commit = head(checkout)
        if commit is None:
            problems.append(f"{repository}: {checkout} is not a git checkout with a commit")
            continue
        plan += [(m, take(m, repository, checkout, commit, problems), checkout) for m in found]
    if problems:
        return
    for module, taken, checkout in plan:
        if not taken:
            continue
        for new, data in taken:
            (module.directory / new.name).write_bytes(data)
            module.lines[new.line - 1] = new.text()
        lines = {new.line: new for new, _data in taken}
        module.pins = [lines.get(pin.line, pin) for pin in module.pins]
        text = "\n".join(module.lines) + "\n"
        (module.directory / PIN).write_text(text, encoding="utf-8", newline="\n")
        print(f"check_golden: {module.name}: {len(taken)} files taken from {checkout}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--update", action="store_true", help="take the files from HEAD")
    for option, repository in REPOSITORIES.items():
        parser.add_argument(
            f"--{option}", type=Path, metavar="DIR", help=f"git checkout of {repository}"
        )
    args = parser.parse_args(argv)
    checkouts = {
        REPOSITORIES[option]: getattr(args, option)
        for option in REPOSITORIES
        if getattr(args, option) is not None
    }
    if args.update and not checkouts:
        parser.error("--update needs --flow, --assist or --core")

    problems: list[str] = []
    found = modules(problems)
    for repository, checkout in checkouts.items():
        if not checkout.is_dir():
            problems.append(f"{repository}: no checkout at {checkout}")
    if args.update and not problems:
        update(found, checkouts, problems)
    for module in found:
        before = len(problems)
        check_copies(module, problems)
        check_one_state(module, problems)
        if len(problems) == before:
            print(f"check_golden: {module.name}: {len(module.pins)} copies match their pins")
        for repository, checkout in checkouts.items():
            if not checkout.is_dir():
                continue
            before = len(problems)
            count = check_sources(module, repository, checkout, problems)
            if count and len(problems) == before:
                print(f"check_golden: {module.name}: {count} pins of {repository} found")
    for problem in problems:
        print(f"check_golden: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
