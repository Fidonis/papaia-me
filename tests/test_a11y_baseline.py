"""Accessibility baseline and small screens (MF-44; ME-42, PLT-75 with PLT-61-A1...A11).

What runs here, against stand-ins and without a browser:

- the structure of every page type of the area (PLT-61-A4, server part of ME-42-A1);
- a keyboard walkthrough of the leitweg of `ui/pages.yaml` and of the steps of
  UXA-W3 that Mein Bereich serves today, through the tab order of the parsed
  page (PLT-61-A2, ME-42-A2, ME-42-A5);
- where the focus lands after saving and after an error (ME-42-A2);
- messages, forms, focus outline, motion and layout rules that the markup and
  the kit's stylesheet decide (PLT-61-A3, A6, A7, A9, A10, A11; ME-42-A3);
- the list of known violations `ui/a11y-known.yaml` (PLT-61-A1).

The browser audit with axe and the reflow at 320 px and 200 % zoom run with the
kit's `pk-audit` and `pk-conform`; the pull request lists the commands.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit import tokens_dir, ui_dist_dir
from papaia_kit.ui.tokens import check_contrast, load_pairs, load_tokens

from app.shell import own_module
from conftest import PUBLIC_URL, World, csrf, sign_in
from standins.idp import PEOPLE

ROOT = Path(__file__).resolve().parent.parent
INSTALLATION = "Fidonis AI Plattform"
KIT_CSS = ui_dist_dir() / "css" / "papaia-kit.css"
KNOWN = ROOT / "ui" / "a11y-known.yaml"

# One page per page type of ME-42-A1 that exists in this release; "Verbindungen"
# arrives with the connections pages and joins this list there.
PAGE_TYPES = {
    "overview": "/",
    "group": "/m/flow/notifications",
    "list": "/m/flow/deputies",
    "edit": "/m/assist/assistant",
    "platform": "/groups/platform",
    "module": "/groups/flow",
    "confirmation": "/data/export",
    "memory_confirmation": "/memory/export",
    "my_data": "/data",
    "search": "/search?q=e",
    "search_empty": "/search",
    "help": "/help",
    "unreachable_module": "/m/docs/inbox",
}


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


# ---------------------------------------------------------------------------
# Structure (PLT-61-A4)
# ---------------------------------------------------------------------------


def name_of(doc: BeautifulSoup, el: Tag) -> str:
    """The accessible name as far as markup decides it."""
    if el.get("aria-label"):
        return str(el["aria-label"]).strip()
    if el.get("aria-labelledby"):
        parts = [doc.find(id=i) for i in str(el["aria-labelledby"]).split()]
        return " ".join(p.get_text(" ", strip=True) for p in parts if p is not None)
    if el.name in ("input", "select", "textarea") and el.get("id"):
        label = doc.find("label", attrs={"for": el["id"]})
        if label is not None:
            return label.get_text(" ", strip=True)
    if el.name in ("input", "select", "textarea"):
        parent = el.find_parent("label")
        return parent.get_text(" ", strip=True) if parent is not None else ""
    return el.get_text(" ", strip=True)


def structure_problems(html: str, lang: str, page_title: str | None = None) -> list[str]:
    doc = soup(html)
    problems: list[str] = []
    root = doc.find("html")
    if root is None or root.get("lang") != lang:
        problems.append(f"lang is not {lang}")
    order = tab_order(doc)
    if not order or "pk-skip" not in (order[0].get("class") or []):
        problems.append("first focusable element is not the skip link")
    elif doc.find(id=str(order[0]["href"]).lstrip("#")) is not doc.find("main"):
        problems.append("skip link does not point at main")
    if len(doc.find_all("main")) != 1:
        problems.append("not exactly one main")
    for nav in doc.find_all("nav"):
        if not name_of(doc, nav) or not (nav.get("aria-label") or nav.get("aria-labelledby")):
            problems.append("nav without a name")
    h1 = doc.find_all("h1")
    if len(h1) != 1:
        problems.append(f"{len(h1)} h1")
    level = 1
    for h in doc.find_all(re.compile(r"^h[1-6]$")):
        new = int(h.name[1])
        if new > level + 1:
            problems.append(f"heading level skipped before {h.name}: {h.get_text(strip=True)}")
        level = new
    module = own_module()["title"][lang]
    title = doc.find("title").get_text(strip=True) if doc.find("title") else ""
    heading = page_title if page_title is not None else (h1[0].get_text(strip=True) if h1 else "")
    if title != f"{heading} – {module} – {INSTALLATION}":
        problems.append(f"title {title!r} is not '<page> – {module} – <installation>'")
    return problems


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    world.flow.items[(PEOPLE["anna"].sub, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": "2026-12-01"},
        }
    ]
    return client


@pytest.mark.concept("3.4")
@pytest.mark.parametrize("kind", sorted(PAGE_TYPES))
def test_every_page_type_has_the_baseline_structure(anna: TestClient, kind: str) -> None:
    r = anna.get(PAGE_TYPES[kind])
    assert r.status_code == 200, kind
    assert structure_problems(r.text, "de") == [], kind


@pytest.mark.concept("3.4")
def test_english_pages_carry_the_language_of_the_person(anna: TestClient) -> None:
    r = anna.post(
        "/_kit/language",
        data={"pk_csrf": csrf(anna), "language": "en"},
        headers={"referer": f"{PUBLIC_URL}/"},
    )
    assert r.status_code == 303
    for path in ("/", "/m/flow/notifications", "/data"):
        assert structure_problems(anna.get(path).text, "en") == [], path


@pytest.mark.concept("3.4")
def test_error_states_have_the_baseline_structure(anna: TestClient) -> None:
    r = anna.get("/m/flow/does-not-exist")
    assert r.status_code == 404
    assert structure_problems(r.text, "de") == []
    token = csrf(anna, "/m/assist/assistant")
    r = anna.post(
        "/m/assist/assistant",
        data={"csrf_token": token, "_action": "save", "assistant.name": "R2D2"},
    )
    assert r.status_code == 422
    assert structure_problems(r.text, "de") == []


@pytest.mark.concept("3.4")
def test_pages_without_a_session_name_the_area_in_their_title(client: TestClient) -> None:
    r = client.get("/_kit/signed-out")
    assert structure_problems(r.text, "de") == []
    r = client.get("/auth/callback", params={"state": "x"})
    assert structure_problems(r.text, "de") == []


# ---------------------------------------------------------------------------
# Keyboard (PLT-61-A2, ME-42-A2, ME-42-A5)
# ---------------------------------------------------------------------------

_CONTROLS = {"a", "button", "input", "select", "textarea", "summary"}


def _hidden(el: Tag) -> bool:
    for parent in [el, *el.parents]:
        if parent.has_attr("hidden") or parent.get("aria-hidden") == "true":
            return True
        if parent is not el and parent.name == "details" and not parent.has_attr("open"):
            own_summary = parent.find("summary", recursive=False)
            if el is not own_summary:
                return True
    return False


def _disabled(el: Tag) -> bool:
    if el.has_attr("disabled"):
        return True
    for fs in el.find_parents("fieldset"):
        if fs.has_attr("disabled"):
            first_legend = fs.find("legend", recursive=False)
            if first_legend is None or el not in first_legend.descendants:
                return True
    return False


def focusable(el: Tag) -> bool:
    """Reached with Tab: a native control or tabindex 0, not hidden or disabled."""
    if el.get("tabindex") is not None:
        if int(str(el["tabindex"])) < 0:
            return False
    elif el.name not in _CONTROLS:
        return False
    if el.name == "a" and not el.get("href"):
        return False
    if el.name == "input" and el.get("type") == "hidden":
        return False
    if el.name == "summary" and (el.parent is None or el.parent.name != "details"):
        return False
    return not _hidden(el) and not _disabled(el)


def tab_order(doc: BeautifulSoup) -> list[Tag]:
    """The sequence of Tab: document order (no positive tabindex is allowed)."""
    return [el for el in doc.find_all(True) if focusable(el)]


class Keyboard:
    """A person with a keyboard only: Tab, Enter, Space and typing, nothing else.

    Pages are the area's real answers; Enter on a link follows it, Enter on a
    button sends its form with the values a browser would send, Space toggles a
    check box or opens and closes a `details` menu. After a page load the focus is where the page
    puts it (`autofocus`), else at the start of the document.
    """

    def __init__(self, client: TestClient, path: str) -> None:
        self.client = client
        self.presses = 0
        self._load(client.get(path))

    # -- state ------------------------------------------------------------------
    def _load(self, response: Any) -> None:
        while response.status_code in (302, 303):
            location = response.headers["location"]
            parts = urlsplit(location)
            if parts.netloc and f"{parts.scheme}://{parts.netloc}" != PUBLIC_URL:
                break
            response = self.client.get(parts.path + (f"?{parts.query}" if parts.query else ""))
        self.response = response
        self.url = str(response.url)
        self.doc = (
            soup(response.text) if "html" in response.headers.get("content-type", "") else None
        )
        focused = self.doc.find(attrs={"autofocus": True}) if self.doc is not None else None
        self.focus: Tag | None = focused if isinstance(focused, Tag) else None

    @property
    def page(self) -> BeautifulSoup:
        assert self.doc is not None, f"no page at {self.url}"
        return self.doc

    def _position(self) -> int:
        """Index in the tab order of the first element after the focus."""
        if self.focus is None:
            return 0
        everything = self.page.find_all(True)
        at = everything.index(self.focus)
        order = tab_order(self.page)
        later = [i for i, el in enumerate(order) if everything.index(el) > at]
        if self.focus in order:
            return order.index(self.focus) + 1
        return later[0] if later else len(order)

    # -- keys -------------------------------------------------------------------
    def tab_to(self, match: Callable[[Tag], bool], limit: int = 300) -> Tag:
        """Press Tab until `match` holds for the focused element."""
        order = tab_order(self.page)
        start = self._position()
        for step, el in enumerate(order[start:], 1):
            if step > limit:
                break
            if match(el):
                self.presses += step
                self.focus = el
                return el
        raise AssertionError(f"not reachable with Tab on {self.url}")

    def tab_to_named(self, name: str) -> Tag:
        return self.tab_to(lambda el: name_of(self.page, el) == name)

    def type(self, text: str) -> None:
        assert self.focus is not None and self.focus.name in ("input", "textarea")
        self.focus["value"] = text

    def space(self) -> None:
        el = self.focus
        assert el is not None
        if el.name == "input" and el.get("type") == "checkbox":
            if el.has_attr("checked"):
                del el["checked"]
            else:
                el["checked"] = ""
            return
        self.enter()

    def enter(self) -> None:
        el = self.focus
        assert el is not None
        if el.name == "summary":
            details = el.parent
            if details.has_attr("open"):
                del details["open"]
            else:
                details["open"] = ""
            return
        if el.name == "a":
            href = str(el["href"])
            if href.startswith("#"):
                target = self.page.find(id=href[1:])
                assert target is not None, href
                self.focus = target
                return
            self._load(self.client.get(href))
            return
        if el.name in ("button", "input"):
            form = el.find_parent("form")
            assert form is not None, "a button outside a form does nothing without script"
            self._submit(form, el)
            return
        raise AssertionError(f"Enter on <{el.name}> does nothing")

    def _submit(self, form: Tag, button: Tag) -> None:
        data: dict[str, list[str]] = {}
        for el in form.find_all(["input", "select", "textarea"]):
            name = el.get("name")
            if not name or _disabled(el):
                continue
            kind = el.get("type", "text")
            if kind in ("submit", "button", "reset"):
                continue
            if kind in ("checkbox", "radio") and not el.has_attr("checked"):
                continue
            if el.name == "select":
                chosen = el.find("option", selected=True) or el.find("option")
                value = chosen.get("value", "") if chosen is not None else ""
            elif kind in ("checkbox", "radio"):
                value = el.get("value", "on")
            else:
                value = el.get("value", "")
            data.setdefault(str(name), []).append(str(value))
        if button.get("name"):
            data.setdefault(str(button["name"]), []).append(str(button.get("value", "")))
        action = str(form.get("action") or urlsplit(self.url).path)
        headers = {"referer": self.url}
        if str(form.get("method", "get")).lower() == "post":
            self._load(self.client.post(action, data=data, headers=headers))
        else:
            self._load(self.client.get(action, params=data, headers=headers))

    # -- what the person perceives ----------------------------------------------
    def path(self) -> str:
        return urlsplit(self.url).path


def message_in_focus(kb: Keyboard) -> Tag:
    focus = kb.focus
    assert focus is not None, f"no focus set on {kb.url}"
    assert focus.get("role") in ("status", "alert"), focus
    assert focus.get("tabindex") == "-1"
    return focus


@pytest.mark.concept("3.4")
def test_tab_order_reaches_every_control_once_and_has_no_positive_tabindex(
    anna: TestClient,
) -> None:
    for path in PAGE_TYPES.values():
        doc = soup(anna.get(path).text)
        assert not [el for el in doc.find_all(attrs={"tabindex": True}) if int(el["tabindex"]) > 0]
        order = tab_order(doc)
        assert len(order) == len({id(el) for el in order}), path
        for el in order:
            assert name_of(doc, el), f"{path}: control without name {el}"


@pytest.mark.concept("3.4")
def test_skip_link_moves_the_focus_into_main(anna: TestClient) -> None:
    kb = Keyboard(anna, "/m/flow/notifications")
    kb.tab_to(lambda el: "pk-skip" in (el.get("class") or []))
    assert kb.presses == 1
    kb.enter()
    assert kb.focus is kb.page.find("main")
    first = kb.tab_to(lambda el: True)
    assert first.find_parent("main") is not None


@pytest.mark.concept("3.4")
def test_leitweg_export_my_data_with_the_keyboard(anna: TestClient) -> None:
    kb = Keyboard(anna, "/")
    kb.tab_to_named("Meine Daten")
    kb.enter()
    assert kb.path() == "/data"
    kb.tab_to_named("Alle Daten exportieren")
    kb.enter()
    assert kb.path() == "/data/export"
    kb.tab_to_named("Export erstellen")
    kb.enter()
    assert kb.response.status_code == 200
    assert kb.response.headers["content-type"] == "application/zip"


@pytest.mark.concept("3.4")
def test_leitweg_find_a_setting_with_the_keyboard(anna: TestClient) -> None:
    kb = Keyboard(anna, "/")
    kb.tab_to_named("Suchen")
    kb.enter()
    assert kb.path() == "/search"
    kb.tab_to(lambda el: el.name == "input" and el.get("type") == "search")
    kb.type("Ruhezeiten")
    kb.tab_to(lambda el: el.name == "button" and name_of(kb.page, el) == "Suchen")
    kb.enter()
    assert kb.path() == "/search"
    kb.tab_to_named("Ruhezeiten einhalten")
    kb.enter()
    assert kb.path() == "/m/flow/notifications"
    assert kb.page.find(id="notifications--quiet_hours") is not None


@pytest.mark.concept("3.4")
def test_leitweg_change_language_with_the_keyboard(anna: TestClient) -> None:
    kb = Keyboard(anna, "/m/flow/notifications")
    kb.tab_to_named("Kontomenü für Anna Beispiel")
    kb.enter()
    kb.tab_to_named("Sprache")
    kb.space()
    kb.tab_to_named("English")
    kb.enter()
    assert kb.path() == "/m/flow/notifications"
    assert kb.page.find("html").get("lang") == "en"


@pytest.mark.concept("3.4")
def test_w3_steps_of_the_area_with_the_keyboard(anna: TestClient, world: World) -> None:
    """UXA-W3 in Mein Bereich as far as this release serves it: open the
    assistant's settings, change them, save, then export the memory."""
    kb = Keyboard(anna, "/")
    kb.tab_to_named("Assistant: Ihr Assistant")
    kb.enter()
    assert kb.path() == "/m/assist/assistant"
    kb.tab_to_named("Name von Assistant")
    kb.type("Robo")
    kb.tab_to(lambda el: el.name == "button" and el.get("value") == "save")
    kb.enter()
    assert kb.path() == "/m/assist/assistant"
    assert message_in_focus(kb).get_text(" ", strip=True).startswith("Gespeichert.")
    assert world.assist.get(PEOPLE["anna"].sub, "assistant")["name"] == "Robo"

    kb = Keyboard(anna, "/data")
    kb.tab_to_named("Gedächtnis exportieren")
    kb.enter()
    assert kb.path() == "/memory/export"
    kb.tab_to_named("Export erstellen")
    kb.enter()
    assert kb.response.status_code == 200


