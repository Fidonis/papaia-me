"""What a module may do in the person's name, and the links a module may give her.

A module of its own declares both here; nothing in the area knows its name. Where it may
point to comes from the platform catalog alone.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.catalog import content_hash, parse_services
from test_a11y import check_page
from test_a11y_baseline import structure_problems
from test_contract_v2 import PROBE, catalog_doc
from test_delegations import surface
from test_entry_forms import MODULE, _f, _t, entry, install, sent

from app.core.own_surface import own_link
from app.core.registry import RegistryCache
from app.main import create_app
from conftest import PUBLIC_URL, World, sign_in
from standins.idp import PEOPLE
from standins.module import StandInModule

ANNA = PEOPLE["anna"].sub
OWN = "https://probe.example.test"
PAGE = "/delegations"
TARGET = {"delegation": {"pattern": "/grant"}}
GRANT_URL = f"{OWN}/grant?return_to=me:delegations:-"
NOBODY = "Niemand handelt in Ihrem Namen."

GRANTS = {
    "id": "grants",
    "kind": "collection",
    "role": "delegation",
    "title": _t("Erteilt"),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("purpose", "text", "Zweck", max_length=80, editable=False),
            _f("valid", "date", "Gültig bis", max_days=400, editable=False),
            _f("used", "datetime", "Zuletzt benutzt", max_days=400, editable=False),
        ]
    },
    "operations": ["end"],
}
DEPUTIES = {
    **GRANTS,
    "id": "deputies",
    "title": _t("Vertretungen"),
    "item": {"fields": [_f("who", "person", "Durch")]},
}
PARTS = {
    "id": "parts",
    "kind": "collection",
    "title": _t("Geräte"),
    "data_class": "personal",
    "item": {
        "fields": [
            _f("name", "text", "Gerät", max_length=80, editable=False),
            _f("address", "text", "Gerät verbinden", max_length=300, editable=False),
            _f("note", "text", "Notiz", max_length=300),
        ]
    },
    "operations": ["update", "delete"],
}
SETTINGS = {
    "id": "general",
    "title": _t("Allgemein"),
    "data_class": "personal",
    "settings": [
        _f("short", "boolean", "Kurz", default=False),
        _f("more", "text", "Mehr dazu", max_length=300, editable=False),
    ],
}


def catalogue(
    world: World, *, targets: dict[str, Any] | None = None, extra: tuple[Any, ...] = (), **ui: Any
) -> None:
    own = surface("probe", TARGET if targets is None else targets, title="Probe")
    own["ui"][0].update(ui)
    own["content_hash"] = content_hash({k: v for k, v in own.items() if k != "content_hash"})
    doc = catalog_doc(
        PROBE, own, surface("me", {"delegations": {"pattern": PAGE}}, title="Mein Bereich"), *extra
    )
    path: Path = world.config_dir / "platform" / "services.json"
    path.write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def probe(world: World) -> StandInModule:
    module = install(world, GRANTS, DEPUTIES, PARTS, SETTINGS)
    module.people = {"p-ben": "Ben Muster"}
    module.items[(ANNA, "grants")] = [
        entry("g1", "end", purpose="Erinnerungen senden", valid="2027-08-01")
    ]
    catalogue(world)
    return module


Open = Callable[[], TestClient]


@pytest.fixture
def browser(world: World, probe: StandInModule) -> Iterator[Open]:
    """Anna's browser, opened once the test has said what the catalogue holds."""
    opened: list[TestClient] = []

    def start() -> TestClient:
        app = create_app(world.settings, transport=world.net)
        client = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        sign_in(client, world.idp, "anna")
        return client

    yield start
    for client in opened:
        client.__exit__(None, None, None)


def grant_of(client: TestClient) -> Tag | None:
    page = client.get(PAGE)
    assert page.status_code == 200
    return BeautifulSoup(page.text, "html.parser").select_one("section[data-me-grant]")


def link(section: Tag, label: str) -> str | None:
    found = [a for a in section.select("a") if label in a.get_text()]
    return str(found[0]["href"]) if found else None


# -- "In meinem Namen" --------------------------------------------------------------------


@pytest.mark.concept("MF-17")
def test_what_a_module_may_do_stands_with_the_other_authorisations(
    browser: Open, probe: StandInModule
) -> None:
    client = browser()
    section = grant_of(client)
    assert section is not None
    text = section.get_text(" ", strip=True)
    assert "Probe" in text and "Erinnerungen senden" in text and "Gültig bis" in text
    assert link(section, "Vollmacht erteilen") == GRANT_URL
    page = client.get(PAGE).text
    assert NOBODY not in page
    assert check_page(page) == []
    assert structure_problems(page, "de") == []


