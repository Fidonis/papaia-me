"""Display name of the assistant module: "Assistant" in German and English.

The platform glossary (entry 45) fixes "Assistant" as the module's display
name in both languages and lists the earlier German name "Assistenz" (and its
plural) as replaced. German sentences use the name without an article, like
the other module names ("von Assistant", "Gespräch mit Assistant").

The word check covers every text this repository owns: templates, catalogues,
code and the declaration and options the tests feed in. The copies under
tests/golden/ are not this repository's texts; they are recorded by the
modules and pinned to the states they were taken from (scripts/check_golden.py).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import CHANNELS, FIXTURES, World, sign_in

ROOT = Path(__file__).parents[1]
# Glossary entry 45, `de.replaces`, with `compound: head`: the replaced word is
# also a hit at the end of a compound ("Chatassistenz"), not at its start.
REPLACED = re.compile(r"(?i:assistenz)(en)?(?!\w)")
TEXT_SUFFIXES = {".py", ".html", ".po", ".yaml", ".yml", ".json", ".md", ".txt"}
OWN_TEXTS = [
    ROOT / "src" / "app",
    FIXTURES,
    ROOT / "tests" / "conftest.py",
    ROOT / "tests" / "standins",
    ROOT / "docs",
    ROOT / "README.md",
]


def own_files() -> list[Path]:
    files: list[Path] = []
    for entry in OWN_TEXTS:
        if entry.is_file():
            files.append(entry)
            continue
        files.extend(p for p in sorted(entry.rglob("*")) if p.suffix in TEXT_SUFFIXES)
    return files


def test_word_check_finds_the_replaced_word_also_in_compounds() -> None:
    assert REPLACED.search("Chat der Assistenz")
    assert REPLACED.search("Andere Assistenzen")
    assert REPLACED.search("Chatassistenz")
    assert not REPLACED.search("Assistenzfunktion")
    assert not REPLACED.search("Gespräch mit Assistant")


@pytest.mark.concept("3.4")
def test_no_text_of_this_repository_uses_the_replaced_display_name() -> None:
    files = own_files()
    assert any(p.suffix == ".po" for p in files)
    assert any(p.suffix == ".html" for p in files)
    hits = [
        f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
        for path in files
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if REPLACED.search(line)
    ]
    assert hits == []


@pytest.mark.concept("3.4")
def test_assistant_module_and_its_groups_carry_the_display_name() -> None:
    registry = yaml.safe_load((FIXTURES / "registry.yaml").read_text(encoding="utf-8"))
    assist = next(m for m in registry["modules"] if m["module"] == "assist")
    assert assist["title"] == {"de": "Assistant", "en": "Assistant"}
    group = next(g for g in assist["groups"] if g["id"] == "assistant")
    assert group["title"]["de"] == "Ihr Assistant"
    name = next(s for s in group["settings"] if s["key"] == "name")
    assert name["title"]["de"] == "Name von Assistant"


@pytest.mark.concept("3.4")
def test_channel_option_reads_conversation_with_assistant() -> None:
    chat = next(c for c in CHANNELS if c["value"] == "chat")
    # English stays as it was; only the German name changes.
    assert chat["title"] == {"de": "Gespräch mit Assistant", "en": "Assistant chat"}


@pytest.mark.concept("3.4")
def test_assistant_pages_show_the_display_name(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    for path in ("/", "/m/assist/assistant", "/data"):
        page = client.get(path).text
        assert "Assistant" in page, path
        assert not REPLACED.search(page), path