@pytest.mark.concept("3.4")
def test_after_an_error_the_focus_is_on_the_error_summary(anna: TestClient) -> None:
    kb = Keyboard(anna, "/m/assist/assistant")
    kb.tab_to_named("Name von Assistant")
    kb.type("R2D2")
    kb.tab_to(lambda el: el.name == "button" and el.get("value") == "save")
    kb.enter()
    assert kb.response.status_code == 422
    summary = message_in_focus(kb)
    assert summary.get("role") == "alert"
    link = summary.find("a")
    kb.focus = link
    kb.enter()
    assert kb.focus is kb.page.find(id="assistant--name")


@pytest.mark.concept("3.4")
def test_channel_order_changes_with_buttons_and_the_keyboard(
    anna: TestClient, world: World
) -> None:
    kb = Keyboard(anna, "/m/flow/notifications")
    kb.tab_to_named("Gespräch mit Assistant")
    kb.space()
    kb.tab_to_named("Gespräch mit Assistant nach oben")
    kb.enter()
    message_in_focus(kb)
    labels = [lab.get_text(strip=True) for lab in kb.page.select("fieldset ul.pk-list li label")]
    assert labels[:2] == ["Gespräch mit Assistant", "E-Mail"]
    kb.tab_to(lambda el: el.name == "button" and el.get("value") == "save")
    kb.enter()
    message_in_focus(kb)
    assert world.flow.get(PEOPLE["anna"].sub, "notifications")["channels"] == ["chat", "mail"]


