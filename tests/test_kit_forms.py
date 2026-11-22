"""Settings, confirmation and state pages built from the kit's form components (MEB-029).

MF-44, oberfl 3.5 patterns 2, 4, 5 and 8; ME-42-A4, ME-42-A5, PLT-62-A4, PLT-61-A9.
The markup is checked against the kit: fields as `pk-field` (label, control,
hint, error), groups as fieldset with legend, the ordered choice as a list with
symbol buttons, form actions with one primary button, entries as list rows with
"Weitere Aktionen", the empty, error and state layouts and the undo toast. The
browser parts (reference images, `pk-conform --design`, axe) run with the kit's
tools; the pull request lists the commands.
"""

from __future__ import annotations

import re

import pytest
from bs4 import BeautifulSoup, Tag
from fastapi.testclient import TestClient
from papaia_kit.ui.patterns import check_example
from test_a11y_baseline import KIT_CSS, Keyboard
from test_contract_v2 import _probe_pages
from test_fresh_login import age, start
from test_states import NOTIFY, fragment, pattern_state, save

from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, sign_in
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub

# The settings pages: the group pages of the modules, language and appearance, notifications.
SETTINGS = [
    "/m/flow/notifications",
    "/m/flow/deputies",
    "/m/assist/assistant",
    "/groups/platform",
    "/notifications",
]
CONTROLS = ("input", "select", "textarea")


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def main_of(html: str) -> Tag:
    main = soup(html).find("main")
    assert isinstance(main, Tag)
    return main


def kit_classes() -> set[str]:
    return set(re.findall(r"\.(pk-[a-z0-9-]+)", KIT_CSS.read_text(encoding="utf-8")))


def symbols(el: Tag) -> list[str]:
    return [str(s.get("data-pk-symbol")) for s in el.find_all("svg", class_="pk-icon")]


def shown_forms(main: Tag) -> list[Tag]:
    """The forms that hold settings fields (not the one-button forms of a row)."""
    return [f for f in main.find_all("form") if f.find(["select", "textarea"]) or _typed(f)]


def _typed(form: Tag) -> bool:
    return any(i.get("type") not in ("hidden",) for i in form.find_all("input"))


def _deputy(world: World) -> None:
    world.flow.items[(ANNA, "deputies")] = [
        {
            "id": "i1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": "2099-12-01"},
        }
    ]


@pytest.fixture
def anna(client: TestClient, world: World) -> TestClient:
    sign_in(client, world.idp, "anna")
    return client


# -- pattern 2: form ---------------------------------------------------------------------


@pytest.mark.concept("MF-44", "PLT-61-A9")
@pytest.mark.parametrize("path", SETTINGS)
def test_every_control_of_a_settings_form_sits_in_a_kit_field(anna: TestClient, path: str) -> None:
    main = main_of(anna.get(path).text)
    forms = shown_forms(main)
    assert forms, path
    for form in forms:
        for control in form.find_all(CONTROLS):
            if control.get("type") == "hidden":
                continue
            field = control.find_parent(class_="pk-field")
            assert field is not None, f"{path}: {control.get('id') or control.get('name')}"
            # Every control is named by a label of its own (PLT-61-A9).
            cid = control.get("id")
            assert cid and main.find("label", attrs={"for": cid}) is not None, (path, cid)


@pytest.mark.concept("MF-44")
@pytest.mark.parametrize("path", SETTINGS)
def test_groups_are_fieldsets_with_a_legend_and_no_raw_nesting(anna: TestClient, path: str) -> None:
    main = main_of(anna.get(path).text)
    for fieldset in main.find_all("fieldset"):
        legend = fieldset.find("legend", recursive=False)
        assert legend is not None and legend.get_text(strip=True), path
        inner = fieldset.find_parent("fieldset")
        # A fieldset inside a group is a kit field (a checkbox or radio group).
        assert inner is None or "pk-field" in (fieldset.get("class") or []), (
            path,
            fieldset.get("id"),
        )
    # No loose wrappers: every div of a form has a kit class.
    for form in shown_forms(main):
        for div in form.find_all("div"):
            assert div.get("class"), f"{path}: a div without a kit class"


@pytest.mark.concept("MF-44", "PLT-76")
@pytest.mark.parametrize("path", SETTINGS)
def test_form_actions_carry_exactly_one_primary_button(anna: TestClient, path: str) -> None:
    main = main_of(anna.get(path).text)
    for form in shown_forms(main):
        actions = form.find_all(class_="pk-form-actions")
        assert len(actions) == 1, path
        primary = form.find_all(attrs={"data-pk-variant": "primary"})
        assert len(primary) == 1, path
        assert primary[0].find_parent(class_="pk-form-actions") is actions[0], path
        # The default button of Enter is a kit button, so it has the kit's font.
        for button in form.find_all("button"):
            assert "pk-btn" in (button.get("class") or []), path


