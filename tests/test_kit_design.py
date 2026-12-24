"""Kit 0.4.0 in Mein Bereich: version stamp, kit macros and the design gate.

PLT-83 (A5: meta `papaia-kit` on every page), PLT-24-A2 (stamp equal to the
bill of materials), oberfl 3.6 and 3.7. The browser run of `pk-conform
--design` needs a running area and the kit's browser tool; this file checks
what it reads and decides without a browser: the version on every page, the
macros in the area's environment, the known-findings list and the gate that
reads the report.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import check_design
import design_serve
import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from papaia_kit import contract_dir
from test_shell_pages import ANNA_ROLES, tasks_app, write_catalog

from app import web
from conftest import World, sign_in
from standins.idp import PEOPLE

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.4.0"
STYLESHEET = f"/_kit/{VERSION}/css/papaia-kit.css"

# One address per page of ui/pages.yaml that the stand-ins can serve to Anna.
PAGES = [
    "/",
    "/m/flow/notifications",
    "/m/flow/deputies",
    "/m/assist/assistant",
    "/groups/platform",
    "/groups/flow",
    "/notifications",
    "/data",
    "/data/export",
    "/memory",
    "/memory/export",
    "/reminders",
    "/delegations",
    "/integrations",
    "/activity",
    "/search?q=e",
    "/help",
]


@pytest.fixture
def platform(world: World) -> Iterator[Path]:
    """The catalog of the reference system, Anna with her roles, Flow's task source."""
    PEOPLE["anna"].roles = ANNA_ROLES
    world.net.add("flow-tasks", tasks_app([]))
    world.net.down.add("data-tasks")
    try:
        yield write_catalog(world.config_dir)
    finally:
        PEOPLE["anna"].roles = ()


def lock_version() -> str:
    lock = tomllib.loads((ROOT / "kit.lock").read_text(encoding="utf-8"))
    version: str = lock["version"]
    return version


def stamp(html: str) -> tuple[str, str]:
    doc = BeautifulSoup(html, "html.parser")
    meta = doc.find("meta", attrs={"name": "papaia-kit"})
    sheets = [link["href"] for link in doc.find_all("link", rel="stylesheet")]
    assert meta is not None, "meta papaia-kit missing"
    assert sheets, "no stylesheet"
    return str(meta["content"]), str(sheets[0])


# -- version stamp ----------------------------------------------------------------------


def test_the_area_carries_kit_0_1_0() -> None:
    assert lock_version() == VERSION
    assert web.KIT_VERSION == VERSION
    assert web.KIT_CSS == STYLESHEET