@pytest.mark.concept("3.4")
def test_the_account_menu_closes_and_keeps_the_focus_on_its_summary(anna: TestClient) -> None:
    kb = Keyboard(anna, "/")
    summary = kb.tab_to_named("Kontomenü für Anna Beispiel")
    kb.enter()
    assert kb.tab_to_named("Hilfe")
    kb.focus = summary
    kb.enter()
    assert kb.focus is summary
    assert not summary.parent.has_attr("open")
    with pytest.raises(AssertionError):
        kb.tab_to_named("Hilfe")


# ---------------------------------------------------------------------------
# Messages and forms (PLT-61-A9, A10)
# ---------------------------------------------------------------------------


@pytest.mark.concept("3.4")
def test_messages_use_status_or_alert_and_never_go_away_by_themselves(
    anna: TestClient,
) -> None:
    token = csrf(anna, "/m/flow/notifications")
    r = anna.post(
        "/m/flow/notifications",
        data={"csrf_token": token, "_action": "move:channels:chat:up"},
    )
    doc = soup(r.text)
    notice = doc.find(attrs={"autofocus": True})
    assert notice.get("role") == "status"
    kit_classes = set(re.findall(r"\.(pk-[a-z0-9-]+)", KIT_CSS.read_text(encoding="utf-8")))
    for el in notice.find_all(True):
        assert set(el.get("class") or []) <= kit_classes, el.get("class")
    for page in (r.text, anna.get("/m/flow/notifications").text):
        doc = soup(page)
        assert not doc.find("meta", attrs={"http-equiv": re.compile("refresh", re.I)})
        assert not doc.find_all(attrs={"data-pk-timeout": True})