@pytest.mark.concept("MF-44")
def test_a_default_is_a_hint_of_its_field(anna: TestClient) -> None:
    main = main_of(anna.get("/m/flow/notifications").text)
    digest = main.find("fieldset", id="notifications--digest")
    assert digest is not None and "pk-field" in digest["class"]
    hint = digest.find("p", id="notifications--digest-hint")
    assert hint is not None and hint.get_text(" ", strip=True).startswith("Standard:")
    assert "notifications--digest-hint" in digest["aria-describedby"].split()
    platform = main_of(anna.get("/groups/platform").text)
    zone = platform.find("select", id="platform--time_zone")
    hint = platform.find(id="platform--time_zone-hint")
    assert hint is not None and "Standard:" in hint.get_text(" ", strip=True)
    assert hint.find_parent(class_="pk-field") is zone.find_parent(class_="pk-field")


@pytest.mark.concept("MF-44", "PLT-61-A9")
def test_errors_keep_the_kit_summary_and_field_markup(anna: TestClient) -> None:
    token = csrf(anna, "/m/assist/assistant")
    r = anna.post(
        "/m/assist/assistant",
        data={"csrf_token": token, "_action": "save", "assistant.proactivity": "x"},
    )
    whole = fragment(r.text, 'id="pk-main"')
    assert check_example(whole, pattern_state("form", "error"), "de") == []
    main = main_of(r.text)
    box = main.find(id="error-summary")
    assert "pk-error-summary" in box["class"] and box.get("role") == "alert"
    assert "Prüfen Sie die markierten Angaben." in box.get_text(" ", strip=True)
    field = main.find(id="assistant--proactivity")
    error = main.find(id="assistant--proactivity-error")
    assert "pk-field-error" in error["class"]
    assert error.find_parent(class_="pk-field") is field.find_parent(class_="pk-field")


@pytest.mark.concept("ME-42-A5", "MF-44")
def test_ordered_choice_moves_with_symbol_buttons_and_keeps_their_names(anna: TestClient) -> None:
    main = main_of(anna.get("/m/flow/notifications").text)
    order = main.find("fieldset", id="notifications--channels")
    assert order is not None and "pk-field" in order["class"]
    rows = order.select("ul.pk-list > li.pk-list-row")
    assert len(rows) == 3
    moves = order.find_all("button", attrs={"name": "_action"})
    labels = {b["aria-label"]: b for b in moves}
    assert set(labels) == {
        "E-Mail nach unten",
        "Gespräch mit Assistant nach oben",
        "Gespräch mit Assistant nach unten",
        "Webhook Team nach oben",
    }
    for label, button in labels.items():
        assert button.has_attr("data-pk-icon-only")
        assert symbols(button) == ["arrow-up" if label.endswith("oben") else "arrow-down"]
        assert button["value"].startswith("move:channels:")
        assert not button.get_text(strip=True)
    # Same for the order of the reminder channels.
    main = main_of(anna.get("/notifications").text)
    channel_moves = [
        b
        for b in main.find_all("button", attrs={"name": "_action"})
        if str(b["value"]).startswith("move:")
    ]
    assert channel_moves
    assert all(b.has_attr("data-pk-icon-only") and b.get("aria-label") for b in channel_moves)


@pytest.mark.concept("MF-44")
def test_the_person_search_is_one_inline_row(anna: TestClient) -> None:
    main = main_of(anna.get("/m/flow/deputies").text)
    person = main.find("fieldset", id="deputies--delegate")
    assert "pk-field" in person["class"]
    query = person.find("input", id="deputies--delegate-q")
    row = query.parent
    assert "pk-inline" in row["class"]
    button = row.find("button", attrs={"value": "search:delegate"})
    assert button is not None and symbols(button) == ["search"]


# -- page head of a group ------------------------------------------------------------------


@pytest.mark.concept("MF-44")
def test_the_head_of_a_group_names_module_and_data_class_in_a_list(anna: TestClient) -> None:
    main = main_of(anna.get("/m/flow/notifications").text)
    head = main.find("dl", class_="pk-dl")
    assert head is not None
    pairs = dict(
        zip(
            [d.get_text(strip=True) for d in head.find_all("dt")],
            [d.get_text(strip=True) for d in head.find_all("dd")],
            strict=True,
        )
    )
    assert pairs["Modul"] == "Abläufe"
    assert pairs["Datenklasse"]
    assert "Modul:" not in main.get_text(" ")


# -- entries: list rows, "Weitere Aktionen", empty state -----------------------------------