@pytest.mark.parametrize("path", PAGES)
def test_every_page_carries_the_kit_version_and_stylesheet(
    client: TestClient, world: World, platform: Path, path: str
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get(path)
    assert r.status_code == 200, r.text
    assert stamp(r.text) == (VERSION, STYLESHEET)


def test_signed_out_page_carries_the_kit_version(client: TestClient, platform: Path) -> None:
    r = client.get("/_kit/signed-out")
    assert r.status_code == 200, r.text
    assert stamp(r.text) == (VERSION, STYLESHEET)


def test_error_page_carries_the_kit_version(
    client: TestClient, world: World, platform: Path
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/m/nowhere/nothing")
    assert r.status_code == 404
    assert stamp(r.text) == (VERSION, STYLESHEET)


# -- kit macros in the area's environment -----------------------------------------------


def test_environment_offers_the_kit_macros() -> None:
    assert "pk_ui" in web.env.globals
    assert "pk_text" in web.env.globals
    html = web.env.from_string(
        '{% import "pk/components.html" as pk with context %}'
        '{{ pk.button("Speichern", variant="primary", type="submit") }}'
    ).render(pk_lang="de", pk_csrf="t")
    button = BeautifulSoup(html, "html.parser").find("button")
    assert button is not None
    assert button.get("type") == "submit"
    assert "Speichern" in button.get_text()


def test_kit_macros_escape_values() -> None:
    html = web.env.from_string(
        '{% import "pk/components.html" as pk with context %}{{ pk.button(label) }}'
    ).render(pk_lang="de", label="<b>x</b>")
    assert "<b>" not in html
    assert "&lt;b&gt;" in html


def test_kit_symbols_point_at_the_served_sprite() -> None:
    html = web.env.from_string(
        '{% import "pk/components.html" as pk with context %}{{ pk.icon("check") }}'
    ).render(pk_lang="de")
    assert f"/_kit/{VERSION}/icons/sprite.svg#" in html


def test_own_templates_still_win_over_the_kit() -> None:
    # The area's own base.html is found before any kit template of that name.
    _, filename, _ = web.env.loader.get_source(web.env, "base.html")  # type: ignore[union-attr]
    assert filename is not None
    assert Path(filename).parent == web.TEMPLATES


# -- known design findings --------------------------------------------------------------


def known_file() -> list[check_design.KnownEntry]:
    return check_design.parse_known((ROOT / "ui" / "design-known.yaml").read_text("utf-8"))


def page_paths() -> set[str]:
    doc = yaml.safe_load((ROOT / "ui" / "pages.yaml").read_text(encoding="utf-8"))
    return {p["path"] for p in doc["pages"] if "path" in p}


def test_the_gate_knows_every_design_check_of_the_vendored_kit() -> None:
    """A finding of a check the gate does not know could not be listed as known (#80)."""
    rows = (contract_dir() / "design-review.md").read_text(encoding="utf-8").splitlines()
    table = {m[1] for row in rows if (m := re.match(r"\| `([a-z-]+)` \|", row))}
    assert table and set(check_design.CHECKS) == table


def test_design_known_list_is_well_formed() -> None:
    entries = known_file()
    paths = page_paths()
    for entry in entries:
        assert entry.page in paths, entry.page
        assert entry.check in check_design.CHECKS, entry.check
        # Only findings an issue of this repository removes may wait.
        assert re.fullmatch(r"Fidonis/papaia-me#[0-9]+", entry.ticket), entry.ticket


def listed(path: str) -> str | None:
    """The path of ui/pages.yaml that `path` is an address of (`{name}`: one segment)."""
    for template in sorted(page_paths()):
        entry = check_design.KnownEntry(
            "font", template, "Fidonis/papaia-me#1", "a page of the list"
        )
        if entry.matches("font", path):
            return template
    return None


def test_design_pages_are_pages_of_the_list() -> None:
    pages = check_design.DESIGN_PAGES + check_design.DIALOG_PAGES
    assert all(listed(p) for p in pages), pages
    assert "/" in check_design.DESIGN_PAGES
    assert any(p.startswith("/groups/") or p.startswith("/m/") for p in check_design.DESIGN_PAGES)


def test_design_pages_cover_the_lists_with_data_and_their_dialogs() -> None:
    """Memory, reminders, connections and delegations with data, and the delete,
    call-off and revoke dialogs (ME-R11): the pages the design run reviews."""
    assert {"/memory", "/reminders", "/integrations", "/delegations"} <= set(
        check_design.DESIGN_PAGES
    )
    assert {listed(p) for p in check_design.DIALOG_PAGES} == {
        "/memory/{entry_id}/delete",
        "/reminders/{reminder_id}/cancel",
        "/delegations/{module}/{delegation}/{purpose}/revoke",
        "/integrations/connections/{account}/{service}/end",
    }


GOOD = """\
# comment
- check: measure
  page: /
  ticket: Fidonis/papaia-me#28
  reason: the overview text runs wider than the measure until the rebuild
"""


def test_parse_known_reads_the_form() -> None:
    (entry,) = check_design.parse_known(GOOD)
    assert entry == check_design.KnownEntry(
        check="measure",
        page="/",
        ticket="Fidonis/papaia-me#28",
        reason="the overview text runs wider than the measure until the rebuild",
    )
    assert check_design.parse_known("# nothing\n") == []


@pytest.mark.parametrize(
    "text",
    [
        GOOD.replace("check: measure", "rule: measure"),  # unknown field
        GOOD.replace("  ticket: Fidonis/papaia-me#28\n", ""),  # missing field
        GOOD + "  ticket: Fidonis/papaia-me#29\n",  # field twice
        GOOD.replace("page: /", "page: overview"),  # page form
        GOOD.replace("ticket: Fidonis/papaia-me#28", "ticket: soon"),  # ticket form
        GOOD.replace("ticket: Fidonis/papaia-me#28", "ticket: ABC-028"),  # not an issue
        GOOD.replace("check: measure", "check: Measure!"),  # check form
        GOOD.replace("reason: the overview", "reason: short").split("text")[0] + "\n",
        GOOD + GOOD.replace("# comment\n", ""),  # duplicate check and page
        "  check: measure\n",  # no leading entry
        GOOD.replace("check: measure", "check: [measure]"),  # flow value
        GOOD.replace("page: /", 'page: "/\\x"'),  # escape in quotes
        "x" * (check_design.MAX_FILE + 1),  # too large
    ],
)
def test_parse_known_rejects_malformed_lists(text: str) -> None:
    with pytest.raises(check_design.KnownListError) as err:
        check_design.parse_known(text)
    assert "papaia-me#28" not in str(err.value) or "ticket" in str(err.value)


def test_parse_known_accepts_issue_references() -> None:
    (entry,) = check_design.parse_known(GOOD.replace("#28", "#31"))
    assert entry.ticket == "Fidonis/papaia-me#31"


# -- gate over the pk-conform report ----------------------------------------------------


def report(
    findings: dict[tuple[str, str, str], list[str]] | None = None,
    *,
    a11y_ok: bool = True,
    status: str | None = None,
) -> dict[str, Any]:
    pages = []
    for page in ("/", "/groups/platform"):
        for theme in ("light", "dark"):
            for viewport in ("desktop", "mobile"):
                checks = (findings or {}).get((page, theme, viewport), [])
                pages.append(
                    {
                        "page": page,
                        "theme": theme,
                        "viewport": viewport,
                        "findings": [{"check": c, "message": f"{c} off"} for c in checks],
                    }
                )
    failed = any((findings or {}).values()) or not a11y_ok
    return {
        "format": "papaia.pk-design/1",
        "status": status or ("fail" if failed else "pass"),
        "pages": pages,
        "a11y": {
            "ok": a11y_ok,
            "blocking": [] if a11y_ok else [{"id": "color-contrast", "page": "/"}],
            "unlisted": [],
            "listed": [],
            "reportOnly": [],
            "stale": [],
        },
    }


KNOWN = check_design.parse_known(GOOD)


def test_gate_passes_a_clean_report() -> None:
    result = check_design.evaluate(report(), [])
    assert result.ok
    assert result.unlisted == [] and result.stale == [] and result.listed == []


def test_gate_accepts_listed_findings_in_any_theme_and_width() -> None:
    result = check_design.evaluate(
        report({("/", "light", "desktop"): ["measure"], ("/", "dark", "mobile"): ["measure"]}),
        KNOWN,
    )
    assert result.ok
    assert len(result.listed) == 2


def test_gate_fails_unlisted_findings() -> None:
    result = check_design.evaluate(
        report({("/groups/platform", "dark", "mobile"): ["font"]}), KNOWN
    )
    assert not result.ok
    assert [(f.page, f.theme, f.viewport, f.check) for f in result.unlisted] == [
        ("/groups/platform", "dark", "mobile", "font")
    ]
    # The listed entry for / matched nothing: it is stale as well.
    assert result.stale == KNOWN


def test_gate_fails_stale_entries() -> None:
    result = check_design.evaluate(report(), KNOWN)
    assert not result.ok
    assert result.stale == KNOWN


def test_gate_fails_a11y_findings_of_the_report() -> None:
    result = check_design.evaluate(report(a11y_ok=False), [])
    assert not result.ok
    assert result.a11y_failed


def test_gate_matches_templated_page_paths() -> None:
    known = check_design.parse_known(
        GOOD.replace("page: /", 'page: "/m/{module}/{group}"').replace("#28", "#29")
    )
    doc = report()
    doc["pages"].append(
        {
            "page": "/m/flow/notifications",
            "theme": "light",
            "viewport": "desktop",
            "findings": [{"check": "measure", "message": "wide"}],
        }
    )
    result = check_design.evaluate(doc, known)
    assert result.ok, result
    # A template matches one path segment per placeholder, no more.
    doc["pages"][-1]["page"] = "/m/flow/notifications/items/1/edit"
    assert not check_design.evaluate(doc, known).ok


@pytest.mark.parametrize(
    "doc",
    [
        {},
        {"format": "papaia.pk-design/2", "status": "pass", "pages": [], "a11y": {"ok": True}},
        {"format": "papaia.pk-design/1", "status": "pass", "pages": "x", "a11y": {"ok": True}},
        {"format": "papaia.pk-design/1", "status": "pass", "pages": [], "a11y": {}},
        {
            "format": "papaia.pk-design/1",
            "status": "pass",
            "pages": [{"page": "/", "theme": "light", "viewport": "desktop", "findings": [1]}],
            "a11y": {"ok": True},
        },
    ],
)
def test_gate_rejects_malformed_reports(doc: dict[str, Any]) -> None:
    with pytest.raises(check_design.ReportError):
        check_design.evaluate(doc, [])


def test_gate_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    known = tmp_path / "design-known.yaml"
    known.write_text(GOOD, encoding="utf-8")
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report({("/", "light", "desktop"): ["measure"]})), "utf-8")
    assert check_design.main(["--report", str(path), "--known", str(known)]) == 0
    path.write_text(json.dumps(report({("/", "light", "desktop"): ["font"]})), "utf-8")
    assert check_design.main(["--report", str(path), "--known", str(known)]) == 1
    err = capsys.readouterr().err
    assert "font" in err and "stale" in err
    path.write_text("{", encoding="utf-8")
    assert check_design.main(["--report", str(path), "--known", str(known)]) == 2
    assert check_design.main(["--report", str(tmp_path / "missing"), "--known", str(known)]) == 2


