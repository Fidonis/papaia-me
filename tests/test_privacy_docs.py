"""The documents for the works council and the data protection officer (ME-39-A1, MF-33).

`docs/privacy/mein-bereich.md` is the area's file of the core's data protection
package (governance GV-22, file `mein-bereich.md`); `docs/privacy/pruefbogen.md`
is the review sheet for the two named reviewers. These tests keep both in step
with the code:

- links: every relative link and anchor resolves; external links are https and
  point only to the two legal sources the documents cite;
- criteria: every statement row and every claim of a technical lock names the
  acceptance criterion that proves it (ME-39-A1, EXK-PLT-65-A4);
- declarations: the logged operations, the preference fields, the readers of
  `prefs`, the volume, the fresh sign-in window and the absent per-person
  metric are read from the code and the compose file and compared with the
  marked blocks of the document, in both directions.
"""

from __future__ import annotations

import ast
import json
import logging
import re
from pathlib import Path

import pytest
import yaml

from app.audit import AuditLog
from app.auth.fresh import ACTIONS, FRESH_SECONDS
from app.routers import (
    activity,
    auth,
    data,
    documents,
    groups,
    memory,
    notifications,
    pages,
    platform_memory,
    platform_memory_shared,
)
from prefs import main as prefs_main
from prefs import model as prefs_model

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs" / "privacy"
DOCUMENT = DOCS / "mein-bereich.md"
REVIEW = DOCS / "pruefbogen.md"
COMPOSE = ROOT / "docker" / "me" / "compose.yaml"
SOURCES = (ROOT / "src" / "app", ROOT / "src" / "prefs")

# The legal sources the documents may link to (MF-33, governance GV-27).
EXTERNAL_HOSTS = frozenset({"eur-lex.europa.eu", "www.gesetze-im-internet.de"})

# Same patterns as the core's package check (governance GV-23).
CLAIM = re.compile(r"technisch gesperrt|nicht möglich", re.IGNORECASE)
_IMPOSSIBLE = re.compile(r"nicht möglich|unmöglich|ausgeschlossen", re.IGNORECASE)
_EVALUATION = re.compile(
    r"auswert|aufschlüssel|kontroll|überwach|verhalten|leistung|statistik|nutzung|"
    r"(?:nach|je|über) (?:einzelne[rn]? )?Person",
    re.IGNORECASE,
)
_CLAUSE = re.compile(r"[.;|]\s")
CRITERION = re.compile(r"\b(?:[A-Z]{2,4}-)+[A-Z]?\d+(?:-[A-Z]?\d+)*\b")

# Wording of the sentence on codetermination (modul-me MF-33, RE-17).
CODETERMINATION = (
    "Mein Bereich bietet keine Auswertung über einzelne Personen an und sperrt sie in "
    "Oberflächen und Schnittstellen; mit Zugriff auf Host oder Datenbanken bleiben Rohdaten "
    "technisch lesbar (Restwege nach governance GV-27)."
)

# The questions ME-39-A1 asks, each a section of the document.
SECTIONS = (
    "Was Mein Bereich zeigt",
    "Wer was sehen kann",
    "Was protokolliert wird",
    "Was technisch gesperrt ist",
    "Verarbeitung",
    "Betroffenenrechte",
    "Mitbestimmung",
)

_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_BLOCK = re.compile(r"<!-- abgleich: ([a-z-]+) -->\n(.*?)\n<!-- ende abgleich -->", re.DOTALL)
_CODE = re.compile(r"`([^`]+)`")


def _text(path: Path) -> str:
    assert path.is_file(), f"{path.relative_to(ROOT)} is missing"
    return path.read_text(encoding="utf-8")


