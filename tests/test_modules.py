"""Module calls: read, save with If-Match, 412, 422, step-up, partial operation.

Concept 3.2, 3.4, 3.6, 3.7 and the sketches of section 11. Modules are
stand-ins: `flow` and `assist` answer, `docs` is down, `files` answers 403.
"""

from __future__ import annotations

import datetime as dt
import html
import json
from collections.abc import Mapping

import pytest
from fastapi.testclient import TestClient

from app.core.modules import ModuleClient
from app.main import create_app
from conftest import (
    CHANNELS,
    PUBLIC_URL,
    World,
    csrf,
    hidden,
    make_settings,
    query,
    sign_in,
    stamps,
)
from standins.idp import PEOPLE

ANNA = PEOPLE["anna"].sub


def save(client: TestClient, path: str, data: Mapping[str, object]) -> object:
    return client.post(path, data={**stamps(client, path), "_action": "save", **data})


ASSISTANT = {
    "assistant.name": "Ada",
    "assistant.proactivity": "2",
    "assistant.topics": ["mail"],
}

NOTIFY = {
    "notifications.channels.order": ["mail", "chat", "webhook"],
    "notifications.channels": ["mail", "chat"],
    "notifications.quiet_hours": "on",
    "notifications.digest": "daily",
}

# -- start page --------------------------------------------------------------------