# -- the area for the browser run -------------------------------------------------------


def test_design_serve_signs_anna_in_and_writes_a_storage_state(tmp_path: Path) -> None:
    try:
        app, world = design_serve.build(tmp_path, 65460)
        assert world.settings.public_url == "http://127.0.0.1:65460"
        assert not world.settings.secure_cookies
        with TestClient(app, base_url="http://127.0.0.1:65460", follow_redirects=False) as c:
            sign_in(c, world.idp, "anna")
            state = design_serve.storage_state(c.cookies)
            r = c.get("/")
            assert r.status_code == 200
            assert stamp(r.text) == (VERSION, STYLESHEET)
            assert r.status_code == 200 and "Flow" in r.text
    finally:
        PEOPLE["anna"].roles = ()
    assert state["origins"] == []
    assert state["cookies"], "no session cookie"
    for cookie in state["cookies"]:
        assert cookie["domain"] == "127.0.0.1"
        assert cookie["httpOnly"] is True and cookie["secure"] is False


@pytest.mark.parametrize("port", [0, 80, 1023, 65536])
def test_design_serve_takes_unprivileged_ports_only(tmp_path: Path, port: int) -> None:
    with pytest.raises(ValueError, match="port"):
        design_serve.build(tmp_path, port)


def test_design_serve_shows_a_drawn_logo_and_demo_data(tmp_path: Path) -> None:
    """The screenshots and the design run see realistic pages, not empty stand-ins.

    The stand-in logo of the tests was one filled 8 px square, drawn as a black block
    in every screenshot; the data page showed nothing but zero counts.
    """
    try:
        app, world = design_serve.build(tmp_path, 65461)
        logo = (world.config_dir / "platform" / "brand-logo").read_text(encoding="utf-8")
        assert 'viewBox="0 0 32 32"' in logo
        assert "<path" in logo and len(set(re.findall(r'fill="(#[0-9a-f]{6})"', logo))) >= 2
        with TestClient(app, base_url="http://127.0.0.1:65461", follow_redirects=False) as c:
            sign_in(c, world.idp, "anna")
            assert (
                c.get(f"/_kit/brand/logo?v={hashlib.sha256(logo.encode()).hexdigest()}").status_code
                == 200
            )
            doc = BeautifulSoup(c.get("/data").text, "html.parser")
            counts = [
                td.get_text(strip=True)
                for td in doc.select("table[data-me-categories] tbody td.pk-num")
            ]
            assert counts and any(n != "0" for n in counts)
            # "In meinem Namen" shows the services of a connected system (ME-14-A4).
            page = c.get("/delegations").text
            assert "Postfach-Import" in page
            assert "Flow handelt nicht in Ihrem Namen." in page
    finally:
        PEOPLE["anna"].roles = ()