@pytest.mark.concept("MF-17", "MF-12")
def test_when_it_was_used_is_told_in_the_time_zone_of_the_person(
    browser: Open, world: World, probe: StandInModule
) -> None:
    used = {"at": "2027-10-31T01:30", "tz": "UTC"}
    probe.items[(ANNA, "grants")] = [entry("g1", "end", purpose="Erinnern", used=used)]
    world.prefs.change_elsewhere(ANNA, {"time_zone": "America/New_York"})
    section = grant_of(browser())
    assert section is not None and "Zuletzt benutzt: 30.10.2027, 21:30" in section.get_text()


@pytest.mark.concept("MF-17")
def test_taking_it_back_asks_first_and_leads_back(browser: Open, probe: StandInModule) -> None:
    client = browser()
    section = grant_of(client)
    assert section is not None
    dialog = link(section, "Entziehen")
    assert dialog == f"/m/{MODULE}/grants/items/g1/end?page=delegations"
    page = client.get(dialog).text
    assert "Erinnerungen senden" in page and "nicht mehr in Ihrem Namen" in page
    form = BeautifulSoup(page, "html.parser").select_one('main form[method="post"]')
    assert form is not None
    data = {str(i["name"]): str(i["value"]) for i in form.select("input[type=hidden]")}
    assert sent(probe) == []
    r = client.post(str(form["action"]), data=data)
    assert (r.status_code, r.headers["location"]) == (303, PAGE)
    assert sent(probe)[-1].path.endswith("/grants/items/g1/end")
    after = client.get(PAGE).text
    assert "data-pk-receipt" in after
    # What ended no longer counts: nobody acts in her name now.
    assert NOBODY in after and "Beendet" in after


@pytest.mark.concept("MF-17")
@pytest.mark.parametrize("case", ["no target", "no surface", "stopped", "target of another"])
def test_without_a_grant_page_of_its_own_a_module_gets_no_button(
    browser: Open, world: World, probe: StandInModule, case: str
) -> None:
    """The role alone gives no button, and the page never sends her to another module."""
    other = surface("other", TARGET, title="Anderes")
    catalogue(world, targets={}, extra=(other,))
    path = world.config_dir / "platform" / "services.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    if case == "no surface":
        doc["services"] = [s for s in doc["services"] if s["id"] != "probe"]
    if case == "stopped":
        catalogue(world)
        doc = json.loads(path.read_text(encoding="utf-8"))
        own = next(s for s in doc["services"] if s["id"] == "probe")
        own["state"] = "stopped"
        own["content_hash"] = content_hash({k: v for k, v in own.items() if k != "content_hash"})
    path.write_text(json.dumps(doc), encoding="utf-8")
    client = browser()
    section = grant_of(client)
    assert section is not None
    assert link(section, "Vollmacht erteilen") is None
    assert "other.example.test" not in str(section)
    # What the module holds is shown all the same, and can be taken back.
    assert "Erinnerungen senden" in section.get_text() and link(section, "Entziehen")


@pytest.mark.concept("MF-17")
def test_a_name_of_the_module_in_its_entry_is_never_an_address(
    browser: Open, probe: StandInModule
) -> None:
    probe.items[(ANNA, "grants")] = [
        entry("g1", "end", purpose="https://evil.example/grant", valid="2027-08-01")
    ]
    section = grant_of(browser())
    assert section is not None
    assert {str(a["href"]) for a in section.select("a")} == {
        GRANT_URL,
        f"/m/{MODULE}/grants/items/g1/end?page=delegations",
    }


@pytest.mark.concept("MF-17")
def test_who_stands_in_for_the_person_is_no_authorisation_of_a_module(
    browser: Open, probe: StandInModule
) -> None:
    probe.items[(ANNA, "grants")] = []
    probe.items[(ANNA, "deputies")] = [entry("d1", "end", who="p-ben")]
    client = browser()
    page = client.get(PAGE).text
    assert "Ben Muster" not in page and "Hier haben Sie nichts erteilt." in page
    assert NOBODY in page
    # It stays a page of its module, with its row in the navigation.
    assert f'href="/m/{MODULE}/deputies"' in page and f'href="/m/{MODULE}/grants"' not in page
    assert "Ben Muster" in client.get(f"/m/{MODULE}/deputies").text


@pytest.mark.concept("MF-17", "MF-08")
def test_a_module_that_does_not_answer_is_not_called_nobody(
    browser: Open, world: World, probe: StandInModule
) -> None:
    client = browser()
    world.net.down.add("probe-api")
    page = client.get(PAGE).text
    assert NOBODY not in page and "Erinnerungen senden" not in page
    section = BeautifulSoup(page, "html.parser").select_one("section[data-me-grant]")
    assert section is not None and "Probe" in section.get_text()


@pytest.mark.concept("MF-11")
def test_the_page_of_the_module_names_where_its_authorisations_stand(browser: Open) -> None:
    doc = BeautifulSoup(browser().get(f"/groups/{MODULE}").text, "html.parser")
    (found,) = doc.select('main a[href="/delegations"]')
    assert found.get_text() == "Was Probe in Ihrem Namen darf"


# -- a link to the module itself ----------------------------------------------------------