@pytest.mark.concept("3.4")
def test_an_error_notice_is_an_alert(anna: TestClient, world: World) -> None:
    world.net.down.add("flow-api")
    token = csrf(anna, "/m/assist/assistant")
    r = anna.post(
        "/m/flow/notifications",
        data={"csrf_token": token, "_action": "save", "notifications.digest": "off"},
    )
    focus = soup(r.text).find(attrs={"autofocus": True})
    assert focus is not None and focus.get("role") == "alert"
    assert "Abläufe ist gerade nicht erreichbar." in focus.get_text(" ", strip=True)


@pytest.mark.concept("3.4")
def test_required_fields_say_so_in_their_name_and_attributes(anna: TestClient) -> None:
    doc = soup(anna.get("/m/flow/deputies").text)
    create = doc.find("form", action="/m/flow/deputies/items")
    person = create.find("fieldset", id="deputies--delegate")
    assert person.find("legend").get_text(strip=True).endswith("(Pflicht)")
    query = person.find("input", attrs={"type": "search"})
    assert query.get("aria-required") == "true"


@pytest.mark.concept("3.4")
def test_only_kit_classes_style_the_content(anna: TestClient) -> None:
    """The layout at 320 px and 200 % comes from the kit's stylesheet alone: no
    class the kit does not define, no inline style, no fixed sizes."""
    css = KIT_CSS.read_text(encoding="utf-8")
    kit_classes = set(re.findall(r"\.(pk-[a-z0-9-]+)", css))
    for path in PAGE_TYPES.values():
        doc = soup(anna.get(path).text)
        meta = doc.find("meta", attrs={"name": "viewport"})
        assert meta is not None and meta["content"] == "width=device-width, initial-scale=1"
        assert not doc.find_all(attrs={"style": True}), path
        assert not doc.find_all("style"), path
        main = doc.find("main")
        for el in main.find_all(True):
            assert set(el.get("class") or []) <= kit_classes, f"{path}: {el.get('class')}"
            if el.name not in ("svg", "img"):
                assert not el.get("width") and not el.get("height"), path
        for table in main.find_all("table"):
            assert table.find_parent(class_="pk-table-scroll") is not None, path