def _signed_in(app: Any, world: World, port: int) -> TestClient:
    client = TestClient(app, base_url=f"http://127.0.0.1:{port}", follow_redirects=False)
    client.__enter__()
    sign_in(client, world.idp, "anna")
    return client


def test_design_serve_shows_memory_reminders_connections_and_delegations_with_data(
    tmp_path: Path,
) -> None:
    """Every list of ME-03..06, ME-12, ME-14 and ME-48 has entries in the design run,
    and every dialog address of check_design.DESIGN_PAGES opens its dialog."""
    try:
        app, world = design_serve.build(tmp_path, 65462)
        c = _signed_in(app, world, 65462)
        try:
            known = BeautifulSoup(c.get("/memory").text, "html.parser")
            assert len(known.select("main [data-line]")) >= 3  # noqa: PLR2004
            memory = BeautifulSoup(c.get("/memory/assistant").text, "html.parser")
            assert len(memory.select("main [data-entry]")) >= 3  # noqa: PLR2004
            reminders = BeautifulSoup(c.get("/reminders").text, "html.parser")
            assert len(reminders.select("main [data-reminder]")) >= 3  # noqa: PLR2004
            integrations = BeautifulSoup(c.get("/integrations").text, "html.parser")
            found = integrations.select("main ul.pk-list > li[data-me-connection]")
            assert len(found) >= 2  # noqa: PLR2004
            assert all("Verbunden" in row.get_text() for row in found)
            # The linked accounts of the registry with their modules and uses (ME-13).
            linked = BeautifulSoup(c.get("/integrations/connections").text, "html.parser")
            assert len(linked.select("main [data-me-account-module]")) >= 2  # noqa: PLR2004
            assert len(linked.select("main [data-me-use]")) >= 2  # noqa: PLR2004
            delegations = c.get("/delegations").text
            assert "nicht erreichbar" not in delegations
            doc = BeautifulSoup(delegations, "html.parser")
            revokes = {str(a["href"]) for a in doc.select("main a[href$='/revoke']")}
            assert {r.split("/")[2] for r in revokes} == {"flow", "papaia-assist"}
            for path in check_design.DIALOG_PAGES:
                r = c.get(path)
                assert r.status_code == 200, path
                page = BeautifulSoup(r.text, "html.parser")
                # The dialog of pattern 4 or 5: "Abbrechen" has the focus, the action follows.
                cancel = page.select_one("main button[autofocus]")
                assert cancel is not None and cancel.get_text(strip=True) == "Abbrechen", path
                assert len(page.select("main button[type=submit]")) >= 2, path  # noqa: PLR2004
            # The overview names every module as its tile does and has no self tile.
            home = BeautifulSoup(c.get("/").text, "html.parser")
            names = [n.get_text(" ", strip=True) for n in home.select(".pk-tile-name")]
            assert "Mein Bereich" not in names
            assert "Öffnet" not in home.get_text()
            assert "keine Beschreibung" not in home.get_text()
        finally:
            c.__exit__(None, None, None)
    finally:
        PEOPLE["anna"].roles = ()
