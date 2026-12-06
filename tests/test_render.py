"""Safe rendering: autoescape, a fixed template per field type, no markup from modules.

Concept 3.4 and risk "Erklärungen aus Katalogen sind fremder Inhalt" (section 10).
"""

from __future__ import annotations

from pathlib import Path

import papaia_kit
import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from conftest import World, sign_in
from standins.idp import PEOPLE

KIT_VERSION = papaia_kit.__version__

TEMPLATES = Path(__file__).parents[1] / "src" / "app" / "templates"
HOSTILE = "<script>alert(1)</script><img src=x onerror=alert(2)>\"'&"


def write_registry(world: World, mutate: object) -> None:
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    mutate(raw)  # type: ignore[operator]
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")


@pytest.mark.concept("3.4", "10")
def test_markup_in_declarations_is_shown_as_text(world: World, client: TestClient) -> None:
    def mutate(raw: dict) -> None:  # type: ignore[type-arg]
        flow = raw["modules"][0]
        flow["title"] = {"de": HOSTILE[:80]}
        flow["groups"][0]["description"] = {"de": HOSTILE}
        flow["groups"][0]["settings"][1]["hint"] = {"de": HOSTILE}

    write_registry(world, mutate)
    sign_in(client, world.idp, "anna")
    for path in ("/", "/m/flow/notifications"):
        html = client.get(path).text
        assert "<script>alert(1)" not in html
        assert "onerror=alert" not in html or "&lt;img" in html
        assert "&lt;script&gt;" in html
        doc = BeautifulSoup(html, "html.parser")
        assert [s.get("src") for s in doc.find_all("script")] == [
            f"/_kit/{KIT_VERSION}/js/shell.js"
        ]
        assert not doc.find_all("img")


@pytest.mark.concept("3.4", "10")
def test_markup_in_module_values_and_runtime_titles_is_shown_as_text(
    world: World, client: TestClient
) -> None:
    sign_in(client, world.idp, "anna")
    world.flow.runtime["notifications"] = {
        "options": {"channels": [{"value": "mail", "title": {"de": "<b>Mail</b>"}}]}
    }
    world.assist.set(
        PEOPLE["anna"].sub,
        "assistant",
        {"name": HOSTILE[:24], "proactivity": 1, "topics": [], "focus_time": None, "holiday": None},
    )
    html = client.get("/m/flow/notifications").text
    assert "<b>Mail</b>" not in html and "&lt;b&gt;Mail&lt;/b&gt;" in html
    html = client.get("/").text
    assert "<script>" not in html


@pytest.mark.concept("3.4")
def test_templates_never_mark_text_safe() -> None:
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text(encoding="utf-8")
        assert "|safe" not in text.replace(" ", ""), path
        assert "autoescape false" not in text, path
        assert "Markup(" not in text, path


@pytest.mark.concept("3.4")
def test_one_fixed_template_per_field_type() -> None:
    names = sorted(p.stem for p in (TEMPLATES / "fields").glob("*.html"))
    assert names == sorted(
        [
            "boolean",
            "choice",
            "date",
            "integer",
            "multi_choice",
            "multiline_text",
            "ordered_multi_choice",
            "person",
            "text",
            "time_range",
        ]
    )


@pytest.mark.concept("3.4")
def test_every_field_type_renders_its_control(world: World, client: TestClient) -> None:
    sign_in(client, world.idp, "anna")
    doc = BeautifulSoup(client.get("/m/assist/assistant").text, "html.parser")
    name = doc.find(id="assistant--name")
    assert name["type"] == "text" and name["maxlength"] == "24"
    prox = doc.find(id="assistant--proactivity")
    assert prox["type"] == "number" and prox["min"] == "0" and prox["max"] == "5"
    assert doc.find(id="assistant--topics-mail")["type"] == "checkbox"
    assert doc.find(id="assistant--focus_time-start")["type"] == "time"
    assert doc.find(id="assistant--focus_time-end")["type"] == "time"
    assert doc.find(id="assistant--holiday")["type"] == "date"
    doc = BeautifulSoup(client.get("/m/flow/notifications").text, "html.parser")
    assert doc.find(id="notifications--quiet_hours")["type"] == "checkbox"
    assert doc.find(id="notifications--digest-off")["type"] == "radio"
    assert doc.find(id="notifications--channels-mail")["type"] == "checkbox"
    order = doc.find_all("input", attrs={"name": "notifications.channels.order"})
    assert [o["value"] for o in order] == ["mail", "chat", "webhook"]
    doc = BeautifulSoup(client.get("/m/flow/deputies").text, "html.parser")
    assert doc.find(id="deputies--delegate").name == "fieldset"
    assert doc.find(id="deputies--delegate-q")["type"] == "search"
    assert doc.find(id="deputies--folder").name == "select"


@pytest.mark.concept("3.6")
def test_security_headers(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    # Only this origin learns the page a form came from (the frame answers 303 back).
    assert r.headers["referrer-policy"] == "same-origin"
    assert r.headers["cache-control"] == "no-store"


@pytest.mark.concept("3.7")
def test_health_and_readiness(client: TestClient, world: World) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json()["identity_provider"] == "ok"
    world.net.down.add("idp.test")
    assert client.get("/readyz").status_code == 503