# ---------------------------------------------------------------------------
# Focus outline, motion and reflow in the kit's stylesheet (PLT-61-A3, A6, A11)
# ---------------------------------------------------------------------------


def _rules(css: str, selector: str) -> list[str]:
    return [
        body
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [s.strip() for s in head.split(",")]
    ]


@pytest.mark.concept("3.4")
def test_focus_outline_is_at_least_two_pixels_with_three_to_one_contrast() -> None:
    css = KIT_CSS.read_text(encoding="utf-8")
    (rule,) = _rules(css, ".pk-body :focus-visible")
    assert "outline: var(--pk-focus-ring)" in rule
    rings = re.findall(
        r"--pk-focus-ring:\s*(\d+(?:\.\d+)?)px solid var\(--pk-color-([a-z-]+)\)", css
    )
    assert rings and all(float(width) >= 2 for width, _ in rings)
    colours = {colour for _, colour in rings}
    tokens = load_tokens(tokens_dir() / "papaia.tokens.json")
    pairs = load_pairs(tokens_dir() / "contrast-pairs.yaml")
    results = check_contrast(tokens, pairs)
    focus = [r for r in results if "focus ring" in str(r)]
    assert focus and all(r.ok for r in focus)
    assert all(colour in str(focus) for colour in colours)