def _slug(heading: str) -> str:
    """The anchor a Markdown renderer gives a heading (lower case, words joined by '-')."""
    text = re.sub(r"[`*_]", "", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def _anchors(text: str) -> set[str]:
    return {_slug(title) for _, title in _HEADING.findall(text)}


def _block(name: str) -> str:
    blocks = dict(_BLOCK.findall(_text(DOCUMENT)))
    assert name in blocks, f"block 'abgleich: {name}' is missing"
    return str(blocks[name])


def _first_column(block: str) -> set[str]:
    """The names in backticks of the first column of a Markdown table."""
    names: set[str] = set()
    for line in block.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.startswith("|") or set(cells[0]) <= {"-", ":", " "}:
            continue
        names |= set(_CODE.findall(cells[0]))
    return names


def _rows(block: str) -> list[list[str]]:
    rows = []
    for line in block.splitlines()[2:]:
        if line.startswith("|"):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows


# ─── what the code declares ──────────────────────────────────────────────


def _audited_operations() -> set[str]:
    """Every operation and event name a `papaia.audit/1` row of the area or of `prefs` carries."""
    found = {action.operation for action in ACTIONS.values()}
    for source in SOURCES:
        for path in sorted(source.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                for keyword in node.keywords:
                    # `operate_item(operation=...)` names the item operation of the module
                    # call; its audit row is `me.<operation>` (documented in the text).
                    if name == "operate_item":
                        continue
                    if keyword.arg == "operation" and isinstance(keyword.value, ast.Constant):
                        found.add(str(keyword.value.value))
                # Service.check(request, "<operation>", effect): refusals of the check chain.
                operation = node.args[1] if name == "check" and len(node.args) >= 2 else None
                if isinstance(operation, ast.Constant) and isinstance(operation.value, str):
                    found.add(operation.value)
                # AuditLog._base(correlation_id, result, "<event>"): events besides "operation".
                if name == "_base" and len(node.args) == 3:
                    event = node.args[2]
                    if isinstance(event, ast.Constant) and event.value != "operation":
                        found.add(str(event.value))
    return found


def _prefs_paths() -> set[str]:
    paths: set[str] = set()
    tree = ast.parse(Path(prefs_main.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for decorator in node.decorator_list:
                if isinstance(decorator, ast.Call) and decorator.args:
                    target = decorator.args[0]
                    if isinstance(target, ast.Constant):
                        paths.add(str(target.value))
                    elif isinstance(target, ast.Name):
                        paths.add(str(getattr(prefs_main, target.id)))
    return paths


def _area_paths() -> set[str]:
    return {
        route.path  # type: ignore[attr-defined]
        for router in (
            activity.router,
            auth.router,
            data.router,
            documents.router,
            groups.router,
            memory.router,
            pages.router,
            platform_memory.router,
            platform_memory_shared.router,
            notifications.router,
        )
        for route in router.routes
    }


def _compose() -> dict[str, object]:
    loaded = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


# ─── links ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", [DOCUMENT, REVIEW], ids=lambda p: p.name)
def test_relative_links_and_anchors_resolve(path: Path) -> None:
    text = _text(path)
    broken = []
    for target in _LINK.findall(text):
        if target.startswith(("https://", "http://", "mailto:")):
            continue
        file_part, _, anchor = target.partition("#")
        linked = (path.parent / file_part).resolve() if file_part else path
        resolves = linked.is_file() and (
            not anchor or anchor in _anchors(linked.read_text(encoding="utf-8"))
        )
        if not resolves:
            broken.append(target)
    assert broken == []


@pytest.mark.parametrize("path", [DOCUMENT, REVIEW], ids=lambda p: p.name)
def test_external_links_are_https_legal_sources(path: Path) -> None:
    external = [t for t in _LINK.findall(_text(path)) if t.startswith(("http://", "https://"))]
    external += re.findall(r"<(https?://[^>]+)>", _text(path))
    wrong = [
        t for t in external if not t.startswith("https://") or t.split("/")[2] not in EXTERNAL_HOSTS
    ]
    assert wrong == []


def test_relative_links_stay_inside_the_repository() -> None:
    for path in (DOCUMENT, REVIEW):
        for target in _LINK.findall(_text(path)):
            if target.startswith(("https://", "http://", "mailto:", "#")):
                continue
            linked = (path.parent / target.partition("#")[0]).resolve()
            assert linked.is_relative_to(ROOT), target


# ─── structure and criteria ──────────────────────────────────────────────


def test_document_answers_every_question_of_the_criterion() -> None:
    titles = [re.sub(r"^\d+\s+", "", t) for _, t in _HEADING.findall(_text(DOCUMENT))]
    missing = [s for s in SECTIONS if s not in titles]
    assert missing == []


def test_document_carries_the_sentence_on_codetermination_verbatim() -> None:
    assert CODETERMINATION in " ".join(_text(DOCUMENT).split())


def test_every_claim_of_a_technical_lock_names_a_criterion() -> None:
    bare = [
        line
        for path in (DOCUMENT, REVIEW)
        for line in _text(path).splitlines()
        if CLAIM.search(line) and not CRITERION.search(line) and not line.startswith("#")
    ]
    assert bare == []


def test_no_claim_of_impossibility_about_evaluating_persons() -> None:
    # RE-17 / governance GV-27: a lock on evaluating or monitoring persons is
    # worded as "nicht angeboten und gesperrt", never as "nicht möglich".
    offending = [
        clause.strip()
        for path in (DOCUMENT, REVIEW)
        for clause in _CLAUSE.split(" ".join(_text(path).split()))
        if _IMPOSSIBLE.search(clause) and _EVALUATION.search(clause)
    ]
    assert offending == []


def test_no_bare_protokoll_where_the_audit_log_is_meant() -> None:
    # Glossary RE-18: "Audit-Log", not "Protokoll"; the verb "protokollieren"
    # and the core's file name `protokollierung.md` stay.
    text = re.sub(r"`[^`]*`", "", _text(DOCUMENT) + _text(REVIEW))
    assert re.findall(r"\bProtokoll\w*", text) == []


@pytest.mark.parametrize("block", ["zeigt", "sicht", "protokoll", "gesperrt", "rechte"])
def test_every_statement_row_names_a_criterion(block: str) -> None:
    rows = _rows(_block(block))
    assert rows, f"block '{block}' has no rows"
    for row in rows:
        assert CRITERION.search(row[-1]), f"{block}: row '{row[0]}' names no criterion"
        assert all(cell for cell in row), f"{block}: row '{row[0]}' has an empty cell"


def test_rights_table_covers_articles_15_to_21() -> None:
    articles = {re.sub(r"\D", "", row[0]) for row in _rows(_block("rechte"))}
    assert articles == {str(n) for n in range(15, 22)}


# Modules and core services the table of rights must cover (ME-37-A1, ME-09-A1/A2).
RIGHTS_MODULES = frozenset(
    {
        "Gedächtnis",
        "Assistant",
        "Flow",
        "Studio",
        "Data",
        "Verbindungsregister",
        "Suchserver",
        "Chat",
        "Modellzugang",
        "Anmeldedienst",
        "Mein Bereich (`prefs`)",
    }
)


def test_rights_per_module_and_category_have_no_empty_cell() -> None:
    """ME-37-A1: every right of every category points to a place in Me or a request."""
    rows = _rows(_block("rechte-module"))
    assert {row[0] for row in rows} == RIGHTS_MODULES
    for row in rows:
        assert len(row) == 6 and all(row), row  # noqa: PLR2004 - module, category, four rights
        for cell in row[2:]:
            assert cell.startswith(("in Me:", "Antrag:")), row


def test_core_services_without_overview_are_requests_in_the_table() -> None:
    """What the area cannot show, it must not claim to serve (ME-09-A2)."""
    for row in _rows(_block("rechte-module")):
        if row[0] in ("Chat", "Modellzugang", "Anmeldedienst"):
            assert all(cell.startswith("Antrag:") for cell in row[2:]), row


# ─── declarations of the code ────────────────────────────────────────────


def test_logged_operations_match_the_code() -> None:
    documented = _first_column(_block("protokoll"))
    declared = _audited_operations()
    assert documented - declared == set(), "documented but never written"
    assert declared - documented == set(), "written but not documented"


def test_preference_fields_match_the_model() -> None:
    rows = _rows(_block("prefs"))
    documented = [_CODE.findall(row[0])[0] for row in rows]
    assert documented == list(prefs_model.FIELDS)
    readable = {_CODE.findall(row[0])[0] for row in rows if row[1].startswith("ja")}
    assert readable == set(prefs_model.NOTIFICATION_FIELDS)


def test_readers_of_prefs_match_the_service() -> None:
    block = _block("leser")
    assert set(_CODE.findall(block)) == set(prefs_main.NOTIFY_READERS) | {prefs_main.READ_ROLE}


def test_storage_matches_the_compose_file() -> None:
    compose = _compose()
    volumes = compose.get("volumes")
    assert isinstance(volumes, dict)
    assert set(_CODE.findall(_block("speicher"))) == set(volumes)
    services = compose["services"]
    assert isinstance(services, dict)
    web = services["me-web"]
    # "Mein Bereich speichert selbst nichts" (ME-36-A1): read-only, only read-only mounts.
    assert web["read_only"] is True
    assert all(str(mount).endswith(":ro") for mount in web.get("volumes", []))


def test_fresh_sign_in_window_matches_the_code() -> None:
    block = _block("gesperrt")
    assert f"{FRESH_SECONDS} Sekunden" in block
    for action in ACTIONS.values():
        assert f"`{action.confirm}`" in block, action.confirm


def test_pages_named_in_the_document_exist() -> None:
    named = {p for p in _first_column(_block("zeigt")) if p.startswith("/")}
    assert named
    assert named - _area_paths() == set()


def test_no_metric_and_no_per_person_route_exists() -> None:
    """ME-35-A3: neither the area nor `prefs` offers a metric or a usage figure per person."""
    paths = _area_paths() | _prefs_paths()
    assert not [p for p in paths if re.search(r"metric|usage|stats|admin|report", p)]
    assert "`/metrics`" in _block("gesperrt")


# ─── access log and record of processing (ME-35-A4, ME-37-A3) ─────────────

OPERATIONS_GUIDE = ROOT / "docs" / "betrieb-installation-upgrade-sicherung.md"
_GUIDE_BLOCK = re.compile(
    r"<!-- abgleich: zugriffsprotokoll -->\n(.*?)<!-- ende abgleich -->", re.S
)


class _Rows(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, object]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.rows.append(json.loads(record.getMessage()))


def _written_fields() -> set[str]:
    """Every field a row of `me-web` can carry: rows of every kind the area writes."""
    handler = _Rows()
    logger = logging.getLogger("papaia.audit")
    logger.addHandler(handler)
    level = logger.level
    logger.setLevel(logging.INFO)
    try:
        audit = AuditLog("papaia-me")
        audit.operation(
            operation="data_erase",
            effect="delete",
            result="denied",
            sub="p-1",
            role="caller",
            error_code="step_up_required",
            count=2,
        )
        audit.session_taken_over(actor="p-2", person="p-1")
        audit.exchange_rejected(
            sub="p-1", audience="flow", reason="two_audiences", correlation_id=None
        )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    assert len(handler.rows) == 3, "a row was refused by the schema"  # noqa: PLR2004
    return {key for row in handler.rows for key in row}


@pytest.mark.concept("ME-35-A4")
def test_the_operations_guide_names_purpose_fields_and_retention_of_the_access_log() -> None:
    guide = _text(OPERATIONS_GUIDE)
    section = guide.split("## Zugriffsprotokoll", 1)[1].split("\n## ", 1)[0]
    for part in ("**Zweck.**", "**Felder**", "**Empfohlene Aufbewahrungsfrist.**"):
        assert part in section, part
    assert "12 Monate" in section and "PAPAIA_AUDIT_RETENTION_MONTHS" in section
    block = _GUIDE_BLOCK.search(guide)
    assert block is not None
    assert _first_column(block.group(1)) == _written_fields()


@pytest.mark.concept("ME-37-A3")
def test_the_draft_record_of_processing_names_purpose_storage_and_log_fields() -> None:
    record = _text(DOCUMENT).split("## 5 Verarbeitung", 1)[1].split("\n## ", 1)[0]
    assert "Verzeichnis der Verarbeitungstätigkeiten" in record
    assert "**Zweck von `me-web`:** Bedienung." in record
    assert "**Keine eigene Speicherung**" in record
    assert "**Felder im Audit-Log von `me-web`:**" in record
    assert "betrieb-installation-upgrade-sicherung.md#zugriffsprotokoll" in record


# ─── review sheet ────────────────────────────────────────────────────────


def test_review_sheet_points_to_every_section() -> None:
    sheet = _text(REVIEW)
    targets = {t.partition("#")[2] for t in _LINK.findall(sheet) if "mein-bereich.md#" in t}
    expected = {
        _slug(t)
        for level, t in _HEADING.findall(_text(DOCUMENT))
        if level == "##" and re.sub(r"^\d+\s+", "", t) in SECTIONS
    }
    assert expected <= targets


def test_review_sheet_has_two_named_reviewers() -> None:
    sheet = _text(REVIEW)
    reviewers = re.findall(r"^### Prüfung (\d): (.+)$", sheet, re.MULTILINE)
    assert [n for n, _ in reviewers] == ["1", "2"]
    roles = {role for _, role in reviewers}
    assert roles == {"Betriebsrat", "Datenschutzbeauftragte Person"}
    for field in ("Name:", "Datum:", "Ergebnis:", "Unterschrift:"):
        assert sheet.count(field) >= 2, field
