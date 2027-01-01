"""Language, appearance and time zone in Mein Bereich (MF-13, ME-08, PLT-28) and the
settings page of one module (MF-11, ME-02).

`/groups/platform` reads and writes the person's record in the core service
`prefs` with a token of the audience `papaia-prefs`; every other surface reads
the same record, so a change made here is what Flow shows on its next page,
without signing in again. All checks run against stand-ins, not a live stack.
"""

from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlencode

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from value_checks import assert_values_absent, assert_values_absent_in_text

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, hidden, make_settings, sign_in
from standins.idp import ISSUER, PEOPLE

PAGE = "/groups/platform"
ANNA = PEOPLE["anna"].sub


def page(client: TestClient, path: str = PAGE) -> BeautifulSoup:
    r = client.get(path)
    assert r.status_code == 200, r.text
    return BeautifulSoup(r.text, "html.parser")


def form_of(client: TestClient) -> dict[str, str]:
    text = client.get(PAGE).text
    return {"csrf_token": hidden(text, "csrf_token"), "_etag": hidden(text, "_etag")}


def save(client: TestClient, base: dict[str, str] | None = None, **values: str) -> Any:
    data = {**(base or form_of(client)), "_action": "save"}
    data.update({"locale": "browser", "appearance": "system", "time_zone": "Europe/Berlin"})
    data.update(values)
    return client.post(PAGE, data=data)