@pytest.mark.concept("3.4")
def test_no_outline_is_removed_on_an_interactive_element() -> None:
    css = KIT_CSS.read_text(encoding="utf-8")
    for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if re.search(r"outline:\s*(none|0)\b", body):
            if head.strip() == "#pk-main:focus":
                # The skip target `main`, focused by script or the skip link and never a control.
                continue
            if head.strip() == "[data-pk-welcome-target]:focus:not(:focus-visible)":
                # Kit 0.2.1: the block of a welcome step (tabindex="-1"), focused by script and
                # never a control; it keeps the ring on keyboard focus (:focus-visible).
                assert _rules(css, "[data-pk-welcome-target]:focus-visible")
                continue
            # Kit 0.2.0: a card or tile link draws its ring on `::after`, around the
            # whole card; the ring moves, it is not removed.
            for selector in (s.strip() for s in head.split(",")):
                moved = _rules(css, f"{selector}::after")
                assert any("outline: var(--pk-focus-ring)" in rule for rule in moved), selector


@pytest.mark.concept("3.4")
def test_reduced_motion_shortens_every_transition() -> None:
    css = KIT_CSS.read_text(encoding="utf-8")
    block = css[css.index("@media (prefers-reduced-motion: reduce)") :][:400]
    assert "transition-duration: 0.01s !important" in block
    assert "animation-duration: 0.01s !important" in block