@pytest.mark.concept("MF-44", "PLT-76")
def test_entries_are_list_rows_with_more_actions(anna: TestClient, world: World) -> None:
    _deputy(world)
    main = main_of(anna.get("/m/flow/deputies").text)
    rows = main.select("ul.pk-list > li.pk-list-row")
    assert len(rows) == 1
    row = rows[0]
    assert "Ben Muster" in row.get_text(" ")
    menu = row.find("details", class_="pk-menu")
    assert menu is not None
    assert menu.find("summary")["aria-label"] == "Weitere Aktionen"
    items = menu.select(".pk-menu-panel .pk-menu-item")
    assert [i.get_text(strip=True) for i in items] == ["Beenden"]
    form = items[0].find_parent("form")
    assert form["method"] == "post" and form["action"] == "/m/flow/deputies/items/i1/end"
    assert form.find("input", attrs={"name": "csrf_token"})["value"]


@pytest.mark.concept("MF-44", "PLT-76")
def test_a_delete_in_the_menu_is_marked_destructive(world: World) -> None:
    probe_api = _probe_pages(world)
    probe_api.items[(ANNA, "tasks")] = [
        {
            "id": "t1",
            "state": "active",
            "fields": {"label": "Monatszahlen", "until": "2099-01-01"},
            "operations": ["update", "delete"],
        }
    ]
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        main = main_of(client.get("/m/papaia-probe/tasks").text)
    item = main.select_one(".pk-menu-panel [data-pk-destructive]")
    assert item is not None and item.get_text(strip=True) == "Löschen"


@pytest.mark.concept("MF-44", "PLT-76")
def test_no_entries_is_the_kit_empty_state(anna: TestClient) -> None:
    page = anna.get("/m/flow/deputies").text
    empty = fragment(page, 'data-pk-state="empty"')
    assert check_example(empty, pattern_state("empty", "default"), "de") == []
    assert "Keine Einträge." in empty.visible_text


@pytest.mark.concept("MF-44", "PLT-76")
def test_connections_and_delegations_use_the_empty_state(anna: TestClient, world: World) -> None:
    page = anna.get("/delegations").text
    empty = fragment(page, 'data-pk-state="empty"')
    assert check_example(empty, pattern_state("empty", "default"), "de") == []


# -- patterns 4 and 5: confirmation pages ------------------------------------------------


def _dialog(html: str) -> Tag:
    dialog = soup(html).find("dialog", class_="pk-dialog")
    assert isinstance(dialog, Tag)
    return dialog


@pytest.mark.concept("PLT-62-A4", "MF-44")
def test_enter_in_the_end_dialog_without_moving_the_focus_ends_nothing(
    anna: TestClient, world: World
) -> None:
    _deputy(world)
    kb = Keyboard(anna, "/m/flow/deputies/items/i1/end")
    assert kb.focus is not None and kb.focus.get_text(strip=True) == "Abbrechen"
    # The cancel button is the first button of the dialog.
    dialog = _dialog(anna.get("/m/flow/deputies/items/i1/end").text)
    assert dialog.find("button").get_text(strip=True) == "Abbrechen"
    kb.enter()
    assert kb.path() == "/m/flow/deputies"
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "active"


@pytest.mark.concept("MF-44")
def test_confirmation_dialog_buttons_are_kit_buttons(anna: TestClient, world: World) -> None:
    _deputy(world)
    dialog = _dialog(anna.get("/m/flow/deputies/items/i1/end").text)
    actions = dialog.find_all(class_="pk-dialog-actions")
    assert len(actions) == 1
    buttons = actions[0].find_all("button")
    assert [b.get("data-pk-variant") for b in buttons] == ["secondary", "primary"]
    assert [b.get("data-pk-variant") for b in buttons if b.has_attr("autofocus")] == ["secondary"]


@pytest.mark.concept("MF-44")
@pytest.mark.parametrize("path", ["/data/export", "/memory/export"])
def test_the_export_confirmation_has_one_primary_action(anna: TestClient, path: str) -> None:
    main = main_of(anna.get(path).text)
    actions = main.find_all(class_="pk-form-actions")
    assert len(actions) == 1
    assert len(main.find_all(attrs={"data-pk-variant": "primary"})) == 1
    assert actions[0].find(attrs={"data-pk-variant": "primary"}) is not None


# -- pattern 8 and the state pages ----------------------------------------------------------


@pytest.mark.concept("MF-44", "MF-08")
def test_not_found_is_the_kit_state_layout(anna: TestClient) -> None:
    r = anna.get("/m/nowhere/nothing")
    assert r.status_code == 404
    main = main_of(r.text)
    state = main.find(class_="pk-state-page")
    assert state is not None
    text = state.get_text(" ", strip=True)
    assert "Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen." in text
    assert "Prüfen Sie den Verweis" in text
    reference = state.find("p", attrs={"data-pk-part": "id"})
    assert reference is not None and reference.find("code") is not None
    back = state.find("a", class_="pk-btn")
    assert back is not None and back["href"] == "/"
    # The frame holds the one heading; the state page adds none.
    assert len(soup(r.text).find_all("h1")) == 1


