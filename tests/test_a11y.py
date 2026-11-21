"""Automated accessibility checks of the rendered pages (target WCAG 2.1 AA).

What a machine can check: language of the page, a label for every control,
fieldset/legend per group, hints and errors linked by aria-describedby, the
error summary with jump links and focus, a status region, unique ids, no
positive tabindex, a skip link, named buttons, and the contrast of the brand
colours. Keyboard use, zoom to 200 % and 320 px width still need a person.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from conftest import World, csrf, sign_in
from standins.idp import PEOPLE

PAGES = [
    "/",
    "/m/flow/notifications",
    "/m/flow/deputies",
    "/m/assist/assistant",
    "/m/docs/inbox",
    "/data",
    "/data/export",
    "/memory/export",
    "/search?q=e",
]


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def check_page(html: str) -> list[str]:  # noqa: PLR0912 - one rule per block
    doc = soup(html)
    problems: list[str] = []
    root = doc.find("html")
    if root is None or root.get("lang") not in ("de", "en"):
        problems.append("html lang missing")
    if not doc.find("title") or not doc.find("title").get_text(strip=True):
        problems.append("title missing")
    if not doc.find("main"):
        problems.append("main landmark missing")
    skip = doc.find("a", class_="skip-link")
    if skip is None or not doc.find(id=skip["href"].lstrip("#")):
        problems.append("skip link missing or broken")
    ids = [el["id"] for el in doc.find_all(attrs={"id": True})]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        problems.append(f"duplicate ids {dupes}")
    for el in doc.find_all(["input", "select", "textarea"]):
        if el.get("type") in ("hidden", "submit", "button"):
            continue
        has_label = (
            bool(el.get("aria-label"))
            or (el.get("id") and doc.find("label", attrs={"for": el["id"]}))
            or el.find_parent("label") is not None
        )
        if not has_label:
            problems.append(f"control without label: {el.get('name')}")
        for ref in (el.get("aria-describedby") or "").split():
            if not doc.find(id=ref):
                problems.append(f"aria-describedby points nowhere: {ref}")
    for fs in doc.find_all("fieldset"):
        legend = fs.find("legend")
        if legend is None or not legend.get_text(strip=True):
            problems.append("fieldset without legend")
    for el in doc.find_all(attrs={"tabindex": True}):
        if int(el["tabindex"]) > 0:
            problems.append("positive tabindex")
    for button in doc.find_all("button"):
        if not button.get_text(strip=True) and not button.get("aria-label"):
            problems.append("button without name")
    for link in doc.find_all("a"):
        if not link.get_text(strip=True) and not link.get("aria-label"):
            problems.append("link without name")
    for img in doc.find_all(["img", "svg"]):
        if img.name == "img" and img.get("alt") is None:
            problems.append("img without alt")
        if img.name == "svg" and img.get("aria-hidden") != "true" and not img.get("aria-label"):
            problems.append("svg without name")
    return problems


@pytest.mark.concept("3.4")
def test_every_page_passes_the_automated_checks(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.flow.items[(PEOPLE["anna"].sub, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": "2026-12-01"},
        }
    ]
    for path in PAGES:
        r = client.get(path)
        assert r.status_code == 200, path
        assert check_page(r.text) == [], path


@pytest.mark.concept("3.4")
def test_signed_out_and_error_pages_pass_too(client: TestClient) -> None:
    for path in ["/auth/signed-out"]:
        assert check_page(client.get(path).text) == [], path
    r = client.get("/auth/callback", params={"state": "x"})
    assert check_page(r.text) == []


@pytest.mark.concept("3.4")
def test_error_summary_has_focus_jump_links_and_linked_fields(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = csrf(client, "/m/assist/assistant")
    r = client.post(
        "/m/assist/assistant",
        data={
            "csrf_token": token,
            "_action": "save",
            "assistant.name": "R2D2",
            "assistant.proactivity": "x",
        },
    )
    doc = soup(r.text)
    summary = doc.find(id="error-summary")
    assert summary is not None
    assert summary.get("tabindex") == "-1" and summary.has_attr("autofocus")
    assert summary.get("role") == "alert"
    links = [a["href"] for a in summary.find_all("a")]
    assert links == ["#assistant--name", "#assistant--proactivity"]
    for href in links:
        field = doc.find(id=href[1:])
        assert field.get("aria-invalid") == "true"
        described = field.get("aria-describedby", "").split()
        error_ids = [d for d in described if d.endswith("-error")]
        assert error_ids and doc.find(id=error_ids[0]).get_text(strip=True)


@pytest.mark.concept("3.4")
def test_hints_are_linked_to_their_field(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    doc = soup(client.get("/m/assist/assistant").text)
    field = doc.find(id="assistant--proactivity")
    hint_ids = [d for d in field["aria-describedby"].split() if d.endswith("-hint")]
    text = doc.find(id=hint_ids[0]).get_text(" ", strip=True)
    assert text == "0 heißt: nur auf Anfrage. Standard: 2"


@pytest.mark.concept("3.4")
def test_each_group_is_a_fieldset_with_its_title_as_legend(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    doc = soup(client.get("/m/flow/notifications").text)
    group = doc.find("fieldset", id="group-notifications")
    assert group.find("legend").get_text(strip=True) == "Benachrichtigungen"


@pytest.mark.concept("3.4")
def test_order_is_changed_with_named_buttons_not_only_by_dragging(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    doc = soup(client.get("/m/flow/notifications").text)
    buttons = doc.find_all("button", attrs={"name": "_action"})
    labels = [b.get("aria-label", "") for b in buttons if b["value"].startswith("move:")]
    assert "E-Mail nach unten" in labels
    assert "Chat der Assistenz nach oben" in labels


@pytest.mark.concept("3.4")
def test_pages_work_without_script(client: TestClient, world: World) -> None:
    """Every action is a plain form; the only script is the theme switch."""
    sign_in(client, world.idp, "anna")
    for path in PAGES:
        doc = soup(client.get(path).text)
        scripts = [s.get("src") for s in doc.find_all("script")]
        assert scripts == ["/static/theme.js"], path
        assert not doc.find_all(attrs={"onclick": True})
        for form in doc.find_all("form"):
            assert form.get("method") in ("get", "post"), path


@pytest.mark.concept("3.4")
def test_focus_is_visible_in_the_stylesheet() -> None:
    css = (Path(__file__).parents[1] / "src/app/static/app.css").read_text(encoding="utf-8")
    assert ":focus-visible" in css


def _luminance(hex_colour: str) -> float:
    rgb = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


@pytest.mark.concept("3.4")
def test_text_colours_of_both_themes_reach_aa_contrast() -> None:
    config = (Path(__file__).parents[1] / "docker/assets/tailwind.config.js").read_text()
    for theme in ("fidonis-light", "fidonis-dark"):
        block = config.split(f'"{theme}"', 1)[1].split("}", 1)[0]
        colours = dict(re.findall(r'"?([a-z0-9-]+)"?:\s*"(#[0-9a-fA-F]{6})"', block))
        for surface in ("base-100", "base-200"):
            assert contrast(colours["base-content"], colours[surface]) >= 4.5, theme
        for role in ("primary", "error", "success", "warning", "info"):
            assert contrast(colours[role], colours[f"{role}-content"]) >= 4.5, (theme, role)