def shown(client: TestClient, page: str = f"/m/{MODULE}/parts") -> Tag:
    main = BeautifulSoup(client.get(page).text, "html.parser").select_one("main")
    assert main is not None
    return main


@pytest.mark.concept("MF-41")
def test_an_address_of_the_module_itself_is_a_button_with_the_name_of_the_field(
    browser: Open, probe: StandInModule
) -> None:
    address = f"{OWN}/connect?id=a-1"
    probe.items[(ANNA, "parts")] = [
        entry("a", "update", "delete", name="Lager", address=address, note=address)
    ]
    probe.set(ANNA, "general", {"short": False, "more": f"{OWN}/help"})
    client = browser()
    for page in (f"/m/{MODULE}/parts", f"/groups/{MODULE}"):
        main = shown(client, page)
        (button,) = main.select(f'a[href="{address}"]')
        assert button.get_text() == "Gerät verbinden" and "pk-btn" in button["class"]
        # The person's own text is never a link, whatever stands in it.
        field = main.select_one('input[name="parts.note"], textarea[name="parts.note"]')
        assert field is not None
    (help_link,) = shown(client, f"/m/{MODULE}/general").select(f'a[href="{OWN}/help"]')
    assert help_link.get_text() == "Mehr dazu"
    html = client.get(f"/m/{MODULE}/parts").text
    assert check_page(html) == []
    assert structure_problems(html, "de") == []


LOOK_ALIKES = [
    "http://probe.example.test/connect",
    "https://probe.example.test:8443/connect",
    "https://probe.example.test.evil.example/connect",
    "https://evil.example/probe.example.test",
    "https://other.example.test/connect",
    "https://probe.example.test@evil.example/",
    "https://anna@probe.example.test/",
    "https://anna:x@probe.example.test/",
    "https://@probe.example.test/",
    "https://evil.example\\@probe.example.test/",
    "https://probe.example.test\\.evil.example/",
    "https://probe.example.test./connect",
    "https://probe.example.test:x/connect",
    "https://probe.example.test/con\nnect",
    "https://probe.example.test/con\tnect",
    "https://probe.example.test/a b",
    "https://probe.example.test/\x7f",
    "https://probe.example.test/\u202egnp",
    "https://pröbe.example.test/",
    " https://probe.example.test/",
    "https://probe.example.test/ ",
    "https:/probe.example.test/",
    "https:///probe.example.test/",
    "//probe.example.test/connect",
    "/connect",
    "probe.example.test/connect",
    "javascript:alert(1)//https://probe.example.test/",
    "data:text/html,https://probe.example.test/",
    "HTTPS//probe.example.test",
    "",
]


@pytest.mark.concept("MF-41")
@pytest.mark.parametrize("address", LOOK_ALIKES)
def test_any_other_address_is_no_link(world: World, probe: StandInModule, address: str) -> None:
    catalogue(world, extra=(surface("other", TARGET, title="Anderes"),))
    cache: RegistryCache = create_app(world.settings, transport=world.net).state.registry
    module = cache.get().module(MODULE)
    assert module is not None and cache.catalog is not None
    found = cache.catalog.get()
    assert own_link(found, module, f"{OWN}/connect") is not None
    assert own_link(found, module, f"{OWN}:443/connect") is not None
    assert own_link(found, module, address) is None


@pytest.mark.concept("MF-41")
@pytest.mark.parametrize("value", [None, 7, True, ["https://probe.example.test/"]])
def test_what_is_no_text_is_no_link(world: World, probe: StandInModule, value: object) -> None:
    cache: RegistryCache = create_app(world.settings, transport=world.net).state.registry
    module = cache.get().module(MODULE)
    assert module is not None and cache.catalog is not None
    assert own_link(cache.catalog.get(), module, value) is None
    assert own_link(None, module, f"{OWN}/") is None
    only_me = parse_services(json.dumps(catalog_doc(PROBE)).encode())
    assert own_link(only_me, module, f"{OWN}/") is None


@pytest.mark.concept("MF-41")
def test_an_address_elsewhere_stays_text_on_the_page(browser: Open, probe: StandInModule) -> None:
    probe.items[(ANNA, "parts")] = [
        entry("a", "delete", name="Lager", address="https://evil.example/connect")
    ]
    main = shown(browser())
    assert "https://evil.example/connect" in main.get_text()
    assert not [a for a in main.select("a") if "evil" in str(a.get("href"))]


# -- "Konto" ------------------------------------------------------------------------------


@pytest.mark.concept("WORK-P28")
def test_the_account_page_shows_the_id_of_the_person(browser: Open) -> None:
    client = browser()
    doc = BeautifulSoup(client.get("/account").text, "html.parser")
    rows = {dt.get_text(): dt.find_next("dd") for dt in doc.select("dl[data-me-profile] dt")}
    found = rows["Kennung des Kontos"]
    assert found is not None and found.get_text() == ANNA