@pytest.mark.concept("MF-44", "PLT-76")
def test_an_error_page_shows_the_three_parts_in_the_state_layout(
    anna: TestClient, world: World
) -> None:
    token = csrf(anna, "/m/flow/notifications")
    r = anna.post("/undo", data={"csrf_token": token, "module": "flow", "undo_token": "x"})
    assert r.status_code == 409
    main = main_of(r.text)
    state = main.find(class_="pk-state-page")
    assert state is not None
    error = state.find(class_="pk-error")
    assert error is not None and symbols(error)[0] == "circle-x"
    assert state.find("a", class_="pk-btn")["href"] == "/"


@pytest.mark.concept("MF-44")
def test_a_plain_error_names_its_message_in_the_state_layout(anna: TestClient) -> None:
    r = anna.post("/undo", data={"csrf_token": "wrong", "module": "flow", "undo_token": "x"})
    assert r.status_code == 403
    state = main_of(r.text).find(class_="pk-state-page")
    assert state is not None and symbols(state)[0] == "circle-x"
    assert "Das Formular ist abgelaufen." in state.get_text(" ", strip=True)


@pytest.mark.concept("MF-44", "ME-33")
def test_the_fresh_login_page_is_a_state_page_with_one_primary_action(
    anna: TestClient, world: World
) -> None:
    age(anna, 301)
    r = start(anna, "/data/export.zip")
    assert r.status_code == 200
    state = main_of(r.text).find(class_="pk-state-page")
    assert state is not None and symbols(state)[0] == "lock"
    actions = state.find(class_="pk-cluster")
    variants = [a.get("data-pk-variant") for a in actions.find_all(class_="pk-btn")]
    assert variants == ["primary", "secondary"]


# -- pattern 3 and 4: the saved toast with undo -------------------------------------------


@pytest.mark.concept("MF-21", "PLT-76")
def test_the_undo_offer_is_the_kit_toast(anna: TestClient, world: World) -> None:
    assert save(anna, "/m/flow/notifications", NOTIFY).status_code == 303
    page = anna.get("/m/flow/notifications").text
    toast = fragment(page, "data-pk-undo-ms")
    assert check_example(toast, pattern_state("saved", "default"), "de") == []
    assert check_example(toast, pattern_state("confirm", "undo"), "de") == []
    main = main_of(page)
    box = main.find(attrs={"data-pk-undo-ms": True})
    assert "pk-toast" in box["class"] and box.get("data-pk-tone") == "success"
    assert box.find("p", class_="pk-message-text").get_text(strip=True) == "Gespeichert."
    undo = box.find("button", attrs={"type": "submit"})
    assert undo.get("data-pk-size") == "sm" and undo.get("data-pk-variant") == "ghost"
    dismiss = box.find("button", attrs={"data-pk-dismiss": True})
    assert dismiss is not None and dismiss.get("aria-label")


# -- kit classes only, without script -------------------------------------------------------


PAGES_OF_THIS_TICKET = [
    *SETTINGS,
    "/m/flow/deputies/items/i1/end",
    "/data/export",
    "/memory/export",
    "/delegations",
    "/integrations",
    "/activity",
    "/m/nowhere/nothing",
]


@pytest.mark.concept("MF-44", "ME-42-A3")
@pytest.mark.parametrize("path", PAGES_OF_THIS_TICKET)
def test_only_kit_classes_and_no_script_of_their_own(
    anna: TestClient, world: World, path: str
) -> None:
    _deputy(world)
    doc = soup(anna.get(path).text)
    allowed = kit_classes()
    main = doc.find("main")
    for el in main.find_all(True):
        assert set(el.get("class") or []) <= allowed, f"{path}: {el.get('class')}"
    assert not doc.find_all(attrs={"style": True})
    assert not main.find_all("script")


@pytest.mark.concept("ME-42-A4")
def test_save_and_delete_with_confirmation_work_without_script(
    anna: TestClient, world: World
) -> None:
    """Every step is a plain form: save, then end an entry through its dialog."""
    kb = Keyboard(anna, "/m/flow/notifications")
    kb.tab_to_named("Speichern")
    kb.enter()
    assert kb.path() == "/m/flow/notifications"
    assert "Gespeichert." in kb.page.get_text(" ")
    _deputy(world)
    kb = Keyboard(anna, "/m/flow/deputies")
    kb.tab_to_named("Weitere Aktionen")
    kb.enter()
    kb.tab_to_named("Beenden")
    kb.enter()
    assert kb.path() == "/m/flow/deputies/items/i1/end"
    kb.tab_to(lambda el: el.name == "button" and el.get("data-pk-variant") == "primary")
    kb.enter()
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "ended"