@pytest.mark.concept("11", "3.7")
def test_start_page_summarises_every_group_in_a_sentence(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.flow.set(
        ANNA,
        "notifications",
        {"channels": ["mail", "chat"], "quiet_hours": True, "digest": "daily"},
    )
    r = client.get("/")
    assert r.status_code == 200
    page = r.text
    assert "Benachrichtigungen" in page
    assert "E-Mail, dann Gespräch mit Assistant" in page
    assert "Ruhezeiten einhalten: an" in page
    assert "Einmal täglich gesammelt" in page
    assert "Keine Einträge" in page  # deputies collection is empty
    assert 'href="/m/flow/notifications"' in page


@pytest.mark.concept("3.7")
def test_module_that_is_down_is_shown_as_unreachable(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/").text
    assert "Dokumente" in page
    assert "Dokumente ist gerade nicht erreichbar." in page
    assert "Es wurde nichts geändert." in page


@pytest.mark.concept("3.3")
def test_module_that_answers_403_is_not_shown(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/").text
    assert "Freigaben" not in page and "Dateien" not in page
    assert client.get("/m/files/sharing").status_code == 404


@pytest.mark.concept("3.7")
def test_slow_module_counts_as_unreachable(world: World) -> None:
    settings = make_settings(world.config_dir, module_timeout=0.1)
    world.net.delay["assist-api"] = 0.5
    with TestClient(
        create_app(settings, transport=world.net), base_url=PUBLIC_URL, follow_redirects=False
    ) as c:
        sign_in(c, world.idp, "anna")
        page = c.get("/").text
    assert page.count("ist gerade nicht erreichbar.") == 2  # docs and assist
    assert "Benachrichtigungen" in page


@pytest.mark.concept("3.6")
def test_oversized_module_answer_is_refused(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.raw_body = b'{"contract": 1, "groups": {}, "pad": "' + b"x" * 300_000 + b'"}'
    page = client.get("/").text
    assert page.count("ist gerade nicht erreichbar.") == 2


@pytest.mark.concept("3.8")
def test_module_with_another_contract_is_read_only(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.contract = 2
    page = client.get("/m/assist/assistant").text
    assert "passt nicht zu dieser Version von Mein Bereich" in page
    assert "disabled" in page


# -- group page and saving -----------------------------------------------------


@pytest.mark.concept("3.2", "11")
def test_group_page_shows_values_and_defaults(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/m/flow/notifications")
    assert r.status_code == 200
    assert "Standard: Einzeln" in r.text
    assert "Standard: aus" in r.text
    assert 'name="notifications.digest" value="off" checked' in r.text


@pytest.mark.concept("3.2")
def test_save_puts_the_whole_group_with_if_match(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    etag = world.flow.etag(ANNA, "notifications")
    r = save(client, "/m/flow/notifications", NOTIFY)
    assert r.status_code == 303  # type: ignore[attr-defined]
    put = [s for s in world.flow.seen if s.method == "PUT"][-1]
    assert put.path == "/api/v1/me/settings/notifications"
    assert put.headers["if-match"] == etag
    # The plain values object, as the connected modules take it (docs/vertragsannahmen.md).
    assert json.loads(put.body) == {
        "channels": ["mail", "chat"],
        "quiet_hours": True,
        "digest": "daily",
    }
    page = client.get(r.headers["location"]).text  # type: ignore[attr-defined]
    assert 'role="status"' in page and "Gespeichert" in page
    assert "Rückgängig" in page


@pytest.mark.concept("3.4")
def test_save_needs_csrf(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.post("/m/flow/notifications", data={"_action": "save", **NOTIFY})
    assert r.status_code == 403
    r = client.post(
        "/m/flow/notifications", data={"_action": "save", "csrf_token": "wrong", **NOTIFY}
    )
    assert r.status_code == 403
    assert not [s for s in world.flow.seen if s.method == "PUT"]


@pytest.mark.concept("3.4")
def test_invalid_input_is_not_sent_and_errors_are_linked(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = save(
        client, "/m/assist/assistant", {"assistant.name": "x" * 30, "assistant.proactivity": "9"}
    )
    assert r.status_code == 422  # type: ignore[attr-defined]
    page = r.text  # type: ignore[attr-defined]
    assert not [s for s in world.assist.seen if s.method == "PUT"]
    assert 'href="#assistant--name"' in page
    assert 'href="#assistant--proactivity"' in page
    assert 'aria-invalid="true"' in page
    # What the person typed stays in the form.
    assert 'value="' + "x" * 30 + '"' in page


@pytest.mark.concept("3.2", "3.4")
def test_module_422_errors_are_shown_per_field_from_the_catalogue(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.reject = {"name": "name_taken", "proactivity": "above_ceiling"}
    r = save(
        client, "/m/assist/assistant", {"assistant.name": "Fiona", "assistant.proactivity": "5"}
    )
    assert r.status_code == 422  # type: ignore[attr-defined]
    page = r.text  # type: ignore[attr-defined]
    assert 'href="#assistant--name"' in page
    # Unknown codes appear as plain code text, never as module prose.
    assert "name_taken" in page and "above_ceiling" in page
    assert "Das Modul hat den Wert abgelehnt" in page


@pytest.mark.concept("3.2", "10")
def test_conflict_412_shows_a_clear_message_and_reloads(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/m/flow/notifications").text
    token, seen = hidden(page, "csrf_token"), hidden(page, "_etag")
    assert seen == world.flow.etag(ANNA, "notifications")
    # Someone changes the group elsewhere in between (second tab, module page).
    world.flow.set(
        ANNA, "notifications", {"channels": ["chat"], "quiet_hours": True, "digest": "daily"}
    )
    r = client.post(
        "/m/flow/notifications",
        data={"csrf_token": token, "_etag": seen, "_action": "save", **NOTIFY},
    )
    assert r.status_code == 409
    assert "inzwischen an anderer Stelle geändert" in r.text
    assert "Prüfen Sie die aktuelle Fassung unten und ändern Sie erneut." in r.text
    # The reloaded form shows the current values of the module.
    assert 'name="notifications.digest" value="daily" checked' in r.text
    assert world.flow.get(ANNA, "notifications")["channels"] == ["chat"]


@pytest.mark.concept("3.6")
def test_step_up_required_leads_through_a_fresh_sign_in(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.flow.step_up_window = 0  # the sign-in above is already too old
    token = csrf(client, "/m/flow/deputies")
    form = {
        "csrf_token": token,
        "deputies.delegate.q": "Ben",
        "deputies.delegate": "p-ben",
        "deputies.folder": "all",
        "deputies.until": "2099-01-01",
    }
    # until too far in the future is checked by the area first
    r = client.post("/m/flow/deputies/items", data=form)
    assert r.status_code == 422
    form["deputies.until"] = (dt.date.today() + dt.timedelta(days=10)).isoformat()
    r = client.post("/m/flow/deputies/items", data=form)
    assert r.status_code == 303
    assert r.headers["location"] == "/auth/step-up?next=%2Fm%2Fflow%2Fdeputies"
    r = client.get(r.headers["location"])
    q = query(r.headers["location"])
    assert q["prompt"] == "login" and q["max_age"] == "300"
    world.flow.step_up_window = 300
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.headers["location"] == "/m/flow/deputies"
    page = client.get("/m/flow/deputies").text
    # The entered values come back so the person only confirms once more.
    assert "Bitte noch einmal" in page
    # The search runs again, so the chosen person is offered and checked.
    assert 'value="p-ben" id="deputies--delegate-1" checked' in page
    token = csrf(client, "/m/flow/deputies")
    form["csrf_token"] = token
    r = client.post("/m/flow/deputies/items", data=form)
    assert r.status_code == 303
    assert world.flow.items[(ANNA, "deputies")][0]["fields"]["delegate"] == "p-ben"


@pytest.mark.concept("3.6")
def test_sensitive_group_says_a_fresh_sign_in_may_be_needed(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    page = client.get("/m/flow/deputies").text
    assert "erneut anmelden" in page


@pytest.mark.concept("3.7")
def test_unreachable_module_shows_structure_without_values_and_no_saving(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/m/docs/inbox")
    assert r.status_code == 200
    assert "Bei neuen Dokumenten melden" in r.text
    assert "Dokumente ist gerade nicht erreichbar." in r.text
    assert "<fieldset disabled" in r.text
    r = client.post(
        "/m/docs/inbox",
        data={"csrf_token": csrf(client, "/m/docs/inbox"), "_action": "save", "inbox.notify": "on"},
    )
    assert r.status_code == 503
    # Another module stays fully usable meanwhile.
    assert save(client, "/m/flow/notifications", NOTIFY).status_code == 303  # type: ignore[attr-defined]


@pytest.mark.concept("3.1")
def test_a_widening_runtime_entry_is_dropped_and_never_offered(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    world.flow.runtime["notifications"] = {
        "options": {
            "digest": [{"value": v} for v in ("off", "daily", "hourly")],
            "channels": CHANNELS,
        }
    }
    r = client.get("/m/flow/notifications")
    assert "über seine Erklärung hinaus" in r.text
    assert 'value="hourly"' not in r.text
    assert "<fieldset disabled" not in r.text
    # The declaration still holds: saving works, an undeclared value is refused.
    assert save(client, "/m/flow/notifications", NOTIFY).status_code == 303  # type: ignore[attr-defined]
    bad = {**NOTIFY, "notifications.digest": "hourly"}
    assert save(client, "/m/flow/notifications", bad).status_code == 422  # type: ignore[attr-defined]


# -- comfort ---------------------------------------------------------------------


@pytest.mark.concept("3.4", "11")
def test_channel_order_moves_without_javascript_and_without_saving(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = stamps(client, "/m/flow/notifications")
    data = {**token, "_action": "move:channels:chat:up", **NOTIFY}
    r = client.post("/m/flow/notifications", data=data)
    assert r.status_code == 200
    page = r.text
    assert page.index('value="chat"') < page.index('value="mail"')
    assert "noch nicht gespeichert" in page
    assert not [s for s in world.flow.seen if s.method == "PUT"]


@pytest.mark.concept("3.6")
@pytest.mark.parametrize("version", [None, "", "abc", '"é"'])
@pytest.mark.parametrize("action", ["save", "undo", "reset", "move:channels:chat:up"])
def test_settings_without_the_version_of_the_page_are_not_written(
    client: TestClient, world: World, version: str | None, action: str
) -> None:
    sign_in(client, world.idp, "anna")
    page = "/m/flow/notifications"
    save(client, page, NOTIFY)
    before = dict(world.flow.get(ANNA, "notifications"))
    puts = len([s for s in world.flow.seen if s.method == "PUT"])
    sent = {**stamps(client, page), **NOTIFY, "_action": action, "notifications.digest": "off"}
    del sent["_etag"]
    if version is not None:
        sent["_etag"] = version
    r = client.post(page, data=sent)
    assert r.status_code == 409
    assert "inzwischen an anderer Stelle geändert" in html.unescape(r.text)
    assert len([s for s in world.flow.seen if s.method == "PUT"]) == puts
    assert world.flow.get(ANNA, "notifications") == before
    # What the form shows now is what the module holds, with its version.
    assert hidden(r.text, "_etag") == stamps(client, page)["_etag"]


@pytest.mark.concept("3.4")
def test_undo_writes_the_previous_values_back(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    save(client, "/m/flow/notifications", NOTIFY)
    assert world.flow.get(ANNA, "notifications")["digest"] == "daily"
    token = stamps(client, "/m/flow/notifications")
    r = client.post("/m/flow/notifications", data={**token, "_action": "undo"})
    assert r.status_code == 303
    assert world.flow.get(ANNA, "notifications") == {
        "channels": ["mail"],
        "quiet_hours": False,
        "digest": "off",
    }


@pytest.mark.concept("3.4")
def test_reset_writes_the_declared_defaults(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.set(
        ANNA,
        "assistant",
        {"name": "Ada", "proactivity": 5, "topics": ["tasks"], "focus_time": None, "holiday": None},
    )
    token = stamps(client, "/m/assist/assistant")
    r = client.post("/m/assist/assistant", data={**token, "_action": "reset"})
    assert r.status_code == 303
    assert world.assist.get(ANNA, "assistant") == {
        "name": "Fido",
        "proactivity": 2,
        "topics": ["mail"],
        "focus_time": None,
        "holiday": None,
    }


@pytest.mark.concept("3.4")
def test_search_finds_titles_and_hints_of_all_modules(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    r = client.get("/search", params={"q": "ruhezeit"})
    assert r.status_code == 200
    assert 'href="/m/flow/notifications#notifications--quiet_hours"' in r.text
    r = client.get("/search", params={"q": "nur auf anfrage"})
    assert 'href="/m/assist/assistant#assistant--proactivity"' in r.text
    r = client.get("/search", params={"q": "<script>"})
    assert "<script>" not in r.text


@pytest.mark.concept("3.4")
def test_unknown_module_or_group_is_404(client: TestClient, world: World) -> None:
    sign_in(client, world.idp, "anna")
    assert client.get("/m/nope/x").status_code == 404
    assert client.get("/m/flow/nope").status_code == 404


# -- shapes of the connected modules ----------------------------------------------


@pytest.mark.concept("3.2")
def test_modules_are_called_with_scheme_and_port_of_the_registry(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    client.get("/")
    urls = {str(q.url) for q in world.net.seen if q.url.host in ("flow-api", "assist-api")}
    assert "https://flow-api:8444/api/v1/me/settings" in urls
    assert "http://assist-api:8000/api/v1/me/personal-settings" in urls


@pytest.mark.concept("3.6")
def test_step_up_answer_with_max_age_is_understood(client: TestClient, world: World) -> None:
    world.assist.sensitive.add("assistant")
    world.assist.step_up_window = -1
    sign_in(client, world.idp, "anna")
    r = save(client, "/m/assist/assistant", ASSISTANT)
    assert r.status_code == 303  # type: ignore[attr-defined]
    assert r.headers["location"] == "/auth/step-up?next=%2Fm%2Fassist%2Fassistant"  # type: ignore[attr-defined]


@pytest.mark.concept("3.4")
def test_a_module_message_is_shown_as_text_next_to_its_code(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    world.assist.reject = {"name": "not_allowed"}
    r = save(client, "/m/assist/assistant", ASSISTANT)
    assert r.status_code == 422  # type: ignore[attr-defined]
    assert "Nicht möglich: not_allowed" in r.text  # type: ignore[attr-defined]
    world.assist.reject = {"topics": "not_an_option"}
    r = save(client, "/m/assist/assistant", ASSISTANT)
    assert "Bitte eine der angebotenen Möglichkeiten wählen." in r.text  # type: ignore[attr-defined]


@pytest.mark.concept("3.1")
def test_a_boolean_fixed_by_the_module_cannot_be_switched(client: TestClient, world: World) -> None:
    world.flow.runtime["notifications"] = {
        "options": {"channels": CHANNELS, "quiet_hours": [{"value": False}]}
    }
    sign_in(client, world.idp, "anna")
    page = client.get("/m/flow/notifications").text
    box = page[page.index('id="notifications--quiet_hours"') - 200 :]
    assert "disabled" in box[: box.index(">", 200) + 1]
    r = save(client, "/m/flow/notifications", NOTIFY)  # NOTIFY asks for quiet hours on
    assert r.status_code == 303  # type: ignore[attr-defined]
    assert world.flow.get(ANNA, "notifications")["quiet_hours"] is False


@pytest.mark.concept("3.2", "3.6")
@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (428, {"code": "precondition_required"}, "stale"),
        (412, {"code": "FLOW-ME-SETTINGS-STALE", "contract_code": "stale"}, "stale"),
        (403, {"code": "FLOW-ME-STEP-UP-REQUIRED", "contract_code": "step_up_required"}, "step_up"),
        (403, {"code": "step_up_required", "max_age": 300}, "step_up"),
        (403, {"code": "forbidden"}, "forbidden"),
        (409, {"code": "not_allowed_now"}, "not_now"),
        (
            422,
            {"code": "invalid", "errors": [{"pointer": "/values/x", "code": "duplicate"}]},
            "invalid",
        ),
        # MF-09: a 5xx reads as "nicht erreichbar".
        (500, {}, "unreachable"),
    ],
)
def test_write_answers_of_either_shape_are_understood(
    world: World, status: int, body: dict[str, object], expected: str
) -> None:
    client = ModuleClient(world.settings, None, None)  # type: ignore[arg-type]
    result = client._write_result(status, json.dumps(body).encode(), None)  # noqa: SLF001
    assert result.status == expected


@pytest.mark.concept("3.4")
@pytest.mark.parametrize(
    ("pointer", "key"),
    [
        ("/digest", "digest"),
        ("/channels/0", "channels"),
        ("", ""),
    ],
)
def test_error_pointers_name_the_field_of_the_plain_body(
    world: World, pointer: str, key: str
) -> None:
    client = ModuleClient(world.settings, None, None)  # type: ignore[arg-type]
    body = {"errors": [{"pointer": pointer, "code": "not_an_option"}]}
    result = client._write_result(422, json.dumps(body).encode(), None)  # noqa: SLF001
    assert result.errors == {key: "invalid_choice"}


# -- values the area could not read ------------------------------------------------


@pytest.mark.concept("3.4")
def test_a_field_the_area_cannot_offer_keeps_the_module_value_on_save(
    client: TestClient, world: World
) -> None:
    """Runtime options without titles are dropped, so `channels` is not offered; saving
    another field of the group must write the module's own value back, not null."""
    world.flow.set(
        ANNA, "notifications", {"channels": ["mail"], "quiet_hours": False, "digest": "off"}
    )
    world.flow.runtime["notifications"] = {"options": {"channels": [{"value": "mail"}]}}
    sign_in(client, world.idp, "anna")
    r = save(client, "/m/flow/notifications", {"notifications.digest": "daily"})
    assert r.status_code == 303, r.text  # type: ignore[attr-defined]
    stored = world.flow.get(ANNA, "notifications")
    assert stored["channels"] == ["mail"]
    assert stored["digest"] == "daily"


@pytest.mark.concept("3.4")
def test_a_value_the_area_cannot_read_is_kept_when_the_person_leaves_the_field_empty(
    client: TestClient, world: World
) -> None:
    """A value outside the declaration is shown as empty; an untouched empty field
    keeps the module's value instead of clearing it."""
    world.flow.set(
        ANNA, "notifications", {"channels": ["mail"], "quiet_hours": False, "digest": "hourly"}
    )
    sign_in(client, world.idp, "anna")
    r = save(
        client,
        "/m/flow/notifications",
        {"notifications.channels": ["mail"], "notifications.quiet_hours": "on"},
    )
    assert r.status_code == 303, r.text  # type: ignore[attr-defined]
    stored = world.flow.get(ANNA, "notifications")
    assert stored["digest"] == "hourly"
    assert stored["quiet_hours"] is True


# -- answers the area cannot parse -----------------------------------------------------

DEEP = b"[" * 100_000 + b"]" * 100_000


@pytest.mark.concept("3.6")
def test_a_deeply_nested_settings_answer_marks_only_that_module_invalid(
    client: TestClient, world: World
) -> None:
    world.flow.raw_body = DEEP
    sign_in(client, world.idp, "anna")
    home = client.get("/")
    assert home.status_code == 200
    assert "Fido" in client.get("/m/assist/assistant").text
    page = client.get("/m/flow/notifications")
    assert page.status_code == 200
    # MF-09: an answer outside the contract reads as "nicht erreichbar", without values.
    assert "Abläufe ist gerade nicht erreichbar." in page.text


@pytest.mark.concept("3.6")
def test_a_deeply_nested_write_answer_is_a_refusal_not_a_crash(
    client: TestClient, world: World
) -> None:
    sign_in(client, world.idp, "anna")
    token = stamps(client, "/m/assist/assistant")
    world.assist.raw_write = DEEP
    r = client.post("/m/assist/assistant", data={**token, "_action": "save", **ASSISTANT})
    assert r.status_code in (303, 502), r.text
