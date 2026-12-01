"""Channels switched off by the operator in `prefs` (ME-07-A7, MF-40, D-02 `GET /api/v1/channels`).

The operator switches a channel off for the installation with
`PREFS_DISABLED_CHANNELS`. `GET /api/v1/channels` names every channel with its
state, for the person's token and for the notify service accounts that already
read preferences. A write that newly chooses a switched-off channel is refused
with the kit's error envelope and one audit row; a stored choice is kept and
the person's answer names the effective channel.

The recorded answers under tests/recorded/channels/ are what Flow and
Assistant read; each one is replayed here and the answer must equal it.

Runs against a stand-in realm and SQLite, like tests/test_prefs.py.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_prefs import ANNA_NOTIFICATIONS, CORRELATION, ME, RecordingTransport, Store
from value_checks import assert_values_absent

from prefs import model
from prefs.config import DatabaseSettings, PrefsSettings
from prefs.main import create_app
from prefs.migrations import migrate
from prefs.store import Database
from standins.realm import ANNA, ISSUER, Realm, write_allowlist

CHANNELS = "/api/v1/channels"
SERVICE_SUB = "5e1f0c2d-0000-4000-8000-0000000000c1"
RECORDED = Path(__file__).parent / "recorded" / "channels"


def _store(tmp_path: Path, disabled: str, **relay: Any) -> Store:
    realm = Realm()
    allowlist = write_allowlist(
        tmp_path / "azp-allowlist.json",
        {
            "papaia-me": ["read", "write"],
            "svc-assist-notify": ["read"],
            "svc-flow-notify": ["read"],
            "svc-flow-events": ["read"],
        },
    )
    settings = PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"),
        default_time_zone="Europe/Berlin",
        disabled_channels=model.parse_disabled_channels(disabled),
        **relay,
    )
    database = Database(settings.database)
    migrate(database)
    transport = RecordingTransport()
    app = create_app(settings, jwks=realm.jwks, transport=transport, database=database)
    return Store(TestClient(app, raise_server_exceptions=True), realm, database, transport)


@pytest.fixture
def open_store(tmp_path: Path) -> Iterator[Store]:
    """Every channel available: the operator switched nothing off."""
    yield _store(tmp_path, "")


@pytest.fixture
def mail_off(tmp_path: Path) -> Iterator[Store]:
    """Stand-in operator setting of ME-07-A7: mail switched off for the installation."""
    yield _store(tmp_path, "mail")


def _service(store: Store, azp: str = "svc-assist-notify", **kw: Any) -> dict[str, str]:
    kw.setdefault("roles", ["prefs-read"])
    return store.auth(SERVICE_SUB, azp=azp, person=False, **kw)


# -- operator setting, checked at start ------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", frozenset()),
        ("mail", frozenset({"mail"})),
        (" mail , chat_window ", frozenset({"mail", "chat_window"})),
    ],
)
def test_the_operator_setting_names_known_channels(raw: str, expected: frozenset[str]) -> None:
    assert model.parse_disabled_channels(raw) == expected
    env = {"OIDC_ISSUER": "https://idp.test/realms/papaia", "PREFS_DISABLED_CHANNELS": raw}
    assert PrefsSettings.from_env(env).disabled_channels == expected


@pytest.mark.parametrize("raw", ["sms", "mail,mail", "mail,", ",", "Mail", "mail;chat_window"])
def test_an_unknown_or_malformed_operator_setting_stops_the_start(raw: str) -> None:
    env = {"OIDC_ISSUER": "https://idp.test/realms/papaia", "PREFS_DISABLED_CHANNELS": raw}
    with pytest.raises(ValueError, match="PREFS_DISABLED_CHANNELS"):
        PrefsSettings.from_env(env)


# -- GET /api/v1/channels ----------------------------------------------------------------


def test_without_a_switch_every_channel_is_enabled(open_store: Store) -> None:
    r = open_store.client.get(CHANNELS, headers=open_store.auth(ANNA))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "channels": [
            {"channel": "chat_window", "state": "enabled"},
            {"channel": "mail", "state": "enabled"},
        ],
        "effective_channel": "mail",
    }
    assert r.headers["Cache-Control"] == "no-store"


@pytest.mark.concept("ME-07-A7")
def test_a7_the_person_reads_the_switched_off_channel_and_the_effective_one(
    tmp_path: Path,
) -> None:
    # Anna chose mail before the operator switched it off and restarted prefs.
    before = _store(tmp_path, "")
    assert before.write(ANNA, ANNA_NOTIFICATIONS).status_code == 200
    mail_off = _store(tmp_path, "mail")
    r = mail_off.client.get(CHANNELS, headers=mail_off.auth(ANNA, correlation="c-ch-1"))
    assert r.status_code == 200, r.text
    assert r.headers[CORRELATION] == "c-ch-1"
    body = r.json()
    assert body["channels"] == [
        {"channel": "chat_window", "state": "enabled"},
        {"channel": "mail", "state": "disabled", "reason": "operator"},
    ]
    # The stored choice is kept; the effective channel is the fallback.
    assert body["effective_channel"] == "chat_window"
    assert mail_off.read(ANNA)["preferred_channel"] == "mail"
    assert mail_off.read(ANNA)["fallback_channel"] == "chat_window"


@pytest.mark.concept("ME-07-A7")
def test_a7_without_an_enabled_fallback_nothing_is_delivered_through_a_channel(
    tmp_path: Path,
) -> None:
    # Chosen before the switch: preferred mail, no fallback channel.
    before = _store(tmp_path, "")
    assert before.write(ANNA, {"fallback_channel": "none"}).status_code == 200
    store = _store(tmp_path, "mail")
    body = store.client.get(CHANNELS, headers=store.auth(ANNA)).json()
    assert body["effective_channel"] == "none"
    assert store.read(ANNA)["fallback_channel"] == "none"


@pytest.mark.parametrize("azp", ["svc-assist-notify", "svc-flow-notify"])
def test_the_notify_accounts_read_the_channel_states_only(mail_off: Store, azp: str) -> None:
    r = mail_off.client.get(CHANNELS, headers=_service(mail_off, azp))
    assert r.status_code == 200, r.text
    # No person is named, so no effective channel; readers compute it from the
    # person's preferences they already read (README "Channels").
    assert r.json() == {
        "channels": [
            {"channel": "chat_window", "state": "enabled"},
            {"channel": "mail", "state": "disabled", "reason": "operator"},
        ]
    }
    assert r.headers["Cache-Control"] == "private, max-age=300"
    assert mail_off.audit_rows() == []


@pytest.mark.parametrize(
    ("claims", "status", "recorded"),
    [
        ({"azp": "svc-flow-events", "person": False, "roles": ["prefs-read"]}, 403, True),
        ({"azp": "svc-assist-notify", "person": False}, 403, True),
        ({"azp": "papaia-me", "roles": ["prefs-read"], "aud": "papaia-me"}, 401, True),
        # Refused before the identity is verified: the row goes to the service
        # log (kit contract/authz.md), as on every other route.
        ({"azp": "papaia-studio", "person": False, "roles": ["prefs-read"]}, 401, False),
    ],
    ids=["not-a-reader", "no-role", "foreign-audience", "not-released"],
)
def test_other_callers_do_not_read_the_channels(
    mail_off: Store, claims: dict[str, Any], status: int, recorded: bool
) -> None:
    sub = ANNA if claims.get("person", True) else SERVICE_SUB
    r = mail_off.client.get(CHANNELS, headers=mail_off.auth(sub, correlation="c-ch-x", **claims))
    assert r.status_code == status, r.text
    assert "channels" not in r.json()
    rows = mail_off.audit_rows()
    assert [row["result"] for row in rows] == (["denied"] if recorded else [])
    assert all(row["correlation_id"] == "c-ch-x" for row in rows)


@pytest.mark.parametrize("query", ["?sub=" + ANNA, "?x=1", "?channel=mail"])
def test_the_channels_route_takes_no_parameters(mail_off: Store, query: str) -> None:
    r = mail_off.client.get(CHANNELS + query, headers=mail_off.auth(ANNA))
    assert r.status_code == 400, r.text
    assert r.json()["class"] == "invalid_input"
    assert [row["error_code"] for row in mail_off.audit_rows()] == ["PK-INPUT-001"]


def test_no_person_facing_route_switches_a_channel(mail_off: Store) -> None:
    for method in ("put", "post", "patch", "delete"):
        r = mail_off.client.request(
            method, CHANNELS, json={"mail": "enabled"}, headers=mail_off.auth(ANNA)
        )
        assert r.status_code == 405, (method, r.text)
    body = mail_off.client.get(CHANNELS, headers=mail_off.auth(ANNA)).json()
    assert body["channels"][1]["state"] == "disabled"


# -- PUT that chooses a switched-off channel ---------------------------------------------


@pytest.mark.concept("ME-07-A7")
@pytest.mark.parametrize(
    "change",
    [
        {"preferred_channel": "mail", "fallback_channel": "chat_window"},
        {"preferred_channel": "chat_window", "fallback_channel": "mail"},
    ],
    ids=["preferred", "fallback"],
)
def test_a7_choosing_a_switched_off_channel_is_refused(
    tmp_path: Path, change: dict[str, str]
) -> None:
    store = _store(tmp_path, "mail")
    moved = {"preferred_channel": "chat_window", "fallback_channel": "none"}
    assert store.write(ANNA, moved).status_code == 200
    before = store.read(ANNA)
    r = store.write(ANNA, change, correlation="c-off-1")
    assert r.status_code == 422, r.text
    body = r.json()
    assert body["class"] == "invalid_input"
    assert body["code"] == "PK-INPUT-001"
    assert body["contract_code"] == "channel_disabled"
    assert store.read(ANNA) == before
    denied = [row for row in store.audit_rows() if row["result"] == "denied"]
    assert len(denied) == 1
    assert (denied[0]["operation"], denied[0]["correlation_id"]) == ("write_own", "c-off-1")
    assert denied[0]["error_code"] == "PK-INPUT-001"
    assert_values_absent(denied[0], ("mail",))


@pytest.mark.concept("ME-07-A7")
def test_a7_a_kept_choice_does_not_block_other_changes(mail_off: Store) -> None:
    # The stored default prefers mail; changing the quiet hours keeps it.
    r = mail_off.write(ANNA, {"quiet_hours": ANNA_NOTIFICATIONS["quiet_hours"]})
    assert r.status_code == 200, r.text
    assert r.json()["preferred_channel"] == "mail"
    # Moving away from the switched-off channel is allowed.
    r = mail_off.write(ANNA, {"preferred_channel": "chat_window", "fallback_channel": "none"})
    assert r.status_code == 200, r.text
    body = mail_off.client.get(CHANNELS, headers=mail_off.auth(ANNA)).json()
    assert body["effective_channel"] == "chat_window"


def test_the_record_route_is_unchanged_by_the_switch(mail_off: Store) -> None:
    r = mail_off.client.get(ME, headers=mail_off.auth(ANNA))
    assert r.status_code == 200
    assert "channels" not in r.json() and "effective_channel" not in r.json()


# -- recorded answers for the readers in Flow and Assistant -------------------------------


def _recordings() -> list[Path]:
    return sorted(RECORDED.glob("*.json"))


def test_the_recordings_exist() -> None:
    assert {p.name for p in _recordings()} == {
        "get-person-mail-off.json",
        "get-service-mail-off.json",
        "get-service-all-on.json",
        "put-422-channel-disabled.json",
    }


@pytest.mark.parametrize("path", _recordings(), ids=lambda p: p.name)
def test_the_recorded_answers_match_the_service(tmp_path: Path, path: Path) -> None:
    recording = json.loads(path.read_text(encoding="utf-8"))
    store = _store(tmp_path, recording["operator"]["PREFS_DISABLED_CHANNELS"])
    request = recording["request"]
    correlation = request["headers"][CORRELATION.lower()]
    if request["token"] == "person":
        headers = store.auth(ANNA, correlation=correlation)
    else:
        headers = _service(store, request["token"], correlation=correlation)
    if request["method"] == "PUT":
        etag = store.read(ANNA)["etag"]
        headers["If-Match"] = f'"{etag}"'
    r = store.client.request(
        request["method"], request["path"], json=request.get("body"), headers=headers
    )
    expected = recording["response"]
    assert r.status_code == expected["status"]
    for name, value in expected["headers"].items():
        assert r.headers[name] == value, name
    assert r.json() == expected["body"]


# Relay set up, Mein Bereich without an https address: no link for the mail's footer.
NO_LINK = {
    "smtp_host": "smtp-relay",
    "mail_from": "papaia@example.org",
    "installation_name": "Musterfirma",
    "notifications_url": "",
}


def test_without_the_link_of_mein_bereich_mail_is_off_with_its_reason(tmp_path: Path) -> None:
    store = _store(tmp_path, "", **NO_LINK)
    r = store.client.get(CHANNELS, headers=store.auth(ANNA))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "channels": [
            {"channel": "chat_window", "state": "enabled"},
            {"channel": "mail", "state": "disabled", "reason": "no_address"},
        ],
        "effective_channel": "chat_window",
    }


def test_without_the_link_of_mein_bereich_choosing_mail_is_refused(tmp_path: Path) -> None:
    store = _store(tmp_path, "", **NO_LINK)
    moved = {"preferred_channel": "chat_window", "fallback_channel": "none"}
    assert store.write(ANNA, moved).status_code == 200
    r = store.write(ANNA, {"preferred_channel": "mail"})
    assert r.status_code == 422, r.text
    assert r.json()["contract_code"] == "channel_disabled"
