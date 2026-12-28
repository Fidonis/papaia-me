"""papaia Me 0.1.0, the first release.

Before 0.1.0 the area had no release, so nothing in the repository may read as
if there were an earlier one: the changelog has one dated section for 0.1.0,
the docs describe a database created before schema versioning instead of a
"version 0.1.0 database", and no tracked file names an id of the private work
plan. Requirement ids stay where they prove something (traceability table,
privacy documents), but every public document that uses them links to the page
that explains them. The README leads to the install steps of the core profile
`me`, and the release notes name the criteria deferred until Studio and Data
are released.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import check_release as cr

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "0.1.0"
# The current release; 0.1.1 was a security release of the image.
CURRENT = "0.5.0"
CHANGELOG = ROOT / "CHANGELOG.md"
EXPLAINED = "docs/requirement-ids.md"
CORE_INSTALL = "https://github.com/Fidonis/papaia/blob/main/README.md#mein-bereich-me"

# Prefixes of the private work plan's ticket ids, followed by a three-digit
# number (the pattern is assembled here so that this file does not match it).
PLAN_PREFIXES = (
    "ADD", "ASSIST", "CONN", "CORE", "DATA", "FLOW", "KIT", "KMAP", "MEB", "MGR",
    "PMCP", "QMCP", "SMCP", "STUDIO", "TOOLS", "WMCP",
)  # fmt: skip
PLAN_ID = re.compile(r"\b(?:" + "|".join(PLAN_PREFIXES) + r")-[0-9]{3}[a-z]?\b")
# Requirement ids of the suite's requirement list (ME-07-A7, MF-12, UXA-P13).
REQUIREMENT_ID = re.compile(r"\b(?P<prefix>ME|MF|PLT|ASS|GV|UXA)-P?[0-9]{1,3}(?:-A[0-9]+)?\b")
# Copies of other repositories' files, pinned by digest: not ours to edit.
FOREIGN = ("tests/golden/", "vendor/")
DEFERRED_NOTE = "Deferred until Studio and Data are released"
# The criteria the owner deferred until Studio and Data are released (at least).
DEFERRED_AT_LEAST = frozenset(
    {"ME-01-A3", "ME-02-A1", "ME-19-A2", "ME-20-A2", "ME-25-A2", "ME-30-A5"}
)


def _tracked() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True
    ).stdout
    return [raw.decode() for raw in out.split(b"\0") if raw]


def _text(rel: str) -> str | None:
    path = ROOT / rel
    if not path.is_file():
        return None
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _sections(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


def _section(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        body.append(line)
    return body


# --- the tag -------------------------------------------------------------------


def test_the_tag_of_the_current_release_passes_the_release_check() -> None:
    assert cr.check(ROOT, tag=f"v{CURRENT}") == []


def test_the_changelog_ends_with_the_first_release() -> None:
    sections = _sections(CHANGELOG.read_text(encoding="utf-8"))
    assert sections[0] == "## [Unreleased]"
    assert re.fullmatch(r"## \[0\.5\.0\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[1]), sections
    assert re.fullmatch(r"## \[0\.4\.0\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[2]), sections
    assert re.fullmatch(r"## \[0\.3\.0\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[3]), sections
    assert re.fullmatch(r"## \[0\.2\.1\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[4]), sections
    assert re.fullmatch(r"## \[0\.2\.0\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[5]), sections
    assert re.fullmatch(r"## \[0\.1\.1\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[6]), sections
    assert re.fullmatch(r"## \[0\.1\.0\] - [0-9]{4}-[0-9]{2}-[0-9]{2}", sections[7]), sections
    assert len(sections) == 8, "0.1.0 is the first release; no earlier section"  # noqa: PLR2004


def test_each_kind_of_change_appears_once_in_the_release_section() -> None:
    body = _section(CHANGELOG.read_text(encoding="utf-8"), f"## [{RELEASE}]")
    kinds = [line for line in body if line.startswith("### ")]
    assert kinds, "the release section is empty"
    assert len(kinds) == len(set(kinds)), kinds


KINDS = ("### Added", "### Changed", "### Deprecated", "### Removed", "### Fixed", "### Security")


def test_the_unreleased_section_sorts_its_entries_by_kind() -> None:
    # Between releases the entries collect here, and the release renames the
    # section (docs/release.md): empty right after a release, sorted in between.
    body = _section(CHANGELOG.read_text(encoding="utf-8"), "## [Unreleased]")
    content = [line for line in body if line.strip()]
    kinds = [line for line in content if line.startswith("### ")]
    assert set(kinds) <= set(KINDS), kinds
    assert len(kinds) == len(set(kinds)), kinds
    assert not content or content[0] in KINDS, content[:1]


# --- no trace of the private plan ----------------------------------------------


def test_no_tracked_file_names_an_id_of_the_private_work_plan() -> None:
    hits = []
    for rel in _tracked():
        if rel.startswith(FOREIGN) or rel == "uv.lock":
            continue
        text = _text(rel)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if PLAN_ID.search(line):
                hits.append(f"{rel}:{number}: {line.strip()[:100]}")
    assert hits == []


def test_the_plan_id_check_finds_an_id() -> None:
    assert PLAN_ID.search("see " + "MEB" + "-033 for details")
    assert PLAN_ID.search("(kit " + "KIT" + "-005)")
    assert not PLAN_ID.search("code PK-INPUT-001, HMAC-SHA-256, ME-07-A7")


# --- requirement ids are explained --------------------------------------------


def _public_markdown() -> list[str]:
    return [
        rel
        for rel in _tracked()
        if rel.endswith(".md") and not rel.startswith(FOREIGN) and rel != EXPLAINED
    ]


def test_every_public_document_with_requirement_ids_links_to_their_explanation() -> None:
    missing = []
    for rel in _public_markdown():
        text = _text(rel) or ""
        if REQUIREMENT_ID.search(text) and "requirement-ids.md" not in text:
            missing.append(rel)
    assert missing == []


def test_the_explanation_names_every_prefix_the_documents_use() -> None:
    explained = (ROOT / EXPLAINED).read_text(encoding="utf-8")
    used = set()
    for rel in [*_public_markdown(), EXPLAINED]:
        used |= {m["prefix"] for m in REQUIREMENT_ID.finditer(_text(rel) or "")}
    for prefix in used:
        assert re.search(rf"^\| `{prefix}-", explained, re.MULTILINE), prefix


# --- the first release in the docs ---------------------------------------------

# "a database of release 0.1.0 is taken over", "Datenbank von Version 0.1.0
# (ohne Vermerk)", "Übernahme von 0.1.0": an earlier 0.1.0 never existed.
EARLIER_RELEASE = re.compile(
    r"(?:database|Datenbank)\s+(?:of|von)\s+(?:release|Version)\s+0\.1\.0\b"
    r"|(?:Übernahme|upgrade|Upgrade)\s+(?:von|from)\s+(?:release\s+|Version\s+)?0\.1\.0\b"
    r"|0\.1\.0\s*\(ohne Vermerk\)"
    r"|\bRELEASE_0_1_0\b|\b_release_0_1_0\b|from_release_0_1_0",
)


def test_the_earlier_release_check_finds_the_old_wording() -> None:
    assert EARLIER_RELEASE.search("A database of release 0.1.0 is taken over")
    assert EARLIER_RELEASE.search("Eine Datenbank von Version 0.1.0 (ohne Vermerk)")
    assert EARLIER_RELEASE.search("Übernahme von 0.1.0")
    assert not EARLIER_RELEASE.search("papaia Me 0.1.0 is the first release")


def test_no_text_treats_0_1_0_as_an_earlier_release() -> None:
    hits = []
    for rel in _tracked():
        if rel.startswith(FOREIGN) or rel in {"uv.lock", "CHANGELOG.md"}:
            continue
        if rel == "tests/test_first_release.py":
            continue
        for number, line in enumerate((_text(rel) or "").splitlines(), start=1):
            if EARLIER_RELEASE.search(line):
                hits.append(f"{rel}:{number}: {line.strip()[:100]}")
    assert hits == []


def test_readme_and_operations_guide_say_this_is_the_first_release() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs/betrieb-installation-upgrade-sicherung.md").read_text(encoding="utf-8")
    assert "first release" in readme
    assert "before schema versioning" in readme
    assert "erste Release" in guide
    assert "vor der Schemaversionierung" in guide


def test_the_readme_links_to_the_core_install_steps_of_the_profile_me() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    install = "\n".join(_section(readme, "## Installation, upgrade and backup"))
    assert CORE_INSTALL in install
    assert "COMPOSE_PROFILES" in install


# --- deferred criteria are named in the release notes ---------------------------


def _deferred_in_traceability() -> set[str]:
    rows = (ROOT / "docs/traceability.md").read_text(encoding="utf-8").splitlines()
    return {
        row.split("|")[1].strip()
        for row in rows
        if row.startswith("| ME-") and DEFERRED_NOTE in row
    }


def test_the_deferred_criteria_are_marked_in_the_traceability_table() -> None:
    assert _deferred_in_traceability() >= DEFERRED_AT_LEAST


def test_the_release_notes_name_every_deferred_criterion() -> None:
    body = "\n".join(_section(CHANGELOG.read_text(encoding="utf-8"), f"## [{RELEASE}]"))
    named = set(re.findall(r"\bME-[0-9]{2}-A[0-9]+\b", body))
    assert named == _deferred_in_traceability()
    assert DEFERRED_NOTE in body
