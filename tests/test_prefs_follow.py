"""Language and appearance follow the person between Mein Bereich and the other modules.

- `ME_COOKIE_DOMAIN`: the frame cookies `pk_ui` and `pk_sidebar` are set for the
  platform domain, so every module below it reads them; host-only without it.
- Before every page the area compares the etag of `pk_ui` with the record its
  session took language and appearance from, and reads `prefs` again only when
  they differ (kit `current_preferences`); the first byte is in the new values.
- A token exchange for `papaia-prefs` the provider refuses is "no access", not
  "try again later", and audited as refused.

All checks run against the stand-ins (`standins/idp.py`, `standins/prefs.py`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, hidden, make_settings, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
DOMAIN = "papaia.example.test"
# A page that does not read `prefs` itself: every call to `prefs` comes from the reload.
QUIET_PAGE = "/help"
REQUIRED = {
    "OIDC_ISSUER": "https://auth.example.test/realms/papaia",
    "ME_OIDC_CLIENT_SECRET": "x",
    "ME_SESSION_SECRET": "s" * 32,
    "ME_PUBLIC_URL": "https://me.papaia.example.test",
}


def reads(world: World) -> int:
    return sum(1 for c in world.prefs.calls if c[0] == "GET")


def html_of(client: TestClient, path: str = QUIET_PAGE) -> Tag:
    r = client.get(path)
    assert r.status_code == 200, r.text
    html = BeautifulSoup(r.text, "html.parser").find("html")
    assert isinstance(html, Tag)
    return html


def alert_of(text: str) -> str:
    alert = BeautifulSoup(text, "html.parser").select_one('[role="alert"]')
    assert alert is not None
    return alert.get_text(" ")


def ui_cookies(set_cookies: list[str], name: str) -> list[str]:
    return [c for c in set_cookies if c.startswith(f"{name}=")]


@pytest.fixture
def platform_client(world: World) -> Iterator[TestClient]:
    """The area with `ME_COOKIE_DOMAIN` set to the platform domain."""
    settings = make_settings(world.config_dir, cookie_domain=DOMAIN)
    app = create_app(settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        yield c


# -- ME_COOKIE_DOMAIN ------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_cookie_domain_means_host_only(value: str) -> None:
    """The core passes an unset platform domain as an empty value."""
    assert Settings.from_env({**REQUIRED, "ME_COOKIE_DOMAIN": value}).cookie_domain is None
    assert Settings.from_env(REQUIRED).cookie_domain is None


def test_the_cookie_domain_is_read() -> None:
    settings = Settings.from_env({**REQUIRED, "ME_COOKIE_DOMAIN": DOMAIN})
    assert settings.cookie_domain == DOMAIN


@pytest.mark.parametrize(
    "value", ["Papaia.Example.Test", ".papaia.example.test", "papaia.example.test:443", "a b"]
)
def test_a_cookie_domain_that_is_no_host_name_stops_the_start(value: str) -> None:
    with pytest.raises(SystemExit, match="ME_COOKIE_DOMAIN"):
        Settings.from_env({**REQUIRED, "ME_COOKIE_DOMAIN": value})


@pytest.mark.parametrize("value", ["other.example.test", "apaia.example.test", "x.me.test"])
def test_a_cookie_domain_that_does_not_cover_the_area_stops_the_start(value: str) -> None:
    """A browser drops a cookie for a domain outside the host that sets it."""
    with pytest.raises(SystemExit, match="ME_PUBLIC_URL or a domain above it"):
        Settings.from_env({**REQUIRED, "ME_COOKIE_DOMAIN": value})


def test_the_area_s_own_host_is_a_valid_cookie_domain() -> None:
    settings = Settings.from_env({**REQUIRED, "ME_COOKIE_DOMAIN": f"me.{DOMAIN}"})
    assert settings.cookie_domain == f"me.{DOMAIN}"


def test_settings_built_directly_treat_an_empty_domain_as_none(world: World) -> None:
    assert make_settings(world.config_dir, cookie_domain=" ").cookie_domain is None
    with pytest.raises(ValueError, match="ME_COOKIE_DOMAIN"):
        make_settings(world.config_dir, cookie_domain="Example.Test")


def test_pk_ui_is_set_for_the_platform_domain(platform_client: TestClient, world: World) -> None:
    sign_in(platform_client, world.idp, "anna")
    csrf = hidden(platform_client.get("/").text, "pk_csrf")
    r = platform_client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"})
    assert r.status_code == 303
    etag = world.prefs.etags[ANNA]
    set_cookies = ui_cookies(r.headers.get_list("set-cookie"), "pk_ui")
    # The host-only cookie of before is removed, then the platform one is set.
    assert len(set_cookies) == 2
    removal, cookie = set_cookies
    assert "Domain" not in removal
    assert "Max-Age=0" in removal
    assert cookie.startswith(f"pk_ui=dark.browser.{etag};")
    attributes = {a.strip().split("=")[0].lower() for a in cookie.split(";")[1:]}
    assert f"Domain={DOMAIN}" in cookie
    assert {"path", "secure", "samesite", "domain"} <= attributes
    assert "httponly" not in attributes
    assert "max-age" not in attributes


def test_pk_sidebar_is_set_for_the_platform_domain(
    platform_client: TestClient, world: World
) -> None:
    sign_in(platform_client, world.idp, "anna")
    csrf = hidden(platform_client.get("/").text, "pk_csrf")
    r = platform_client.post("/_kit/sidebar", data={"pk_csrf": csrf, "sidebar": "collapsed"})
    assert r.status_code == 303
    removal, cookie = ui_cookies(r.headers.get_list("set-cookie"), "pk_sidebar")
    assert "Domain" not in removal
    assert cookie.startswith("pk_sidebar=collapsed;")
    assert f"Domain={DOMAIN}" in cookie
    assert "HttpOnly" in cookie
    assert "Max-Age=31536000" in cookie


def test_without_the_setting_the_cookies_stay_host_only(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    r = client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"})
    (cookie,) = ui_cookies(r.headers.get_list("set-cookie"), "pk_ui")
    assert "Domain" not in cookie
    r = client.post("/_kit/sidebar", data={"pk_csrf": csrf, "sidebar": "collapsed"})
    (cookie,) = ui_cookies(r.headers.get_list("set-cookie"), "pk_sidebar")
    assert "Domain" not in cookie


# -- reload on a new etag ----------------------------------------------------------------


def test_a_new_etag_in_pk_ui_reloads_before_the_page(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    html = html_of(client)
    assert html["lang"] == "de"
    assert not html.has_attr("data-theme")
    # Another module changes the record and sets the platform cookie.
    world.prefs.set(ANNA, locale="en", appearance="dark")
    client.cookies.set("pk_ui", f"dark.en.{world.prefs.etags[ANNA]}")
    before = reads(world)
    html = html_of(client)
    assert reads(world) == before + 1
    # The first byte of the page is already in the new language and appearance.
    assert html["lang"] == "en"
    assert html["data-theme"] == "dark"


def test_a_matching_etag_costs_no_call(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    html_of(client)
    client.cookies.set("pk_ui", f"system.browser.{world.prefs.etags[ANNA]}")
    before = reads(world)
    for _ in range(3):
        html_of(client)
    assert reads(world) == before


def test_a_cookie_older_than_the_record_is_renewed_with_the_page(
    client: TestClient, world: World
) -> None:
    """The welcome and the notifications change the record without the frame's menu: the
    old etag in `pk_ui` must not make every further page read `prefs` again."""
    sign_in(client, world.idp, "anna")
    world.prefs.set(ANNA, appearance="dark")
    html_of(client)
    client.cookies.set("pk_ui", "dark.browser.an-older-etag")
    r = client.get(QUIET_PAGE)
    etag = world.prefs.etags[ANNA]
    (cookie,) = ui_cookies(r.headers.get_list("set-cookie"), "pk_ui")
    assert cookie.startswith(f"pk_ui=dark.browser.{etag};")
    client.cookies.set("pk_ui", f"dark.browser.{etag}")
    before = reads(world)
    r = client.get(QUIET_PAGE)
    assert reads(world) == before
    assert not ui_cookies(r.headers.get_list("set-cookie"), "pk_ui")


def test_without_a_cookie_the_values_of_the_session_stand(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    html_of(client)
    world.prefs.set(ANNA, locale="en")
    before = reads(world)
    assert html_of(client)["lang"] == "de"
    assert reads(world) == before


def test_the_first_page_after_sign_in_reads_prefs(client: TestClient, world: World) -> None:
    world.prefs.set(ANNA, locale="en", appearance="dark")
    sign_in(client, world.idp, "anna")
    html = html_of(client)
    assert html["lang"] == "en"
    assert html["data-theme"] == "dark"


def test_a_save_here_is_no_reason_to_reload(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    r = client.post("/_kit/language", data={"pk_csrf": csrf, "language": "en"})
    assert r.status_code == 303
    before = reads(world)
    assert html_of(client)["lang"] == "en"
    assert reads(world) == before


def test_a_prefs_failure_keeps_the_page_and_is_not_retried_at_once(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    assert html_of(client)["lang"] == "de"
    world.prefs.set(ANNA, locale="en")
    client.cookies.set("pk_ui", f"system.en.{world.prefs.etags[ANNA]}")
    world.prefs.fail_with = 503
    # The page renders with the values of the session.
    assert html_of(client)["lang"] == "de"
    world.prefs.fail_with = None
    before = reads(world)
    assert html_of(client)["lang"] == "de"
    assert reads(world) == before


def test_no_reload_for_forms_and_kit_files(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    world.prefs.set(ANNA, locale="en")
    client.cookies.set("pk_ui", f"system.en.{world.prefs.etags[ANNA]}")
    before = reads(world)
    client.post("/_kit/sidebar", data={"pk_csrf": csrf, "sidebar": "collapsed"})
    client.get("/healthz")
    assert reads(world) == before


# -- a refused exchange for papaia-prefs -------------------------------------------------


def test_a_refused_exchange_is_no_access_not_try_again_later(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    # The pairing papaia-me -> papaia-prefs still waits for approval.
    world.idp.refused_audiences.add("papaia-prefs")
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    r = client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"})
    assert r.status_code == 403
    text = BeautifulSoup(r.text, "html.parser").get_text(" ")
    assert "keinen Zugriff auf den Einstellungsdienst" in text
    assert "Ihre Ansprechstelle" in text
    assert "später erneut" not in text
    rows = [row for row in audit_rows(caplog) if row.get("operation") == "appearance"]
    assert [(row["result"], row["error_code"]) for row in rows] == [("denied", "exchange_refused")]
    assert "pk_ui" not in r.headers.get("set-cookie", "")


def test_the_settings_page_says_no_access_when_the_exchange_is_refused(
    client: TestClient, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="papaia.audit")
    world.idp.refused_audiences.add("papaia-prefs")
    sign_in(client, world.idp, "anna")
    r = client.get("/groups/platform")
    assert r.status_code == 200
    alert = alert_of(r.text)
    assert "keinen Zugriff auf den Einstellungsdienst" in alert
    form = {
        "csrf_token": hidden(r.text, "csrf_token"),
        "_etag": "",
        "_action": "save",
        "locale": "en",
        "appearance": "dark",
        "time_zone": "Europe/Berlin",
    }
    r = client.post("/groups/platform", data=form)
    assert r.status_code == 403
    alert = alert_of(r.text)
    assert "keinen Zugriff" in alert
    assert "später erneut" not in alert
    rows = [row for row in audit_rows(caplog) if row.get("operation") == "platform_settings"]
    assert [(row["result"], row["error_code"]) for row in rows] == [("denied", "exchange_refused")]


def test_a_prefs_that_is_down_still_reads_try_again_later(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    csrf = hidden(client.get("/").text, "pk_csrf")
    world.prefs.fail_with = 503
    r = client.post("/_kit/appearance", data={"pk_csrf": csrf, "appearance": "dark"})
    assert r.status_code == 503
    assert "später erneut" in r.text
