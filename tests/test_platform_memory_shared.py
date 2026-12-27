"""'Team und Unternehmen': shared entries, suggestions, editing and the second person.

Checked against the stand-in of the core service (`standins/platform_memory.py`).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from platform_memory_world import ANNA, BEN, FIELD, INSIDE, OTHER, SALES, connect
from test_a11y import check_page
from test_a11y_baseline import structure_problems
from test_platform_memory import HOSTILE, client_for, form_of, main_of, soup, submit, texts, words

from conftest import World, audit_rows, csrf
from standins.platform_memory import TOPICS, PlatformMemory, SharedEntry, Suggested, Team

TEAM = f"/memory/teams/{SALES.id}"


@pytest.fixture
def service(world: World) -> PlatformMemory:
    return connect(world)


@pytest.fixture
def anna(world: World, service: PlatformMemory) -> Iterator[TestClient]:
    yield from client_for(world, "anna")


@pytest.fixture
def ben(world: World, service: PlatformMemory) -> Iterator[TestClient]:
    yield from client_for(world, "ben")


def shared(service: PlatformMemory, start: str) -> SharedEntry:
    return next(v for v in reversed(service.versions) if v.text.startswith(start))


def last(service: PlatformMemory) -> Any:
    write = service.writes()[-1]
    return json.loads(write[4]) if write[4] else None


# -- everybody reads, everybody may suggest ---------------------------------------------


def test_the_page_shows_the_company_and_the_persons_teams_only(anna: TestClient) -> None:
    r = anna.get("/memory/shared")
    assert r.status_code == 200
    sections = main_of(r).select("[data-scope]")
    assert [words(s.select_one("h2")) for s in sections] == [
        "Unternehmen",
        "Vertrieb",
        "Innendienst",
    ]
    company, sales, inside = sections
    assert "Kundendaten nie in Beispielen verwenden." in words(company)
    assert "verbindlich" in words(company)
    assert "Gehört zu Vertrieb." in words(inside), "a team above is named, not its path"
    assert "Vertraulich" in words(sales)
    # The company is kept elsewhere, the teams by her.
    edit = [str(a["href"]) for a in main_of(r).select('a[href^="/memory/teams/"]')]
    assert edit == [f"/memory/teams/{t.id}" for t in (SALES, INSIDE, FIELD)]
    assert "Einkauf" not in words(main_of(r))


def test_a_member_reads_and_suggests_but_does_not_edit(
    ben: TestClient, service: PlatformMemory
) -> None:
    r = ben.get("/memory/shared")
    assert [words(h) for h in main_of(r).select("[data-scope] h2")] == ["Unternehmen", "Vertrieb"]
    assert main_of(r).select('a[href^="/memory/teams/"]') == []
    e = shared(service, "Preise")
    waiting = service.suggestions[1]
    token = csrf(ben, "/memory/mine/new")
    before = len(service.versions)
    for path in (
        TEAM,
        f"{TEAM}/new",
        f"{TEAM}/entries/{e.id}",
        f"{TEAM}/entries/{e.id}/history",
        f"{TEAM}/entries/{e.id}/withdraw",
        f"{TEAM}/suggestions/{waiting.id}",
        f"{TEAM}/suggestions/{waiting.id}/reject",
    ):
        assert ben.get(path).status_code == 404, path
    stamp = {"csrf_token": token, "_etag": e.etag, "_confirmed": "yes"}
    values = {"text": "x", "kind": "rule", "data_class": "internal"}
    for path, data in (
        (f"{TEAM}/new", {"csrf_token": token, **values}),
        (f"{TEAM}/entries/{e.id}", {"csrf_token": token, "_etag": e.etag, **values}),
        (f"{TEAM}/entries/{e.id}/withdraw", stamp),
        (f"{TEAM}/suggestions/{waiting.id}", {"csrf_token": token, **values}),
        (f"{TEAM}/suggestions/{waiting.id}/approve", {"csrf_token": token, "_confirmed": "yes"}),
        (f"{TEAM}/suggestions/{waiting.id}/reject", {"csrf_token": token, "_confirmed": "yes"}),
    ):
        assert ben.post(path, data=data).status_code == 404, path
    assert len(service.versions) == before and waiting in service.suggestions


@pytest.mark.parametrize("team", [OTHER.id, "company", "nowhere", "../../x", "a" * 80])
def test_a_team_one_does_not_keep_looks_like_none(anna: TestClient, team: str) -> None:
    page = anna.get(f"/memory/teams/{team}")
    assert page.status_code == 404
    assert "Einkauf" not in page.text


def test_a_suggestion_goes_to_the_company_or_a_team_and_can_be_taken_back(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = "/memory/shared/suggest"
    form = anna.get(f"{page}?team={INSIDE.id}")
    assert "Für das Team Innendienst" in words(main_of(form))
    assert "Bis dahin zählt er nicht." in words(main_of(form).select_one("[data-effect]"))
    assert main_of(form).select('[name="binding"], [name="data_class"]') == []
    data = {**form_of(form, page), "text": "Rückrufe binnen einer Stunde."}
    r = anna.post(page, data=data)
    assert (r.status_code, r.headers["location"]) == (303, "/memory/shared")
    assert last(service) == {"text": "Rückrufe binnen einer Stunde.", "kind": "rule"}
    new = service.suggestions[-1]
    assert (new.team, new.sub, new.source) == (INSIDE.id, ANNA, "member")
    # The same form again is the same suggestion.
    assert anna.post(page, data=data).status_code == 303
    assert len(service.suggestions) == 3
    shown = anna.get("/memory/shared")
    assert "Danke. Ihr Vorschlag ist unterwegs." in words(main_of(shown).select_one("#notice"))
    row = main_of(shown).select_one(f'[data-suggestions] [data-suggestion="{new.id}"]')
    assert "Regel · für das Team Innendienst · gesendet am" in words(row)
    back = f"/memory/shared/suggestions/{new.id}/withdraw"
    dialog = anna.get(back)
    assert words(main_of(dialog).select_one("[autofocus]")) == "Abbrechen"
    assert anna.post(back, data=form_of(dialog, back)).status_code == 303
    assert new not in service.suggestions
    assert "Zurückgenommen." in words(main_of(anna.get("/memory/shared")))


def test_nobody_takes_back_the_suggestion_of_another_person(
    anna: TestClient, service: PlatformMemory
) -> None:
    other = service.suggestions[1]
    path = f"/memory/shared/suggestions/{other.id}/withdraw"
    assert anna.get(path).status_code == 404
    data = {"csrf_token": csrf(anna, "/memory/mine/new"), "_confirmed": "yes"}
    assert anna.post(path, data=data).status_code == 404
    assert other in service.suggestions


@pytest.mark.parametrize("team", [OTHER.id, FIELD.id, "x/y"])
def test_one_suggests_only_where_one_belongs(
    anna: TestClient, service: PlatformMemory, team: str
) -> None:
    page = "/memory/shared/suggest"
    assert anna.get(page, params={"team": team}).status_code == 404
    data = {**form_of(anna.get(page), page), "text": "x", "team": team}
    assert anna.post(page, data=data).status_code == 404
    assert service.writes() == []


def test_without_shared_entries_the_company_part_is_left_out(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.company = False
    r = anna.get("/memory/shared")
    assert main_of(r).select('[data-scope="company"]') == []
    assert anna.get("/memory/shared/suggest").status_code == 404
    service.teams = []
    r = anna.get("/memory/shared")
    assert "Für Sie gibt es noch keine gemeinsamen Einträge." in words(main_of(r))


# -- refusals of shared texts -----------------------------------------------------------


@pytest.mark.parametrize("page", ["/memory/shared/suggest", f"{TEAM}/new"])
@pytest.mark.parametrize(
    ("text", "status", "where", "said"),
    [
        ("Der Kollege M. ist langsam.", 422, "#text-error", "nicht einzelne Menschen"),
        (f"Das {TOPICS['secret']} lautet 1234.", 422, "#text-error", "Kennwort"),
        ("Bitte [[no-check]] beachten.", 503, "#notice", "Der Text kann gerade nicht geprüft"),
        ("Un\u200bsichtbar.", 422, "#text-error", "Zeichen, die man nicht sieht"),
        ("", 422, "#text-error", "Bitte geben Sie einen Satz ein."),
    ],
)
def test_a_refused_shared_text_stays_with_its_reason(  # noqa: PLR0913, PLR0917
    anna: TestClient,
    service: PlatformMemory,
    page: str,
    text: str,
    status: int,
    where: str,
    said: str,
) -> None:
    before = (len(service.versions), len(service.suggestions))
    r = submit(anna, page, text=text)
    assert r.status_code == status
    assert said in words(main_of(r).select_one(where))
    assert form_of(r, page)["text"] == text
    assert (len(service.versions), len(service.suggestions)) == before


def test_the_same_form_goes_through_once_the_check_is_back(
    anna: TestClient, service: PlatformMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = f"{TEAM}/new"
    r = submit(anna, page, text="Bitte [[no-check]] beachten.")
    assert r.status_code == 503
    monkeypatch.setattr(service, "_judge_shared", lambda _text: None)
    assert anna.post(page, data=form_of(r, page)).status_code == 303
    assert len([v for v in service.versions if "[[no-check]]" in v.text]) == 1


def test_as_much_as_the_service_keeps_for_a_team_is_shown(
    anna: TestClient, service: PlatformMemory
) -> None:
    """Up to 200 suggestions of each of three sources wait for one team."""
    for source in ("member", "change", "gathered"):
        service.suggestions += [
            Suggested(SALES.id, BEN, "ü" * 500, source=source) for _ in range(200)
        ]
    r = anna.get(TEAM)
    assert r.status_code == 200
    waiting = [s for s in service.suggestions if s.team == SALES.id]
    assert len(main_of(r).select("[data-suggestion]")) == len(waiting) >= 600


def test_no_room_for_a_shared_entry_or_a_suggestion(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.versions += [SharedEntry(SALES.id, "x" * 499) for _ in range(20)]
    r = submit(anna, f"{TEAM}/new", text="Passt nicht mehr.")
    assert r.status_code == 422
    assert "Für diesen Eintrag ist kein Platz mehr." in words(main_of(r).select_one("#notice"))
    service.max_suggestions = 1
    r = submit(anna, "/memory/shared/suggest", text="Einer zu viel.")
    assert r.status_code == 422
    assert "Im Moment warten zu viele Vorschläge." in words(main_of(r).select_one("#notice"))


# -- keeping a team ---------------------------------------------------------------------


def test_an_editor_adds_an_entry_that_counts_at_once(
    anna: TestClient, service: PlatformMemory
) -> None:
    page = f"{TEAM}/new"
    form = anna.get(page)
    assert "in jedem Gespräch aller in Vertrieb" in words(main_of(form).select_one("[data-effect]"))
    r = submit(anna, page, text="Muster schicken wir gratis.", binding="on", data_class="public")
    assert (r.status_code, r.headers["location"]) == (303, TEAM)
    assert last(service) == {
        "text": "Muster schicken wir gratis.",
        "kind": "rule",
        "binding": True,
        "data_class": "public",
    }
    assert "Muster schicken wir gratis." in [e["text"] for e in service.known(BEN, "chat")[0]]
    shown = anna.get(TEAM)
    assert "Gespeichert. Das zählt ab der nächsten Nachricht." in words(main_of(shown))
    assert "4 von 100 Einträgen, 129 von 10.000 Zeichen" in words(main_of(shown))


def test_only_a_rule_can_be_binding(anna: TestClient, service: PlatformMemory) -> None:
    r = submit(anna, f"{TEAM}/new", text="Der Hof ist grün.", kind="fact", binding="on")
    assert r.status_code == 422
    assert "Verbindlich kann nur eine Regel sein" in words(main_of(r).select_one("#binding-error"))
    link = main_of(r).select_one('#error-summary a[href="#binding"]')
    assert link is not None and main_of(r).select_one("#binding") is not None
    assert service.writes() == []


def test_changing_an_entry_keeps_its_history(anna: TestClient, service: PlatformMemory) -> None:
    e = shared(service, "Angebote")
    page = f"{TEAM}/entries/{e.id}"
    r = submit(anna, page, text="Angebote enden mit Liefertermin und Gruß.")
    assert (r.status_code, r.headers["location"]) == (303, TEAM)
    assert service.writes()[-1][3]["if-match"] == f'"{e.id}-1"'
    h = anna.get(f"{page}/history")
    rows = [words(li) for li in main_of(h).select("[data-version]")]
    assert len(rows) == 2
    assert "Fassung 2 · zählt jetzt" in rows[0] and "von Ihnen" in rows[0]
    assert "Fassung 1" in rows[1] and "von einer anderen Person" in rows[1]
    assert BEN not in h.text and ANNA not in main_of(h).decode()


def test_the_history_opens_where_a_version_has_no_author(
    anna: TestClient, service: PlatformMemory
) -> None:
    gathered = SharedEntry(SALES.id, "Von selbst.", author=None, expires="2027-03-01")
    erased = SharedEntry(SALES.id, "Von früher.", author=None, id=gathered.id, version=2)
    saved = SharedEntry(SALES.id, "Jetzt so.", author=ANNA, id=gathered.id, version=3)
    service.versions += [gathered, erased, saved]
    h = anna.get(f"{TEAM}/entries/{gathered.id}/history")
    assert h.status_code == 200
    rows = [words(li) for li in main_of(h).select("[data-version]")]
    assert "von Ihnen" in rows[0]
    assert "von einer Person, deren Daten gelöscht sind" in rows[1]
    assert "von selbst entstanden" in rows[2] and "Person" not in rows[2]


def test_an_entry_changed_by_a_colleague_meanwhile_is_shown(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = shared(service, "Angebote")
    page = f"{TEAM}/entries/{e.id}"
    data = {**form_of(anna.get(page), page), "text": "Mein Stand."}
    newer = SharedEntry(SALES.id, "Stand der Kollegin.", id=e.id, version=2)
    service.versions.append(newer)
    r = anna.post(page, data=data)
    assert r.status_code == 409
    assert "Stand der Kollegin." in words(main_of(r).select_one("[data-current]"))
    again = form_of(r, page)
    assert (again["text"], again["_etag"]) == ("Mein Stand.", newer.etag)
    assert anna.post(page, data=again).status_code == 303
    assert shared(service, "Mein Stand.").version == 3


def test_an_entry_withdrawn_meanwhile_leaves_the_text_as_a_new_one(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = shared(service, "Angebote")
    page = f"{TEAM}/entries/{e.id}"
    data = {**form_of(anna.get(page), page), "text": "Bitte behalten."}
    service.versions.append(SharedEntry(SALES.id, e.text, id=e.id, version=2, withdrawn=True))
    r = anna.post(page, data=data)
    assert r.status_code == 404
    assert "Dieser Eintrag wurde inzwischen zurückgezogen." in words(main_of(r))
    again = form_of(r, f"{TEAM}/new")
    assert again["text"] == "Bitte behalten."
    assert anna.post(f"{TEAM}/new", data=again).status_code == 303


def test_withdrawing_asks_first(anna: TestClient, service: PlatformMemory) -> None:
    e = shared(service, "Angebote")
    page = f"{TEAM}/entries/{e.id}/withdraw"
    dialog = anna.get(page)
    assert "zählt für Vertrieb dann nicht mehr" in words(main_of(dialog))
    data = form_of(dialog, page)
    asked = anna.post(page, data={k: v for k, v in data.items() if k != "_confirmed"})
    assert asked.headers["location"] == page and service.writes() == []
    assert anna.post(page, data=data).status_code == 303
    assert e.text not in [x.text for x in service.current(SALES.id)]
    assert "Zurückgezogen. Kein Modell liest ihn mehr." in words(main_of(anna.get(TEAM)))
    assert anna.get(page).status_code == 404


def test_an_editor_takes_over_the_idea_of_a_member_with_changes(
    anna: TestClient, service: PlatformMemory
) -> None:
    idea = service.suggestions[1]
    page = f"{TEAM}/suggestions/{idea.id}"
    assert form_of(anna.get(page), page)["text"] == idea.text
    r = submit(anna, page, text="Skonto nur auf Nachfrage.", data_class="confidential")
    assert (r.status_code, r.headers["location"]) == (303, TEAM)
    assert idea not in service.suggestions
    assert shared(service, "Skonto nur").data_class == "confidential"
    # Decided already: a second editor is told so.
    assert anna.get(page).status_code == 404
    late = anna.post(page, data={**form_of(anna.get(f"{TEAM}/new"), f"{TEAM}/new"), "text": "x"})
    assert late.status_code == 404
    assert "Das gibt es nicht mehr." in words(main_of(late).select_one("#notice"))


def test_an_editor_rejects_an_idea_after_a_question(
    anna: TestClient, service: PlatformMemory
) -> None:
    idea = service.suggestions[1]
    page = f"{TEAM}/suggestions/{idea.id}/reject"
    assert anna.post(page, data=form_of(anna.get(page), page)).status_code == 303
    assert idea not in service.suggestions
    assert "Abgelehnt. Es ändert sich nichts." in words(main_of(anna.get(TEAM)))


# -- the second person ------------------------------------------------------------------


def test_a_change_waits_for_a_second_person_and_not_for_oneself(
    world: World, service: PlatformMemory
) -> None:
    service.four_eyes = True
    service.editors[SALES.id] = {ANNA, BEN}
    e = shared(service, "Angebote")
    for anna in client_for(world, "anna"):
        assert "Jede Änderung braucht eine zweite Person" in words(main_of(anna.get(TEAM)))
        page = f"{TEAM}/entries/{e.id}"
        assert "Eine zweite Person muss zustimmen." in words(main_of(anna.get(page)))
        assert submit(anna, page, text="Angebote enden mit Gruß.").status_code == 303
        change = service.suggestions[-1]
        assert e.text in [x.text for x in service.current(SALES.id)], "nothing counts yet"
        shown = anna.get(TEAM)
        assert "Eingereicht." in words(main_of(shown).select_one("#notice"))
        row = main_of(shown).select_one(f'[data-suggestion="{change.id}"]')
        assert "Wartet auf eine zweite Person." in words(row)
        assert "Bisher: Angebote enden mit dem Liefertermin." in words(row)
        assert row is not None and row.select('a[href*="/teams/"]') == []
        # Not even by its address, and not by a form of one's own making.
        assert anna.get(f"{TEAM}/suggestions/{change.id}").status_code == 404
        data = {"csrf_token": csrf(anna, "/memory/mine/new"), "_confirmed": "yes"}
        r = anna.post(f"{TEAM}/suggestions/{change.id}/approve", data=data)
        assert r.status_code == 403
        assert "Dieser Änderung muss eine andere Person zustimmen." in words(main_of(r))
        assert change in service.suggestions
    for ben in client_for(world, "ben"):
        page = f"{TEAM}/suggestions/{change.id}"
        form = ben.get(page)
        text = words(main_of(form).select_one("[data-change]"))
        assert "Bisher Angebote enden mit dem Liefertermin." in text
        assert "Neuer Wortlaut Angebote enden mit Gruß." in text
        assert ANNA not in form.text
        assert check_page(form.text) == [] and structure_problems(form.text, "de") == []
        done = ben.post(f"{page}/approve", data=form_of(form, f"{page}/approve"))
        assert done.status_code == 303
        assert "Angebote enden mit Gruß." in [x.text for x in service.current(SALES.id)]
        h = words(main_of(ben.get(f"{TEAM}/entries/{e.id}/history")))
        assert "von einer anderen Person · freigegeben von Ihnen" in h


@pytest.mark.parametrize("four_eyes", [True, False])
def test_a_write_sent_again_does_not_claim_that_it_counts(
    anna: TestClient, service: PlatformMemory, four_eyes: bool
) -> None:
    service.four_eyes = four_eyes
    e = shared(service, "Angebote")
    for page, more in (
        (f"{TEAM}/new", {"text": "Neu für alle."}),
        (f"{TEAM}/entries/{e.id}/withdraw", {}),
    ):
        data = {**form_of(anna.get(page), page), **more}
        assert anna.post(page, data=data).status_code == 303
        first = words(main_of(anna.get(TEAM)).select_one("#notice"))
        assert ("Eingereicht." in first) is four_eyes
        assert anna.post(page, data=data).status_code == 303
        again = words(main_of(anna.get(TEAM)).select_one("#notice"))
        assert "Das war schon angekommen." in again
        assert "Gespeichert." not in again and "Kein Modell liest ihn mehr." not in again


def test_the_author_takes_back_a_waiting_change(anna: TestClient, service: PlatformMemory) -> None:
    service.four_eyes = True
    submit(anna, f"{TEAM}/new", text="Doch nicht.")
    change = service.suggestions[-1]
    path = f"/memory/shared/suggestions/{change.id}/withdraw"
    link = main_of(anna.get(TEAM)).select_one(f'a[href="{path}"]')
    assert link is not None
    assert anna.post(path, data=form_of(anna.get(path), path)).status_code == 303
    assert change not in service.suggestions


def test_a_withdrawal_waiting_for_approval_reads_as_one(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.four_eyes = True
    e = shared(service, "Angebote")
    waiting = Suggested(
        SALES.id, BEN, e.text, source="change", entry_id=e.id, base_version=1, withdraws=True
    )
    service.suggestions.append(waiting)
    page = f"{TEAM}/suggestions/{waiting.id}"
    r = anna.get(page)
    assert "Soll entfallen" in words(main_of(r))
    assert "Der Eintrag zählt für Vertrieb dann nicht mehr." in words(main_of(r))
    assert anna.post(f"{page}/approve", data=form_of(r, f"{page}/approve")).status_code == 303
    assert e.text not in [x.text for x in service.current(SALES.id)]


def test_a_change_to_an_older_version_is_not_approved(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.four_eyes = True
    e = shared(service, "Angebote")
    old = Suggested(SALES.id, BEN, "Veraltet.", source="change", entry_id=e.id, base_version=1)
    service.suggestions.append(old)
    page = f"{TEAM}/suggestions/{old.id}"
    data = form_of(anna.get(page), f"{page}/approve")
    assert main_of(anna.get(TEAM)).select_one(f'a[href="{page}"]') is not None
    service.versions.append(SharedEntry(SALES.id, "Neuer.", id=e.id, version=2))
    card = main_of(anna.get(TEAM)).select_one(f'[data-suggestion="{old.id}"]')
    assert "Diese Änderung lässt sich nicht mehr freigeben." in words(card)
    assert card is not None and card.select_one(f'a[href="{page}"]') is None
    r = anna.post(f"{page}/approve", data=data)
    assert r.status_code == 409
    assert "inzwischen an anderer Stelle geändert" in words(main_of(r).select_one("#notice"))
    assert "Veraltet." not in [x.text for x in service.current(SALES.id)]


# -- security ---------------------------------------------------------------------------


def test_no_shared_write_without_the_forms_token(anna: TestClient, service: PlatformMemory) -> None:
    e, idea = shared(service, "Angebote"), service.suggestions[1]
    for path in (
        "/memory/shared/suggest",
        f"/memory/shared/suggestions/{idea.id}/withdraw",
        f"{TEAM}/new",
        f"{TEAM}/entries/{e.id}",
        f"{TEAM}/entries/{e.id}/withdraw",
        f"{TEAM}/suggestions/{idea.id}",
        f"{TEAM}/suggestions/{idea.id}/approve",
        f"{TEAM}/suggestions/{idea.id}/reject",
    ):
        for token in ({}, {"csrf_token": "wrong"}):
            assert anna.post(path, data={"_confirmed": "yes", **token}).status_code == 403, path
    assert service.writes() == []


def test_hostile_text_and_names_are_shown_as_text(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.teams[0] = Team(SALES.id, "<b>Vertrieb</b>", SALES.path)
    service.versions = [SharedEntry(SALES.id, HOSTILE), SharedEntry(None, HOSTILE)]
    service.suggestions = [
        Suggested(SALES.id, BEN, HOSTILE),
        Suggested(None, ANNA, HOSTILE),
        Suggested(SALES.id, BEN, HOSTILE, source="change"),
    ]
    e, (idea, mine, change) = service.versions[0], service.suggestions
    for path in (
        "/memory/shared",
        f"/memory/shared/suggestions/{mine.id}/withdraw",
        TEAM,
        f"{TEAM}/entries/{e.id}",
        f"{TEAM}/entries/{e.id}/history",
        f"{TEAM}/entries/{e.id}/withdraw",
        f"{TEAM}/suggestions/{idea.id}",
        f"{TEAM}/suggestions/{idea.id}/reject",
        f"{TEAM}/suggestions/{change.id}",
    ):
        r = anna.get(path)
        assert r.status_code == 200, path
        assert HOSTILE in main_of(r).get_text(), path
        assert main_of(r).select("img, script, b") == [], path
        assert soup(r).select("h1 b, nav b, title b") == [], path


def test_no_content_of_shared_entries_in_logs(
    anna: TestClient, service: PlatformMemory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    caplog.clear()
    secret = "Zimmerpflanze Monstera"
    submit(anna, f"{TEAM}/new", text=secret)
    submit(anna, "/memory/shared/suggest", text=secret)
    e = shared(service, secret)
    anna.get(f"{TEAM}/entries/{e.id}/history")
    page = f"{TEAM}/entries/{e.id}/withdraw"
    anna.post(page, data=form_of(anna.get(page), page))
    logged = "\n".join(
        r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "asyncio"))
    )
    assert "Monstera" not in logged and BEN not in logged
    done = [r["operation"] for r in audit_rows(caplog) if r["operation"].startswith("me.")]
    assert done == ["me.shared_create", "me.suggest", "me.shared_withdraw"]


def test_the_accounts_of_others_never_reach_the_page(
    anna: TestClient, service: PlatformMemory
) -> None:
    e = shared(service, "Angebote")
    for path in ("/memory/shared", TEAM, f"{TEAM}/entries/{e.id}/history"):
        assert BEN not in anna.get(path).text, path


def test_an_unknown_entry_or_suggestion_is_not_found(anna: TestClient) -> None:
    nobody = str(uuid.uuid4())
    for path in (
        f"{TEAM}/entries/{nobody}",
        f"{TEAM}/entries/{nobody}/history",
        f"{TEAM}/entries/{nobody}/withdraw",
        f"{TEAM}/suggestions/{nobody}",
        f"{TEAM}/suggestions/{nobody}/reject",
        f"{TEAM}/entries/x/history",
    ):
        assert anna.get(path).status_code == 404, path


# -- both languages, one structure ------------------------------------------------------


@pytest.mark.parametrize("lang", ["de", "en"])
def test_every_shared_page_has_the_baseline_structure(
    anna: TestClient, service: PlatformMemory, lang: str
) -> None:
    if lang == "en":
        anna.post("/_kit/language", data={"pk_csrf": csrf(anna), "language": "en"})
    e, idea = shared(service, "Angebote"), service.suggestions
    for path in (
        "/memory/shared",
        "/memory/shared/suggest",
        f"/memory/shared/suggestions/{idea[0].id}/withdraw",
        TEAM,
        f"{TEAM}/new",
        f"{TEAM}/entries/{e.id}",
        f"{TEAM}/entries/{e.id}/history",
        f"{TEAM}/entries/{e.id}/withdraw",
        f"{TEAM}/suggestions/{idea[1].id}",
        f"{TEAM}/suggestions/{idea[1].id}/reject",
    ):
        r = anna.get(path)
        assert r.status_code == 200, path
        assert check_page(r.text) == [], path
        assert structure_problems(r.text, lang) == [], path
        assert texts(r, "h2") is not None
        for jargon in ("Token", "Scope", "ETag", "API", "memory."):
            assert jargon not in words(main_of(r)), (path, jargon)


@pytest.mark.parametrize("contested", [True, False])
def test_a_contested_statement_is_marked_before_it_is_taken_over(
    anna: TestClient, service: PlatformMemory, contested: bool
) -> None:
    waiting = Suggested(
        SALES.id, "", "Angebote stehen in Pipedrive.", "fact", "gathered", contested=contested
    )
    service.suggestions.append(waiting)
    page = f"{TEAM}/suggestions/{waiting.id}"
    for shown in (anna.get(TEAM), anna.get(page), submit(anna, page, text="x" * 501)):
        warned = main_of(shown).select_one("[data-contested]")
        assert (warned is not None) is contested
        if contested:
            assert "Es gibt Widerspruch" in words(warned)


def test_what_several_people_said_is_shown_without_them_and_taken_over(
    anna: TestClient, service: PlatformMemory
) -> None:
    waiting = Suggested(SALES.id, "", "Angebote stehen in Pipedrive.", "fact", source="gathered")
    service.suggestions.append(waiting)
    page = f"/memory/teams/{SALES.id}"
    text = words(main_of(anna.get(page)))
    assert "Von mehreren Personen genannt" in text and waiting.text in text
    assert anna.get(f"{page}/suggestions/{waiting.id}").status_code == 200


def test_an_entry_that_came_by_itself_says_so_and_when_it_ends(
    anna: TestClient, service: PlatformMemory
) -> None:
    service.versions.append(
        SharedEntry(SALES.id, "Angebote stehen in Pipedrive.", "fact", expires="2027-03-24")
    )
    for page in (f"/memory/teams/{SALES.id}", "/memory/shared"):
        assert "von selbst entstanden, endet am" in words(main_of(anna.get(page)))