def flow_reads(world: World, sub: str = ANNA) -> dict[str, Any]:
    """What Flow gets from `prefs` with its own exchanged token on its next page."""
    now = int(time.time())
    token = world.idp.sign(
        {
            "iss": ISSUER,
            "sub": sub,
            "aud": "papaia-prefs",
            "azp": "papaia-flow",
            "iat": now,
            "exp": now + 60,
        }
    )
    client = TestClient(world.prefs.app())
    r = client.get("/api/v1/preferences/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


# -- the page ---------------------------------------------------------------------------


def test_the_page_shows_the_values_from_prefs(client: TestClient, world: World) -> None:
    world.prefs.set(ANNA, time_zone="America/New_York")
    sign_in(client, world.idp, "anna")
    doc = page(client)
    assert doc.find("h1").get_text(strip=True) == "Sprache und Erscheinungsbild"
    assert doc.select_one('input[name="locale"][value="browser"]').has_attr("checked")
    assert doc.select_one('input[name="appearance"][value="system"]').has_attr("checked")
    zone = doc.select_one('select[name="time_zone"] option[selected]')
    assert zone["value"] == "America/New_York"
    assert "Standard: Wie System" in doc.get_text(" ")
    # Read with the person's own token for prefs, nobody else's.
    assert ("GET", ANNA, "papaia-me") in world.prefs.calls
    audiences = {e["audience"] for e in world.idp.exchanges}
    assert "papaia-prefs" in audiences


def test_the_page_needs_a_session(client: TestClient) -> None:
    r = client.get(PAGE)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")


def test_the_navigation_leads_to_the_page(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    links = [a["href"] for a in page(client, "/").select("nav a")]
    assert PAGE in links


# -- PLT-28-A1, ME-08: one language for all surfaces, Ä-34: appearance in Flow -----------


def test_a_change_in_me_is_what_flow_reads_without_a_new_sign_in(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    r = save(client, locale="en", appearance="dark", time_zone="America/New_York")
    assert r.status_code == 303
    assert r.headers["location"] == PAGE
    stored = flow_reads(world)
    assert (stored["locale"], stored["appearance"], stored["time_zone"]) == (
        "en",
        "dark",
        "America/New_York",
    )
    # The frame cookie tells every surface of the browser that the settings changed.
    cookie = client.cookies.get("pk_ui")
    assert cookie == f"dark.en.{stored['etag']}"
    doc = page(client)
    assert doc.find("html")["lang"] == "en"
    assert doc.find("html")["data-theme"] == "dark"
    assert doc.select_one("#notice").get_text(" ", strip=True).startswith("Saved")


def test_a_change_made_in_another_module_shows_here(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.prefs.set(ANNA, appearance="dark", locale="en")
    doc = page(client)
    assert doc.find("html")["lang"] == "en"
    assert doc.find("html")["data-theme"] == "dark"


def test_the_kit_language_and_appearance_forms_write_prefs(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    r = client.post("/_kit/language", data={"pk_csrf": csrf, "language": "en"})
    assert r.status_code == 303
    r = client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"})
    assert r.status_code == 303
    stored = flow_reads(world)
    assert (stored["locale"], stored["appearance"]) == ("en", "dark")
    assert client.cookies.get("pk_ui") == f"dark.en.{stored['etag']}"
    rows = [r for r in audit_rows(caplog) if r["operation"] in ("language", "appearance")]
    assert [r["result"] for r in rows] == ["allowed", "allowed"]
    assert all(r["correlation_id"] for r in rows)


def test_the_old_language_route_is_gone(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/language", data={"csrf_token": "x", "lang": "en"})
    assert r.status_code == 404


# -- ME-02-A2: two windows, the second save is refused ----------------------------------


def test_the_second_window_gets_a_conflict_and_the_first_value_stays(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    first = form_of(client)
    second = form_of(client)
    assert save(client, first, appearance="dark").status_code == 303
    r = save(client, second, appearance="light")
    assert r.status_code == 409
    doc = BeautifulSoup(r.text, "html.parser")
    assert "inzwischen" in doc.select_one('[role="alert"]').get_text(" ")
    assert flow_reads(world)["appearance"] == "dark"
    # The page shows the current version again, ready for a new attempt.
    assert doc.select_one('input[name="appearance"][value="dark"]').has_attr("checked")


# -- ME-02-A3: a value outside the declared bounds -----------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        ("locale", "fr", "Sprache"),
        ("appearance", "purple", "Erscheinungsbild"),
        ("time_zone", "Mars/Olympus_Mons", "Zeitzone"),
        ("time_zone", "x" * 300, "Zeitzone"),
    ],
)
def test_a_value_out_of_bounds_is_refused_and_named(
    client: TestClient,
    world: World,
    case: tuple[str, str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    field, value, label = case
    caplog.set_level(logging.INFO, logger="papaia.audit")
    sign_in(client, world.idp, "anna")
    before = flow_reads(world)
    r = save(client, **{field: value})
    assert r.status_code == 422
    doc = BeautifulSoup(r.text, "html.parser")
    summary = doc.select_one("#error-summary").get_text(" ")
    assert label in summary
    assert_values_absent_in_text(summary, (value,), what="error summary")
    assert flow_reads(world) == before
    assert not [c for c in world.prefs.calls if c[0] == "PUT"]
    denied = [r for r in audit_rows(caplog) if r["operation"] == "platform_settings"]
    assert [r["result"] for r in denied] == ["denied"]
    for row in denied:
        assert_values_absent(row, (value,))


def test_unknown_or_repeated_fields_are_refused(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    base = {**form_of(client), "_action": "save", "locale": "en"}
    base.update({"appearance": "dark", "time_zone": "Europe/Berlin"})
    assert client.post(PAGE, data={**base, "sub": ANNA}).status_code == 400
    assert client.post(PAGE, data={**base, "_action": "drop"}).status_code == 400
    repeated = urlencode([*base.items(), ("locale", "de")])
    form = {"Content-Type": "application/x-www-form-urlencoded"}
    assert client.post(PAGE, content=repeated, headers=form).status_code == 400
    assert not [c for c in world.prefs.calls if c[0] == "PUT"]


def test_a_form_without_its_token_is_refused(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    data = {**form_of(client), "csrf_token": "forged"}
    r = save(client, data, locale="en")
    assert r.status_code == 403
    assert not [c for c in world.prefs.calls if c[0] == "PUT"]


# -- ME-02-A4: back to the defaults, then undo -----------------------------------------------


def test_reset_writes_the_defaults_and_undo_brings_the_values_back(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert save(client, locale="en", appearance="dark", time_zone="Asia/Tokyo").status_code == 303
    r = client.post(PAGE, data={**form_of(client), "_action": "reset"})
    assert r.status_code == 303
    stored = flow_reads(world)
    assert (stored["locale"], stored["appearance"], stored["time_zone"]) == (
        "browser",
        "system",
        "Europe/Berlin",
    )
    doc = page(client)
    undo = doc.select_one('#notice button[value="undo"]')
    assert undo is not None
    r = client.post(PAGE, data={**form_of(client), "_action": "undo"})
    assert r.status_code == 303
    stored = flow_reads(world)
    assert (stored["locale"], stored["appearance"], stored["time_zone"]) == (
        "en",
        "dark",
        "Asia/Tokyo",
    )


def test_undo_after_the_window_writes_nothing(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    sign_in(client, world.idp, "anna")
    assert save(client, appearance="dark").status_code == 303
    later = time.time() + 3600
    monkeypatch.setattr("app.core.states.now", lambda: later)
    r = client.post(PAGE, data={**form_of(client), "_action": "undo"})
    assert r.status_code == 409
    assert flow_reads(world)["appearance"] == "dark"


# -- audit and partial operation ------------------------------------------------------------


def test_every_write_leaves_one_audit_row_without_values(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    sign_in(client, world.idp, "anna")
    save(client, locale="en", time_zone="Asia/Tokyo")
    rows = [r for r in audit_rows(caplog) if r["operation"] == "platform_settings"]
    assert len(rows) == 1
    row = rows[0]
    assert (row["result"], row["effect"], row["sub"]) == ("allowed", "write", ANNA)
    assert row["correlation_id"]
    assert_values_absent(row, ("Asia/Tokyo",))


def test_without_prefs_the_page_says_so_and_saving_is_closed(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    text = client.get(PAGE).text
    base = {"csrf_token": hidden(text, "csrf_token"), "_etag": hidden(text, "_etag")}
    world.net.down.add("prefs")
    doc = page(client)
    assert doc.select_one('[role="alert"]') is not None
    assert doc.select_one("form fieldset").has_attr("disabled")
    r = save(client, base, locale="en")
    assert r.status_code == 503
    assert "nichts gespeichert" in r.text
    world.net.down.discard("prefs")
    assert flow_reads(world)["locale"] == "browser"


def test_a_broken_prefs_answer_is_not_shown(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.prefs.fail_with = 500
    doc = page(client)
    assert doc.select_one('[role="alert"]') is not None
    assert doc.select_one("form fieldset").has_attr("disabled")


# -- MF-11: the settings page of one module ---------------------------------------------------


def test_a_module_page_lists_its_groups(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    doc = page(client, "/groups/flow")
    links = {a["href"] for a in doc.select("main a")}
    assert {"/m/flow/notifications", "/m/flow/deputies"} <= links
    assert doc.find("h1").get_text(strip=True) == "Abläufe"
    # Built from the kit like the overview: one linked card per group, no bare list.
    cards = doc.select("main article.pk-card[data-pk-linked]")
    assert [c.select_one("a.pk-card-link")["href"] for c in cards] == [
        "/m/flow/notifications",
        "/m/flow/deputies",
    ]
    assert all(c.select_one(".pk-card-body p") for c in cards)
    assert not doc.select("main > ul")


@pytest.mark.parametrize("module", ["nobody", "files", "platform-x"])
def test_unknown_or_refused_modules_read_as_not_found(
    client: TestClient, world: World, module: str
) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get(f"/groups/{module}").status_code == 404


def test_under_kritis_prefs_is_never_called_over_plain_http(world: World) -> None:
    settings = make_settings(world.config_dir, security_profile="kritis")
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as client:
        sign_in(client, world.idp, "anna")
        doc = page(client)
    assert doc.select_one("form fieldset").has_attr("disabled")
    assert world.prefs.calls == []


@pytest.mark.parametrize("version", ["", "ä"])
@pytest.mark.parametrize("action", ["save", "undo", "reset"])
def test_without_the_version_of_the_page_nothing_is_written(
    client: TestClient, world: World, version: str, action: str
) -> None:
    sign_in(client, world.idp, "anna")
    save(client, appearance="dark")
    before = dict(world.prefs.records[ANNA])
    sent = {**form_of(client), "_etag": version}
    r = save(client, sent, _action=action)
    assert r.status_code == 409
    assert world.prefs.records[ANNA] == before
    assert hidden(r.text, "_etag") == form_of(client)["_etag"]
