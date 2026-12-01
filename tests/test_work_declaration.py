"""The declaration of the workplace (personal-area contract version 2) is read and shown.

The workplace declares its settings for the personal area: a group of conversation
settings with runtime options, notes for the model as multiline text that is content
of the person, and its mail accounts as a collection with the role accounts that the
person may only delete here (adding one needs the workplace's own sign-in).
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from test_contract_v2 import catalog, catalog_doc, me_entry

from app.core.fields import parse_form
from app.core.registry import parse_module
from app.main import create_app
from conftest import PUBLIC_URL, World, csrf, hidden, sign_in
from standins.module import StandInModule

WORK_ME = me_entry(
    "work.me", "http://work-bff:8000/api/me/settings", "papaia-work-me", provider="papaia-work"
)


def _text(de: str, en: str) -> dict[str, str]:
    return {"de": de, "en": en}


def work_declaration() -> dict[str, Any]:
    return {
        "api": 2,
        "module": "papaia-work",
        "title": _text("Arbeitsplatz", "Workplace"),
        "exposes": "work.me",
        "data": {
            "summary": "/api/me/data/summary",
            "export": "/api/me/data/export",
            "erasure": "self",
            "categories": [
                {
                    "id": "conversations",
                    "erasure": "self",
                    "erasure_endpoint": "/api/me/data/conversations/erase",
                },
                {
                    "id": "analyses",
                    "erasure": "self",
                    "erasure_endpoint": "/api/me/data/analyses/erase",
                },
                {
                    "id": "mail_accounts",
                    "erasure": "self",
                    "erasure_endpoint": "/api/me/data/mail-accounts/erase",
                },
            ],
        },
        "groups": [
            {
                "id": "conversation",
                "title": _text("Gespräch", "Conversation"),
                "data_class": "personal",
                "settings": [
                    {
                        "key": "default_model",
                        "type": "choice",
                        "options": "runtime",
                        "title": _text("Standardmodell", "Default model"),
                    },
                    {
                        "key": "send_on_enter",
                        "type": "boolean",
                        "default": True,
                        "title": _text("Mit Enter senden", "Send with Enter"),
                    },
                    {
                        "key": "show_reasoning",
                        "type": "boolean",
                        "default": False,
                        "title": _text("Denkschritte zeigen", "Show reasoning"),
                    },
                    {
                        "key": "default_tools",
                        "type": "multi_choice",
                        "options": "runtime",
                        "title": _text(
                            "Funktionen in neuen Gesprächen", "Functions in new conversations"
                        ),
                    },
                ],
            },
            {
                "id": "notes",
                "title": _text("Notizen für das Modell", "Notes for the model"),
                "data_class": "personal",
                "settings": [
                    {
                        "key": "notes_enabled",
                        "type": "boolean",
                        "default": False,
                        "title": _text("Notizen verwenden", "Use notes"),
                    },
                    {
                        "key": "about_me",
                        "type": "multiline_text",
                        "max_length": 2000,
                        "content": True,
                        "title": _text("Über mich", "About me"),
                    },
                    {
                        "key": "answer_style",
                        "type": "multiline_text",
                        "max_length": 2000,
                        "content": True,
                        "title": _text("Antwortstil", "Answer style"),
                    },
                ],
            },
            {
                "id": "mail_accounts",
                "kind": "collection",
                "role": "accounts",
                "title": _text("Postfächer", "Mailboxes"),
                "data_class": "personal",
                "item": {
                    "fields": [
                        {
                            "key": "name",
                            "type": "text",
                            "max_length": 80,
                            "editable": False,
                            "title": _text("Name", "Name"),
                        },
                        {
                            "key": "address",
                            "type": "text",
                            "max_length": 254,
                            "editable": False,
                            "title": _text("Adresse", "Address"),
                        },
                    ]
                },
                "operations": ["delete"],
            },
        ],
    }


def work() -> Any:
    return parse_module(work_declaration(), catalog(WORK_ME))


def test_the_work_declaration_is_read_with_a_form_for_every_setting() -> None:
    module = work()
    assert [g.id for g in module.groups] == ["conversation", "notes", "mail_accounts"]
    notes = module.group("notes")
    assert all(f.supported for f in notes.fields)
    about = next(f for f in notes.fields if f.key == "about_me")
    assert (about.type, about.max_length, about.content, about.editable) == (
        "multiline_text",
        2000,
        True,
        True,
    )
    conversation = module.group("conversation")
    assert {f.key for f in conversation.fields if f.runtime_options} == {
        "default_model",
        "default_tools",
    }
    accounts = module.group("mail_accounts")
    assert accounts.role == "accounts"
    assert tuple(accounts.operations) == ("delete",)


@pytest.mark.parametrize(
    ("typed", "value", "error"),
    [
        (
            "Ich arbeite im Vertrieb.\r\nBitte kurz antworten.",
            "Ich arbeite im Vertrieb.\nBitte kurz antworten.",
            None,
        ),
        ("eine\rzeile", "eine\nzeile", None),
        ("", "", None),
        ("x" * 2001, "x" * 2001, "too_long"),
    ],
)
def test_a_multiline_text_keeps_its_line_breaks_as_lf(
    typed: str, value: str, error: str | None
) -> None:
    notes = work().group("notes")
    fields = tuple(f for f in notes.fields if f.key == "about_me")
    values, errors = parse_form("notes", fields, {"notes.about_me": [typed]}, dt.date.today())
    assert values["about_me"] == value
    assert errors.get("about_me") == error


def test_a_multiline_default_must_fit_its_length() -> None:
    raw = work_declaration()
    raw["groups"][1]["settings"][1]["default"] = "x" * 2001
    with pytest.raises(ValueError, match="default"):
        parse_module(raw, catalog(WORK_ME))


def _work_pages(world: World) -> StandInModule:
    work_api = StandInModule(
        idp=world.idp,
        audience="papaia-work-me",
        base_path="/api/me/settings",
        groups={
            "notes": {
                "notes_enabled": True,
                "about_me": "Zeile eins\nZeile zwei",
                "answer_style": "",
            }
        },
        contract=2,
    )
    world.net.add("work-bff", work_api.app())
    path = world.config_dir / "personal-settings" / "registry.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    declaration = work_declaration()
    declaration["groups"] = [declaration["groups"][1]]
    raw["modules"].append(declaration)
    path.write_text(json.dumps(raw), encoding="utf-8")
    (world.config_dir / "platform").mkdir()
    (world.config_dir / "platform" / "services.json").write_text(
        json.dumps(catalog_doc(WORK_ME)), encoding="utf-8"
    )
    return work_api


def test_the_notes_page_shows_text_areas_and_saves_lf(world: World) -> None:
    work_api = _work_pages(world)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as client:
        sign_in(client, world.idp, "anna")
        page = client.get("/m/papaia-work/notes")
        assert page.status_code == 200, page.text
        assert (
            '<textarea id="notes--about_me" name="notes.about_me" rows="6" maxlength="2000"'
            in page.text
        )
        assert "Zeile eins\nZeile zwei</textarea>" in page.text
        assert "This setting can only be changed in the module." not in page.text
        assert "Diese Einstellung" not in page.text
        saved = client.post(
            "/m/papaia-work/notes",
            data={
                "csrf_token": csrf(client, "/m/papaia-work/notes"),
                "_etag": hidden(page.text, "_etag"),
                "_action": "save",
                "notes.notes_enabled": "on",
                "notes.about_me": "Eins\r\nZwei",
                "notes.answer_style": "Kurz.",
            },
        )
        assert saved.status_code == 303, saved.text
    (put,) = [s for s in work_api.seen if s.method == "PUT"]
    assert put.path == "/api/me/settings/notes"
    body = json.loads(put.body)
    assert body["about_me"] == "Eins\nZwei"
    assert body["answer_style"] == "Kurz."
