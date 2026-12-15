"""Correction and deletion per module (`/data/{module_name}`, MF-32, ME-11, ME-37).

Every category shows one of three forms: the person deletes it herself after a
fresh sign-in and a pattern 5 confirmation and gets the module's receipt; the
module registers a request and the area shows the prepared text with the
installation's contact; or the data is kept for the stated reason. Where the
module offers no route, the area guides to a request and sends nothing itself.
Stand-in modules only, not a live system.
"""

from __future__ import annotations

import copy
import json
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_contract_v2 import catalog_doc, declaration, me_entry
from test_fresh_login import age, fresh_sign_in, step_up_link
from test_shell_pages import surface
from value_checks import assert_values_absent

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, sign_in
from standins.erasure import ErasureModule
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub
CONTACT = {"name": "Datenschutz Musterfirma", "mail": "datenschutz@musterfirma.example"}

CATEGORIES: dict[str, tuple[dict[str, str], str]] = {
    "memory": ({"de": "Gedächtnis", "en": "Memory"}, "self"),
    "notes": ({"de": "Notizen", "en": "Notes"}, "self"),
    "messages": ({"de": "Nachrichten", "en": "Messages"}, "request"),
    "usage": ({"de": "Nutzung", "en": "Usage"}, "none"),
}


def _declaration(module: str, exposes: str, title: str) -> dict[str, Any]:
    raw = declaration()
    raw["module"] = module
    raw["exposes"] = exposes
    raw["title"] = {"de": title, "en": title}
    raw["data"] = {
        "summary": "/api/me/data/summary",
        "export": "/api/me/data/export",
        "erasure": "self",
        "categories": [
            {"id": "memory", "erasure": "self", "erasure_endpoint": "/api/me/data/memory/erase"},
            {"id": "notes", "erasure": "self", "erasure_endpoint": "/api/me/data/notes/erase"},
            {
                "id": "messages",
                "erasure": "request",
                "erasure_endpoint": "/api/me/data/messages/erasure-request",
            },
            {"id": "usage", "erasure": "none"},
        ],
    }
    return raw


def _connect(world: World, *, contact: dict[str, str] | None) -> dict[str, ErasureModule]:
    """Two modules of version 2 with the categories above, wired into the area."""
    modules = {
        "papaia-probe": ErasureModule(world.idp, "papaia-probe", copy.deepcopy(CATEGORIES)),
        "papaia-notes": ErasureModule(
            world.idp, "papaia-notes", copy.deepcopy(CATEGORIES), prefix="nrc"
        ),
    }
    world.net.add("probe-api", modules["papaia-probe"].app())
    world.net.add("notes-api", modules["papaia-notes"].app())
    for m in modules.values():
        m.counts[(ANNA, "notes")] = 4
        m.counts[(ANNA, "memory")] = 2
        m.counts[(ANNA, "messages")] = 7
        m.counts[(ANNA, "usage")] = 12
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"] += [
        _declaration("papaia-probe", "probe.me", "Probe"),
        _declaration("papaia-notes", "notes.me", "Notizbuch"),
    ]
    path.write_text(json.dumps(raw), encoding="utf-8")
    doc = catalog_doc(
        me_entry("probe.me", "http://probe-api:8443/api/me", "papaia-probe"),
        me_entry("notes.me", "http://notes-api:8443/api/me", "papaia-notes"),
    )
    if contact is not None:
        doc["branding"] = {"name": "Musterfirma", "contact": contact}
    (world.config_dir / "platform").mkdir()
    (world.config_dir / "platform" / "services.json").write_text(json.dumps(doc), "utf-8")
    return modules


@pytest.fixture
def probes(world: World) -> dict[str, ErasureModule]:
    return _connect(world, contact=CONTACT)


@pytest.fixture
def anna(world: World, probes: dict[str, ErasureModule]) -> Any:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        yield c


FIELDS = ("Anzahl", "Wozu", "Aufbewahrung", "Löschen", "Berichtigung")
LINE_FIELDS = {"retention": "Aufbewahrung", "deletion": "Löschen", "correction": "Berichtigung"}


