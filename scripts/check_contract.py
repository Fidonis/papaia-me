"""Check that Me names one contract generation and one decision record of the core.

The core ships Mein Bereich under one decision record; it names the contract
generation from which `me-web` is attachable and `personal_settings:` is valid
(ME-23-A1, ME-25-A1). This check reads the pinned copy of that record under
tests/golden/core/ (its digest and commit are checked by scripts/check_golden.py)
and compares:

* the record: exactly one copy; its front matter carries its number and its
  text names exactly one generation;
* the manifests of Flow and Assist under tests/golden/: their list of
  generations names `personal_settings:` under the same number, and they
  require at least that generation;
* the docs of this repository: docs/vertragsannahmen.md names the generation,
  the record as `papaia ADR <number>` and the commit the core copy is pinned
  to; no file names another `papaia ADR` number or another generation for the
  contract, and none carries the old references to the contract (the earlier
  record number, branch and file of the core).

With --core DIR (a git checkout of the core) the check also reads the core's
generation table `ADDON_API` at the pinned commit: exactly one generation names
`personal_settings:` and `me-web`, it is the same number, and it names the same
record. The table is read there and not copied, because its wording names
products this repository does not name.

    python scripts/check_contract.py [--core DIR]

Exit code 0: one generation and one record everywhere; 1: a difference; 2: a
copy or the checkout is missing or unreadable.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
CORE = GOLDEN / "core"
MANIFESTS = {
    "Flow": GOLDEN / "flow" / "papaia-app.yaml",
    "Assist": GOLDEN / "assist" / "papaia-app.yaml",
}
DOC = ROOT / "docs" / "vertragsannahmen.md"
# Files of this repository whose text is read for references; copies of other
# repositories are theirs, and this check and its test name the old references.
TEXT_SUFFIXES = {".md", ".py", ".yaml", ".yml", ".toml", ".txt", ".html", ".po", ".json"}
SKIP_DIRS = {".git", ".venv", ".pk", "node_modules", "vendor", "build", "__pycache__"}
SKIP_FILES = {Path("scripts/check_contract.py"), Path("tests/test_check_contract.py")}
MAX_TEXT = 2 * 1024 * 1024

# `#   8  `personal_settings:`; `me-web` and `prefs` attachable (ADR 0020)`
_GENERATION = re.compile(r"^#\s+(\d{1,3})\s{2,}(.*)$")
_ADR = re.compile(r"\(ADR (\d{4})\)")
_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_FRONT_ADR = re.compile(r"^adr:\s*(\d{4})\s*$", re.M)
_RECORD_GENERATION = re.compile(r"contract generation (\d{1,3})")
_CITED = re.compile(r"papaia ADR (\d{4})")
_DOC_GENERATION = re.compile(r"Vertragsgeneration (\d{1,3})")
_PIN = re.compile(r"  Fidonis/papaia@([0-9a-f]{40}):")
# The contract before the integration state: the record number, branch and file it had.
OLD_REFERENCES = (
    re.compile(r"ADR 0015"),
    re.compile(r"feat/personal-settings"),
    re.compile(r"personal-settings-contract\.md"),
)


class MissingCopyError(Exception):
    """A copy or checkout this check needs is not there or cannot be read."""


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise MissingCopyError(f"{path.relative_to(ROOT)} cannot be read") from exc


def generations(text: str) -> dict[int, str]:
    """The numbered list of generations in a comment block, continuation lines joined."""
    found: dict[int, str] = {}
    last: int | None = None
    for line in text.splitlines():
        match = _GENERATION.match(line.strip())
        if match:
            last = int(match.group(1))
            found[last] = match.group(2)
        elif last is not None and line.strip().startswith("#") and line.strip("# ").strip():
            found[last] += " " + line.strip("# ").strip()
        else:
            last = None
    return found


def pinned_commit() -> str:
    commits: set[str] = set(_PIN.findall(read(CORE / "PIN")))
    if len(commits) != 1:
        raise MissingCopyError(f"tests/golden/core/PIN names {len(commits)} commits of the core")
    (commit,) = commits
    return commit


def record(problems: list[str]) -> tuple[int, str] | None:
    """The generation the core's record names, and the record's number."""
    copies = sorted(p for p in CORE.glob("[0-9][0-9][0-9][0-9]-*.md"))
    if len(copies) != 1:
        problems.append(f"tests/golden/core: {len(copies)} decision records, one expected")
        return None
    text = read(copies[0])
    # Read as text: YAML would take the leading zero of `adr: 0020` for an octal number.
    front = _FRONT.match(text)
    number = _FRONT_ADR.search(front.group(1)) if front else None
    if number is None or not copies[0].name.startswith(number.group(1) + "-"):
        problems.append(f"{copies[0].name}: front matter does not carry the number of the file")
        return None
    named = sorted({int(n) for n in _RECORD_GENERATION.findall(text)})
    if len(named) != 1:
        problems.append(f"{copies[0].name}: names generations {named}, one expected")
        return None
    return named[0], number.group(1)


def check_table(core: Path, generation: int, number: str, problems: list[str]) -> None:
    """`ADDON_API` of the core at the pinned commit agrees with the record."""
    commit = pinned_commit()
    done = subprocess.run(
        ["git", "-C", str(core), "cat-file", "blob", f"{commit}:ADDON_API"],
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        raise MissingCopyError(f"ADDON_API not found at {commit[:12]} in {core}")
    listed = generations(done.stdout.decode("utf-8", "replace"))
    hits = [(n, m) for n, m in listed.items() if "`personal_settings:`" in m and "`me-web`" in m]
    if len(hits) != 1:
        problems.append(f"ADDON_API: {len(hits)} generations name personal_settings and me-web")
        return
    found, meaning = hits[0]
    if found != generation:
        problems.append(f"ADDON_API: generation {found}, the record names {generation}")
    if _ADR.findall(meaning) != [number]:
        problems.append(
            f"ADDON_API: generation {found} names {_ADR.findall(meaning)}, not {number}"
        )


def check_manifests(generation: int, problems: list[str]) -> None:
    for module, path in MANIFESTS.items():
        text = read(path)
        listed = [n for n, m in generations(text).items() if m.startswith("`personal_settings:`")]
        if listed != [generation]:
            problems.append(
                f"{module} manifest: personal_settings under {listed}, not {generation}"
            )
        requires = (yaml.safe_load(text) or {}).get("requires") or {}
        wanted = requires.get("addon_api")
        values = wanted if isinstance(wanted, list) else [wanted]
        if not values or not all(isinstance(v, int) and v >= generation for v in values):
            problems.append(f"{module} manifest: requires addon_api {wanted}, below {generation}")


def texts() -> list[tuple[Path, str]]:
    """The text files of this repository, without copies, tools and caches."""
    found: list[tuple[Path, str]] = []
    for folder, dirs, files in os.walk(ROOT):
        here = Path(folder).relative_to(ROOT)
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and (here / d).parts[:2] != ("tests", "golden")
        )
        for name in sorted(files):
            path, rel = Path(folder) / name, here / name
            if (
                path.suffix not in TEXT_SUFFIXES
                or rel in SKIP_FILES
                or path.is_symlink()
                or path.stat().st_size > MAX_TEXT
            ):
                continue
            try:
                found.append((rel, path.read_text(encoding="utf-8")))
            except UnicodeDecodeError:
                continue
    return found


def check_docs(generation: int, number: str, problems: list[str]) -> None:
    doc = read(DOC)
    commit = pinned_commit()
    if f"Vertragsgeneration {generation}" not in doc:
        problems.append(f"{DOC.name}: does not name Vertragsgeneration {generation}")
    if f"papaia ADR {number}" not in doc:
        problems.append(f"{DOC.name}: does not name papaia ADR {number}")
    if commit[:12] not in doc:
        problems.append(f"{DOC.name}: does not name the pinned state {commit[:12]} of the core")
    for rel, text in texts():
        for cited in sorted(set(_CITED.findall(text)) - {number}):
            problems.append(f"{rel}: names papaia ADR {cited}, not {number}")
        for named in sorted({int(n) for n in _DOC_GENERATION.findall(text)} - {generation}):
            problems.append(f"{rel}: names Vertragsgeneration {named}, not {generation}")
        for old in OLD_REFERENCES:
            if old.search(text):
                problems.append(f"{rel}: old reference {old.pattern.replace(chr(92), '')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--core", type=Path, metavar="DIR", help="git checkout of Fidonis/papaia")
    args = parser.parse_args(argv)
    problems: list[str] = []
    try:
        found = record(problems)
        if found is not None:
            generation, number = found
            if args.core is not None:
                check_table(args.core, generation, number, problems)
            check_manifests(generation, problems)
            check_docs(generation, number, problems)
    except MissingCopyError as exc:
        print(f"check_contract: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"check_contract: {problem}", file=sys.stderr)
    if problems or found is None:
        return 1
    where = " and the core's ADDON_API" if args.core is not None else ""
    print(f"check_contract: generation {generation} and papaia ADR {number} everywhere{where}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