@pytest.mark.concept("3.4")
def test_navigation_becomes_a_drawer_on_small_screens_without_script() -> None:
    css = KIT_CSS.read_text(encoding="utf-8")
    assert "@media (max-width: 1023.98px)" in css
    assert "#pk-sidebar:target" in css


# ---------------------------------------------------------------------------
# List of known violations (PLT-61-A1)
# ---------------------------------------------------------------------------

_KNOWN_FIELDS = {
    "rule": re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$"),
    "page": re.compile(r"^/[A-Za-z0-9._~/{}-]{0,200}$"),
    "ticket": re.compile(r"^[A-Za-z0-9._/-]{1,80}#[0-9]{1,7}$"),
    "reason": re.compile(r"^.{10,500}$"),
}


def read_known(text: str) -> Iterator[dict[str, str]]:
    """`a11y-known.yaml` in the kit's strict form: a list of flat entries with
    exactly rule, page, ticket and reason; comments on their own lines."""
    entry: dict[str, str] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        if re.match(r"^\s*(#.*)?$", line):
            continue
        m = re.match(r"^(- |  )([a-z_]+): (.+)$", line)
        assert m, f"line {number}"
        lead, key, value = m.groups()
        if lead == "- ":
            if entry is not None:
                yield entry
            entry = {}
        assert entry is not None and key in _KNOWN_FIELDS and key not in entry, f"line {number}"
        value = value.strip().removeprefix('"').removesuffix('"')
        assert _KNOWN_FIELDS[key].match(value), f"line {number}"
        entry[key] = value
    if entry is not None:
        yield entry


@pytest.mark.concept("3.4")
def test_known_violations_list_is_in_the_repo_and_names_a_ticket_for_each() -> None:
    pages = set(
        re.findall(r"^\s+path: \"?([^\"\n]+)\"?$", (ROOT / "ui" / "pages.yaml").read_text(), re.M)
    )
    for entry in read_known(KNOWN.read_text(encoding="utf-8")):
        assert set(entry) == set(_KNOWN_FIELDS)
        # critical and serious violations are never listed; the list holds only
        # what may pass with a ticket.
        assert entry["page"] in pages


def test_the_reader_of_the_list_refuses_loose_entries() -> None:
    with pytest.raises(AssertionError):
        list(read_known("- rule: color-contrast\n  page: /\n  extra: x\n"))
    with pytest.raises(AssertionError):
        list(read_known("- rule: Color Contrast\n"))
    ok = (
        "- rule: region\n  page: /\n  ticket: Fidonis/papaia-me#24\n"
        "  reason: content outside landmarks\n"
    )
    assert list(read_known(ok)) == [
        {
            "rule": "region",
            "page": "/",
            "ticket": "Fidonis/papaia-me#24",
            "reason": "content outside landmarks",
        }
    ]