def rows(page: str) -> dict[str, list[str]]:
    """Per category of the module's page: count, purpose, retention, deletion, correction.

    A field the page states once below the table for every category is folded back into
    each row, so the position of a field does not depend on which columns are shown.
    """
    doc = BeautifulSoup(page, "html.parser")
    table = doc.select_one("main table.pk-table")
    assert table is not None
    heads = [th.get_text(strip=True) for th in table.select("thead th")][1:]
    lines = {}
    for p in doc.select("main p[data-me-line]"):
        field = LINE_FIELDS[str(p["data-me-line"])]
        lines[field] = " ".join(p.get_text(" ", strip=True).split()).removeprefix(f"{field}: ")
    out: dict[str, list[str]] = {}
    for tr in table.select("tbody tr"):
        th = tr.select_one("th")
        assert th is not None
        cells = dict(
            zip(
                heads,
                (" ".join(td.get_text(" ", strip=True).split()) for td in tr.select("td")),
                strict=True,
            )
        )
        cells |= lines
        out[th.get_text(strip=True)] = [cells[f] for f in FIELDS]
    return out


def erase(client: TestClient, module: str, category: str, **extra: str) -> Any:
    path = f"/data/{module}/{category}/erase"
    data = {"csrf_token": csrf(client, path), "_confirmed": "yes", **extra}
    return client.post(path, data=data)


def request_form(client: TestClient, module: str, category: str, **extra: str) -> Any:
    path = f"/data/{module}/{category}/request"
    data = {"csrf_token": csrf(client, path), "kind": "erasure", **extra}
    return client.post(path, data=data)


# -- ME-11-A1: per category the form of deletion with its reason --------------------------


@pytest.mark.concept("ME-11-A1")
def test_the_module_page_shows_the_form_of_deletion_per_category(anna: TestClient) -> None:
    r = anna.get("/data/papaia-probe")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    shown = rows(r.text)
    assert set(shown) == {"Gedächtnis", "Notizen", "Nachrichten", "Nutzung"}
    assert shown["Notizen"][0] == "4"
    assert "Sie können diese Daten selbst löschen." in shown["Notizen"][3]
    assert (
        "Diese Daten löscht die Ansprechstelle für Datenschutz auf Antrag."
        in shown["Nachrichten"][3]
    )
    # Kept by the retention rule, no action; the retention stands in its own column.
    assert shown["Nutzung"][2] == "Bis Sie löschen."
    assert shown["Nutzung"][3] == (
        "Wird nach der Aufbewahrungsregel aufbewahrt; nicht auf Antrag löschbar."
    )
    lead = BeautifulSoup(r.text, "html.parser").select_one("main .pk-lead")
    assert lead is not None and lead.get_text(strip=True).endswith("berichtigen oder löschen.")
    doc = BeautifulSoup(r.text, "html.parser")
    links = {a["href"] for a in doc.select("main a[href]")}
    assert "/data/papaia-probe/notes/erase" in links
    assert "/data/papaia-probe/messages/request?kind=erasure" in links
    assert not [
        h for h in links if "/usage/erase" in str(h) or "usage/request?kind=erasure" in str(h)
    ]
    # Memory is deleted on its own page, not by a second way (ME-11, KE-04).
    assert "/memory" in links
    assert "/data/papaia-probe/memory/erase" not in links


def test_an_empty_category_offers_no_delete_button(
    probes: dict[str, ErasureModule], anna: TestClient
) -> None:
    """Nothing kept: the way of deletion is named, the red button is not shown."""
    probes["papaia-probe"].counts[(ANNA, "notes")] = 0
    r = anna.get("/data/papaia-probe")
    shown = rows(r.text)
    assert shown["Notizen"][0] == "0"
    assert "Sie können diese Daten selbst löschen." in shown["Notizen"][3]
    doc = BeautifulSoup(r.text, "html.parser")
    assert doc.select_one('main a[href="/data/papaia-probe/notes/erase"]') is None


@pytest.mark.concept("ME-11-A1")
def test_the_overview_leads_to_the_page_of_each_module(anna: TestClient) -> None:
    doc = BeautifulSoup(anna.get("/data").text, "html.parser")
    links = {a["href"] for a in doc.select("main a[href]")}
    assert {"/data/papaia-probe", "/data/papaia-notes", "/data/flow"} <= links


# -- ME-11-A2: delete a category oneself, with a receipt and a journal entry ---------------


@pytest.mark.concept("ME-11-A2")
def test_deleting_a_category_asks_first_and_shows_the_count(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    r = anna.get("/data/papaia-probe/notes/erase")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    dialog = doc.select_one("dialog")
    assert dialog is not None
    assert "4" in dialog.get_text() and "Notizen" in dialog.get_text()
    # Default focus on "Abbrechen" (pattern 5); the delete button is the danger variant.
    assert dialog.select_one("[autofocus]").get_text(strip=True) == "Abbrechen"  # type: ignore[union-attr]
    assert dialog.select_one('[data-pk-variant="danger"]') is not None
    # Without the dialog's confirmation nothing is sent.
    path = "/data/papaia-probe/notes/erase"
    r = anna.post(path, data={"csrf_token": csrf(anna, path)})
    assert r.status_code == 303 and r.headers["location"] == path
    assert probes["papaia-probe"].writes() == []


@pytest.mark.concept("ME-11-A2", "MF-32")
def test_a_deletion_answers_a_receipt_per_module_and_the_journal_holds_it(
    anna: TestClient, probes: dict[str, ErasureModule], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    for name in ("papaia-probe", "papaia-notes"):
        r = erase(anna, name, "notes")
        assert r.status_code == 303, r.text
        assert r.headers["location"] == f"/data/{name}"
    receipts = {}
    for name, module in probes.items():
        # The journal of each module holds exactly the one deletion with its receipt.
        (entry,) = module.journal
        assert entry["sub"] == ANNA and entry["category"] == "notes" and entry["deleted"] == 4
        receipts[name] = entry["receipt_id"]
        page = anna.get(f"/data/{name}").text
        doc = BeautifulSoup(page, "html.parser")
        status = doc.select_one('[role="status"]')
        assert status is not None
        assert " ".join(status.get_text(" ", strip=True).split()) == (
            f"4 Notizen gelöscht. Kennung: {entry['receipt_id']}"
        )
        # The overview shows 0 for the category afterwards.
        assert rows(page)["Notizen"][0] == "0"
    assert receipts["papaia-probe"] != receipts["papaia-notes"]
    # One audit row per deletion with the correlation id the module received.
    deletes = [r for r in audit_rows(caplog) if r.get("operation") == "me.erase"]
    assert len(deletes) == 2  # noqa: PLR2004
    sent = {m.journal[0]["correlation_id"] for m in probes.values()}
    assert {r["correlation_id"] for r in deletes} == sent
    for row in deletes:
        assert (
            row["effect"] == "delete"
            and row["result"] == "allowed"
            and row["detail"] == {"count": 4}
        )
        assert_values_absent(row, ("Notizen",))


@pytest.mark.concept("ME-11-A2")
def test_the_receipt_is_shown_once(anna: TestClient) -> None:
    erase(anna, "papaia-probe", "notes")
    assert "Kennung: rcpt-0001" in anna.get("/data/papaia-probe").text
    assert "Kennung: rcpt-0001" not in anna.get("/data/papaia-probe").text


@pytest.mark.concept("ME-11-A2", "ME-33")
def test_an_old_sign_in_asks_for_a_fresh_one_and_sends_nothing(
    anna: TestClient,
    world: World,
    probes: dict[str, ErasureModule],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO", logger="papaia.audit")
    age(anna, 600)
    r = erase(anna, "papaia-probe", "notes")
    assert r.status_code == 200
    assert "Bestätigen Sie, dass Sie es sind" in r.text or "step-up" in r.text
    assert probes["papaia-probe"].writes() == []
    denied = [x for x in audit_rows(caplog) if x.get("operation") == "data_erase"]
    assert [x["result"] for x in denied] == ["denied"]
    # After the fresh sign-in the person is back at the confirmation of exactly this
    # category, and the deletion runs only when she confirms again.
    back = fresh_sign_in(anna, world, step_up_link(r.text))
    location = back.headers["location"]
    assert urlsplit(location).path == "/data/papaia-probe/notes/erase"
    assert probes["papaia-probe"].writes() == []
    ticket = parse_qs(urlsplit(location).query)["ticket"][0]
    assert f'value="{ticket}"' in anna.get(location).text
    r = erase(anna, "papaia-probe", "notes", ticket=ticket)
    assert r.status_code == 303
    assert len(probes["papaia-probe"].journal) == 1
    # The same confirmation never runs twice.
    r = erase(anna, "papaia-probe", "notes", ticket=ticket)
    assert r.status_code == 303
    assert len(probes["papaia-probe"].journal) == 1


@pytest.mark.concept("ME-11-A2", "ME-33-A2")
def test_the_modules_own_check_of_the_sign_in_is_the_control(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    probes["papaia-probe"].step_up_window = 0
    age(anna, 30)
    r = erase(anna, "papaia-probe", "notes")
    assert r.status_code == 200
    assert "/auth/step-up?" in r.text
    assert probes["papaia-probe"].journal == []


@pytest.mark.concept("MF-32")
def test_a_receipt_outside_the_contract_is_not_shown_as_done(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    probes["papaia-probe"].raw_receipt = {"receipt_id": "rcpt-1", "mode": "self"}
    r = erase(anna, "papaia-probe", "notes")
    assert r.status_code == 303
    page = anna.get("/data/papaia-probe").text
    assert "gelöscht. Kennung" not in page
    assert "Probe ist gerade nicht erreichbar" in page


# -- ME-11-A3: a request registered in the module, with the text to send ------------------


@pytest.mark.concept("ME-11-A3")
def test_a_request_is_registered_and_the_text_is_prepared(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    page = anna.get("/data/papaia-probe/messages/request?kind=erasure")
    assert page.status_code == 200
    assert "Löschung beantragen" in page.text
    assert probes["papaia-probe"].writes() == []
    r = request_form(anna, "papaia-probe", "messages", note="Bitte auch Anhänge.")
    assert r.status_code == 303
    (entry,) = probes["papaia-probe"].journal
    assert entry["kind"] == "erasure" and entry["note"] == "Bitte auch Anhänge."
    assert entry["state"] == "registered"
    doc = BeautifulSoup(anna.get("/data/papaia-probe").text, "html.parser")
    text = doc.select_one("textarea#request-text")
    assert text is not None
    body = text.get_text()
    assert "Nachrichten" in body and "Probe" in body and entry["receipt_id"] in body
    assert PEOPLE["anna"].name in body
    assert any(ch.isdigit() for ch in body.split("Datum:")[1][:12])
    assert CONTACT["name"] in doc.get_text()
    mail = doc.select_one('a[href^="mailto:"]')
    assert mail is not None
    target = urlsplit(str(mail["href"]))
    assert target.path == CONTACT["mail"]
    assert unquote(parse_qs(target.query)["body"][0]) == body
    # The area itself sends nothing besides the one registration.
    assert len(probes["papaia-probe"].writes()) == 1


@pytest.mark.concept("ME-11-A3", "MF-32")
def test_a_correction_is_requested_the_same_way(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    r = request_form(anna, "papaia-probe", "messages", kind="rectification")
    assert r.status_code == 303
    assert probes["papaia-probe"].journal[0]["kind"] == "rectification"
    body = BeautifulSoup(anna.get("/data/papaia-probe").text, "html.parser").select_one(
        "textarea#request-text"
    )
    assert body is not None and "Berichtigung" in body.get_text()


@pytest.mark.concept("ME-11-A3")
def test_without_a_route_in_the_module_the_request_is_guided_and_nothing_is_sent(
    anna: TestClient, world: World
) -> None:
    before = len(world.flow.seen)
    r = anna.get("/data/flow/settings/request?kind=erasure")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    text = doc.select_one("textarea#request-text")
    assert text is not None and "Einstellungen" in text.get_text() and "Abläufe" in text.get_text()
    assert "Antragskennung" not in text.get_text()
    assert doc.select_one('a[href^="mailto:datenschutz@musterfirma.example"]') is not None
    assert not [s for s in world.flow.seen[before:] if s.method != "GET"]
    # No form posts anything to the module.
    assert not doc.select('form[method="post"][action*="/request"]')


# -- ME-11-A4: no contact in the installation -----------------------------------------------


@pytest.mark.concept("ME-11-A4")
def test_without_a_contact_the_page_says_so(world: World) -> None:
    _connect(world, contact=None)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        page = c.get("/data/flow/settings/request?kind=erasure").text
        request_form(c, "papaia-probe", "messages")
        after = c.get("/data/papaia-probe").text
    for text in (page, after):
        assert (
            "Keine Ansprechstelle hinterlegt; fragen Sie die Person, die diese Installation" in text
        )
        assert "mailto:" not in text


# -- validation and rights at the boundary ---------------------------------------------------


@pytest.mark.concept("ME-32", "MF-32")
@pytest.mark.parametrize(
    "path",
    [
        "/data/unknown",
        "/data/files",  # the module refuses the person: not shown anywhere
        "/data/papaia-probe/unknown/erase",
        "/data/papaia-probe/usage/erase",  # kept: no deletion route
        "/data/papaia-probe/messages/erase",  # a request, not a deletion
        "/data/papaia-probe/memory/erase",  # deleted on its own page
        "/data/papaia-probe/usage/request?kind=erasure",
        "/data/papaia-probe/messages/request?kind=other",
        "/data/papaia-probe/Notes/erase",
    ],
)
def test_unknown_or_unfit_addresses_are_not_found(anna: TestClient, path: str) -> None:
    assert anna.get(path).status_code == 404


@pytest.mark.concept("MF-32")
def test_posts_to_unfit_categories_send_nothing(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    for module, category in (("papaia-probe", "usage"), ("papaia-probe", "memory")):
        path = f"/data/{module}/{category}/erase"
        token = csrf(anna, "/data/papaia-probe")
        assert anna.post(path, data={"csrf_token": token, "_confirmed": "yes"}).status_code == 404
    token = csrf(anna, "/data/papaia-probe")
    r = anna.post("/data/papaia-probe/notes/request", data={"csrf_token": token, "kind": "erasure"})
    assert r.status_code == 404
    assert probes["papaia-probe"].writes() == []


@pytest.mark.concept("MF-32", "ME-35-A2")
@pytest.mark.parametrize(
    "extra",
    [
        {"csrf_token": "wrong"},
        {"unknown": "x"},
        {"note": "x" * 2001},
        {"kind": "erasure\u0000"},
        {"note": "Text mit \u0007 Steuerzeichen"},
    ],
    ids=["csrf", "unknown-field", "note-too-long", "kind-nul", "control"],
)
def test_a_malformed_request_form_is_refused(
    anna: TestClient, probes: dict[str, ErasureModule], extra: dict[str, str]
) -> None:
    r = request_form(anna, "papaia-probe", "messages", **extra)
    assert r.status_code in (403, 422), r.status_code
    assert probes["papaia-probe"].writes() == []


@pytest.mark.concept("MF-32", "ME-35-A2")
def test_a_malformed_erase_form_is_refused(
    anna: TestClient, probes: dict[str, ErasureModule]
) -> None:
    assert erase(anna, "papaia-probe", "notes", csrf_token="wrong").status_code == 403  # noqa: PLR2004
    assert erase(anna, "papaia-probe", "notes", extra="x").status_code == 403  # noqa: PLR2004
    assert probes["papaia-probe"].writes() == []


@pytest.mark.concept("ME-32")
def test_another_person_deletes_only_her_own_data(
    world: World, probes: dict[str, ErasureModule]
) -> None:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "ben")
        assert erase(c, "papaia-probe", "notes").status_code == 303  # noqa: PLR2004
    (entry,) = probes["papaia-probe"].journal
    assert entry["sub"] == PEOPLE["ben"].sub and entry["deleted"] == 0
    assert probes["papaia-probe"].counts[(ANNA, "notes")] == 4  # noqa: PLR2004


@pytest.mark.concept("ME-09-A3", "MF-32")
def test_a_stopped_module_is_named_and_offers_nothing(anna: TestClient) -> None:
    for path in ("/data/docs", "/data/docs/settings/erase"):
        r = anna.get(path)
        assert r.status_code == 503  # noqa: PLR2004
        assert "Dokumente ist gerade nicht erreichbar." in r.text
        assert "/erase" not in BeautifulSoup(r.text, "html.parser").select_one("main").decode()  # type: ignore[union-attr]


# -- the overview: one table per module, equal values once (ME-11-A1) ----------------------

# A module of business records in the shape of a CRM: six categories, none deleted on
# request, all kept by the same rule (synthetic).
CRM: dict[str, tuple[dict[str, str], str]] = {
    cid: ({"de": de, "en": en}, "none")
    for cid, de, en in (
        ("accounts", "Firmen", "Accounts"),
        ("contacts", "Kontakte", "Contacts"),
        ("opportunities", "Verkaufschancen", "Opportunities"),
        ("calls", "Anrufe", "Calls"),
        ("tasks", "Aufgaben", "Tasks"),
        ("notes", "Notizen", "Notes"),
    )
}


def _connect_crm(world: World, *, opens_in: str | None = None) -> ErasureModule:
    """A third module next to the two of `_connect`, declaring `erasure: none` throughout;
    with `opens_in` the catalog also names its own surface (https://crm.example.test/)."""
    crm = ErasureModule(world.idp, "papaia-crm", copy.deepcopy(CRM), prefix="crm")
    world.net.add("crm-api", crm.app())
    for n, cid in enumerate(CRM, start=1):
        crm.counts[(ANNA, cid)] = n
    raw_declaration = _declaration("papaia-crm", "crm.me", "CRM")
    raw_declaration["data"] = {
        "summary": "/api/me/data/summary",
        "export": "/api/me/data/export",
        "erasure": "none",
        "categories": [{"id": cid, "erasure": "none"} for cid in CRM],
    }
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["modules"].append(raw_declaration)
    path.write_text(json.dumps(raw), encoding="utf-8")
    services = world.config_dir / "platform" / "services.json"
    doc = json.loads(services.read_text(encoding="utf-8"))
    doc["services"].append(me_entry("crm.me", "http://crm-api:8443/api/me", "papaia-crm"))
    if opens_in is not None:
        doc["services"].append(surface("crm", "CRM", 40, [], opens_in=opens_in))
    services.write_text(json.dumps(doc), "utf-8")
    return crm


@pytest.fixture
def overview(world: World, probes: dict[str, ErasureModule]) -> BeautifulSoup:
    """'Meine Daten' with the two probe modules and the CRM."""
    _connect_crm(world)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        r = c.get("/data")
    assert r.status_code == 200
    return BeautifulSoup(r.text, "html.parser")


def _module_card(doc: BeautifulSoup, module: str) -> Any:
    card = doc.select_one(f'article.pk-card[aria-labelledby="data-{module}"]')
    assert card is not None, module
    return card


def _table(card: Any) -> tuple[list[str], list[list[str]], list[str]]:
    """Column headers, rows (row header first) and the lines below the table of a card."""
    table = card.select_one("table.pk-table")
    assert table is not None
    head = [th.get_text(strip=True) for th in table.select("thead th")]
    body = [
        [" ".join(c.get_text(" ", strip=True).split()) for c in tr.select("th, td")]
        for tr in table.select("tbody tr")
    ]
    lines = [p.get_text(" ", strip=True) for p in card.select("p[data-me-line]")]
    return head, body, lines


@pytest.mark.concept("ME-11-A1", "MF-30")
def test_the_overview_shows_one_accessible_table_per_module(overview: BeautifulSoup) -> None:
    lead = overview.select_one("main .pk-lead")
    assert lead is not None
    assert lead.get_text(strip=True).endswith(
        "Von hier aus exportieren Sie sie und sehen, was Sie damit tun können."
    )
    for module, title in (("papaia-probe", "Probe"), ("papaia-crm", "CRM")):
        card = _module_card(overview, module)
        box = card.select_one("details > .pk-card-body > .pk-stack > div.pk-table-scroll")
        assert box is not None and box["tabindex"] == "0"
        assert box["aria-label"] == f"Daten in {title}"
        table = box.select_one("table.pk-table")
        assert table.select_one("caption").get_text(strip=True) == f"Daten in {title}"
        heads = table.select("thead th")
        assert [th["scope"] for th in heads] == ["col"] * len(heads)
        assert heads[0].get_text(strip=True) == "Datenart"
        assert "pk-num" in heads[1]["class"]
        for tr in table.select("tbody tr"):
            assert tr.select_one("th")["scope"] == "row"
            assert "pk-num" in tr.select("td")[0]["class"]
        # The description list per category is gone.
        assert card.select("dl") == []


@pytest.mark.concept("ME-11-A1", "MF-30")
def test_every_module_on_my_data_is_closed_until_opened(overview: BeautifulSoup) -> None:
    """The page lists the modules by name; the name opens the module (native `details`)."""
    for module, title, count, action in (
        ("papaia-probe", "Probe", 4, ("Korrigieren oder löschen", "/data/papaia-probe")),
        ("papaia-crm", "CRM", 6, None),
    ):
        card = _module_card(overview, module)
        disclosure = card.find("details", recursive=False)
        assert disclosure is not None and disclosure.get("data-me-module") == ""
        assert not disclosure.has_attr("open")
        # The whole head row is the summary: the module's name (its h3) and a chevron.
        summary = disclosure.find("summary", recursive=False)
        assert summary is not None and summary["class"] == ["pk-card-head"]
        h3 = summary.find("h3", recursive=False)
        assert h3 is not None and h3.get_text(strip=True) == title
        assert h3["id"] == card["aria-labelledby"]
        assert summary.select_one('svg[data-pk-symbol="chevron-down"][aria-hidden="true"]')
        assert summary.get_text(strip=True) == title
        # No link in the summary; the action and the table sit in the opened part.
        assert summary.select("a, button") == []
        body = disclosure.find("div", class_="pk-card-body", recursive=False)
        assert body is not None
        assert len(body.select("table.pk-table tbody tr")) == count
        links = [(a.get_text(strip=True), a["href"]) for a in body.select("a.pk-btn")]
        assert links == ([action] if action else [])
        assert [c for c in card.find_all(recursive=False) if c.name != "details"] == []
    # A module that does not answer has nothing to open; its state stays in view.
    docs = overview.select_one('article.pk-card[aria-labelledby="data-docs"]')
    assert docs is not None and docs.select("details") == []
    assert docs.select_one(".pk-card-status") is not None


def _crm_client(world: World, *, opens_in: str | None = None) -> tuple[TestClient, ErasureModule]:
    """The area with the probe modules and the CRM, and the CRM's stand-in."""
    crm = _connect_crm(world, opens_in=opens_in)
    app = create_app(world.settings, transport=world.net)
    return TestClient(app, base_url=PUBLIC_URL, follow_redirects=False), crm


@pytest.mark.concept("ME-11-A1")
def test_business_records_show_only_kind_count_and_purpose(overview: BeautifulSoup) -> None:
    """Business records (every category `none`) show the table and nothing below it."""
    head, body, lines = _table(_module_card(overview, "papaia-crm"))
    assert head == ["Datenart", "Anzahl", "Wozu"]
    assert [r[0] for r in body] == [
        "Firmen",
        "Kontakte",
        "Verkaufschancen",
        "Anrufe",
        "Aufgaben",
        "Notizen",
    ]
    assert body[2] == ["Verkaufschancen", "3", "Für die Arbeit."]
    assert lines == []


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_business_records_offer_neither_correction_nor_deletion(overview: BeautifulSoup) -> None:
    """A module with every category `none` keeps business records: the person edits them
    in the module itself; the area offers no request and, without a surface, no link."""
    card = _module_card(overview, "papaia-crm")
    text = card.get_text(" ", strip=True)
    for offer in ("Korrigieren", "Ansprechstelle", "selbst löschen", "beantragen", "öffnen"):
        assert offer not in text
    assert card.select("a[href]") == []


def _open_link(world: World, opens_in: str) -> tuple[Any, BeautifulSoup]:
    client, _crm = _crm_client(world, opens_in=opens_in)
    with client as c:
        sign_in(c, world.idp, "anna")
        doc = BeautifulSoup(c.get("/data").text, "html.parser")
    card = _module_card(doc, "papaia-crm")
    links = card.select("a[href]")
    assert len(links) == 1
    return links[0], doc


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_business_records_link_into_the_module_when_the_catalog_names_it(
    world: World, probes: dict[str, ErasureModule]
) -> None:
    link, doc = _open_link(world, "same_tab")
    assert (link.get_text(strip=True), link["href"]) == (
        "In CRM öffnen",
        "https://crm.example.test/",
    )
    # The kit's secondary button in the opened part of the card, in the same tab.
    assert link.find_parent("summary") is None
    assert link.find_parent("div", class_="pk-card-body") is not None
    assert (link["class"], link["data-pk-variant"]) == (["pk-btn"], "secondary")
    assert link.get("target") is None and link.get("rel") is None
    # A module with a deletion route keeps its way to correction and deletion.
    probe = _module_card(doc, "papaia-probe").select_one(".pk-card-body a.pk-btn")
    assert (probe.get_text(strip=True), probe["href"]) == (
        "Korrigieren oder löschen",
        "/data/papaia-probe",
    )


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_the_link_into_the_module_honours_a_new_tab(
    world: World, probes: dict[str, ErasureModule]
) -> None:
    link, _doc = _open_link(world, "new_tab")
    assert link["href"] == "https://crm.example.test/"
    assert link["target"] == "_blank"
    assert set(link["rel"]) >= {"noopener"}
    # The kit's hint for screen readers, as on a tile that opens a new tab.
    hint = link.select_one(".pk-sr-only")
    assert hint is not None and hint.get_text(strip=True) == "(öffnet in neuem Tab)"
    assert " ".join(link.get_text(" ", strip=True).split()) == "In CRM öffnen (öffnet in neuem Tab)"


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_values_that_differ_between_categories_are_columns(overview: BeautifulSoup) -> None:
    card = _module_card(overview, "papaia-probe")
    head, body, lines = _table(card)
    # Same retention for all four categories, a different deletion route per category.
    assert head == ["Datenart", "Anzahl", "Wozu", "Löschen"]
    assert lines == ["Aufbewahrung: Bis Sie löschen."]
    deletion = {r[0]: r[3] for r in body}
    assert deletion["Notizen"] == "Sie können diese Daten selbst löschen."
    assert deletion["Nachrichten"] == (
        "Diese Daten löscht die Ansprechstelle für Datenschutz auf Antrag."
    )
    assert deletion["Nutzung"] == (
        "Wird nach der Aufbewahrungsregel aufbewahrt; nicht auf Antrag löschbar."
    )
    action = card.select_one(".pk-card-body a.pk-btn")
    assert (action.get_text(strip=True), action["href"]) == (
        "Korrigieren oder löschen",
        "/data/papaia-probe",
    )


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_the_page_of_business_records_offers_neither_correction_nor_deletion(
    world: World, probes: dict[str, ErasureModule]
) -> None:
    client, _crm = _crm_client(world)
    with client as c:
        sign_in(c, world.idp, "anna")
        r = c.get("/data/papaia-crm")
    assert r.status_code == 200
    doc = BeautifulSoup(r.text, "html.parser")
    lead = doc.select_one("main .pk-lead")
    assert lead is not None
    assert lead.get_text(strip=True) == "Was CRM über Sie speichert, wozu und wie lange."
    heads = [th.get_text(strip=True) for th in doc.select("main table thead th")]
    assert heads == ["Datenart", "Anzahl", "Wozu"]
    assert doc.select("main p[data-me-line]") == []
    assert [tr["id"] for tr in doc.select("main table tbody tr")] == [f"c-{cid}" for cid in CRM]
    hrefs = [str(a["href"]) for a in doc.select("main a[href]")]
    assert not [h for h in hrefs if h.startswith("/data/papaia-crm/")]
    main = doc.select_one("main")
    assert main is not None and "beantragen" not in main.get_text()


@pytest.mark.concept("MF-32")
def test_business_records_refuse_every_request_and_send_nothing(
    world: World, probes: dict[str, ErasureModule]
) -> None:
    crm_paths = [
        "/data/papaia-crm/accounts/request?kind=rectification",
        "/data/papaia-crm/accounts/request?kind=erasure",
        "/data/papaia-crm/accounts/erase",
    ]
    client, crm = _crm_client(world)
    with client as c:
        sign_in(c, world.idp, "anna")
        for path in crm_paths:
            assert c.get(path).status_code == 404, path
        token = csrf(c, "/data/papaia-crm")
        for kind in ("rectification", "erasure"):
            r = c.post(
                "/data/papaia-crm/accounts/request", data={"csrf_token": token, "kind": kind}
            )
            assert r.status_code == 404
        r = c.post(
            "/data/papaia-crm/accounts/erase", data={"csrf_token": token, "_confirmed": "yes"}
        )
        assert r.status_code == 404
    assert crm.writes() == []


@pytest.mark.concept("ME-11-A1", "MF-32")
def test_the_module_page_keeps_columns_only_for_what_differs(anna: TestClient) -> None:
    doc = BeautifulSoup(anna.get("/data/papaia-probe").text, "html.parser")
    heads = [th.get_text(strip=True) for th in doc.select("main table thead th")]
    # Same retention for all four; deletion and correction differ (memory has its own page).
    assert heads == ["Datenart", "Anzahl", "Wozu", "Löschen", "Berichtigung"]
    lines = [
        " ".join(p.get_text(" ", strip=True).split()) for p in doc.select("main p[data-me-line]")
    ]
    assert lines == ["Aufbewahrung: Bis Sie löschen."]
    notes = doc.select_one("main tr#c-notes")
    assert notes is not None
    button = notes.select_one('a.pk-btn[data-pk-variant="danger"]')
    assert button is not None and button["href"] == "/data/papaia-probe/notes/erase"
