"""Preference store `prefs` (architecture D-02, RE-08, RE-44; PLT-84, PLT-28, ME-07).

The store is the one source of notification, language, appearance and time
zone preferences. A person reads and writes only their own record through
`/api/v1/preferences/me` with a token of the audience `papaia-prefs`; every
write leaves one `papaia.audit/1` row with field names, never values.

Runs against a stand-in realm and SQLite; with `PREFS_TEST_POSTGRES=<host>:<port>`
(and `PREFS_TEST_POSTGRES_PASSWORD`) every test also runs against PostgreSQL.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient
from value_checks import assert_values_absent, assert_values_absent_in_text

from conftest import FrozenClock
from prefs.config import WRITER, AuditSettings, DatabaseSettings, PrefsSettings
from prefs.main import create_app
from prefs.migrations import migrate
from prefs.relay import ME_WEB_WRITER, RELAY_PATH, SIGNATURE_HEADER, encode, new_relay_id, sign
from prefs.store import Database
from standins.realm import ANNA, BEN, ISSUER, Realm, write_allowlist
from token_checks import assert_no_jwt_in_text

ME = "/api/v1/preferences/me"
CORRELATION = "X-Papaia-Correlation-Id"

# PLT-84-A1 in the wording of change Ä-13.
ANNA_NOTIFICATIONS: dict[str, Any] = {
    "preferred_channel": "mail",
    "fallback_channel": "chat_window",
    "fallback_after": 10,
    "quiet_hours": {
        "enabled": True,
        "start": "20:00",
        "end": "07:00",
        "days": ["mo", "di", "mi", "do", "fr"],
    },
    "time_zone": "Europe/Berlin",
}


class RecordingTransport:
    """Audit ingest stand-in; the delivery loop only runs inside the app's lifespan."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []

    def send(self, body: bytes) -> bytes:
        self.bodies.append(body)
        rows = [json.loads(line) for line in body.decode().splitlines()]
        acks = [{"source_seq": r["source_seq"], "seq": r["source_seq"]} for r in rows]
        return json.dumps({"acknowledged": acks}).encode()


@dataclass
class Store:
    client: TestClient
    realm: Realm
    database: Database
    transport: RecordingTransport
    # The frozen clock the service, its audit rows and the realm's tokens share
    # (`store` fixture); None where the service runs on the wall clock.
    clock: FrozenClock | None = None

    def auth(
        self, sub: str, *, if_match: str | None = None, correlation: str | None = None, **kw: Any
    ) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.realm.token(sub, **kw)}"}
        if if_match is not None:
            headers["If-Match"] = if_match
        if correlation is not None:
            headers[CORRELATION] = correlation
        return headers

    def read(self, sub: str, **kw: Any) -> dict[str, Any]:
        r = self.client.get(ME, headers=self.auth(sub, **kw))
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        assert r.headers["ETag"] == f'"{body["etag"]}"'
        return body

    def write(self, sub: str, changes: dict[str, Any], **kw: Any) -> Any:
        etag = self.read(sub)["etag"]
        return self.client.put(ME, json=changes, headers=self.auth(sub, if_match=f'"{etag}"', **kw))

    def audit_rows(self) -> list[dict[str, Any]]:
        with self.database.transaction() as conn:
            rows, _ = Database.run(conn, "SELECT body FROM audit_outbox ORDER BY source_seq")
        return [json.loads(row[0]) for row in rows]

    def raw_audit(self) -> str:
        return "\n".join(json.dumps(row) for row in self.audit_rows())


def _database(kind: str, tmp_path: Path) -> DatabaseSettings:
    if kind == "sqlite":
        return DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3")
    target = os.environ.get("PREFS_TEST_POSTGRES")
    if not target:
        pytest.skip(
            "PREFS_TEST_POSTGRES not set; PostgreSQL runs in `make test-postgres` (CI job postgres)"
        )
    host, _, port = target.rpartition(":")
    password_file = tmp_path / "db-password"
    password_file.write_text(os.environ["PREFS_TEST_POSTGRES_PASSWORD"], encoding="utf-8")
    return DatabaseSettings(
        dialect="postgres",
        host=host,
        port=int(port),
        name="prefs",
        user="prefs",
        password_file=password_file,
    )


@pytest.fixture(params=["sqlite", "postgres"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path, frozen_clock: FrozenClock
) -> Iterator[Store]:
    database_settings = _database(request.param, tmp_path)
    realm = Realm(clock=frozen_clock)
    allowlist = write_allowlist(
        tmp_path / "azp-allowlist.json",
        {
            "papaia-me": ["read", "write"],
            "papaia-flow": ["read", "write"],
            "svc-assist-notify": ["read"],
            "svc-flow-notify": ["read"],
            # Released for reading but no reader of preferences (D-02 route table).
            "svc-flow-events": ["read"],
        },
    )
    settings = PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=database_settings,
        default_time_zone="Europe/Berlin",
    )
    database = Database(settings.database)
    migrate(database)
    if request.param == "postgres":
        database.clear()
    transport = RecordingTransport()
    app = create_app(
        settings, jwks=realm.jwks, transport=transport, database=database, clock=frozen_clock
    )
    yield Store(
        TestClient(app, raise_server_exceptions=True), realm, database, transport, frozen_clock
    )


# -- PLT-84-A4 (frozen wording) and the ticket's first test ----------------------


def test_anna_writes_and_reads_back_her_notification_preferences(store: Store) -> None:
    before = store.read(ANNA)
    r = store.write(ANNA, ANNA_NOTIFICATIONS)
    assert r.status_code == 200, r.text
    after = store.read(ANNA)
    for name, value in ANNA_NOTIFICATIONS.items():
        assert after[name] == value
    assert after["etag"] != before["etag"]
    assert r.json() == after
    # A second person is untouched.
    assert store.read(BEN)["preferred_channel"] == before["preferred_channel"]


def test_ben_cannot_write_for_anna(store: Store) -> None:
    anna_before = store.read(ANNA)
    r = store.client.put(
        f"/api/v1/preferences/{ANNA}",
        json={"preferred_channel": "chat_window"},
        headers=store.auth(BEN, if_match=f'"{anna_before["etag"]}"', correlation="c-ben-1"),
    )
    assert r.status_code == 403
    assert r.json()["class"] == "forbidden_or_not_found"
    assert store.read(ANNA) == anna_before
    denied = [row for row in store.audit_rows() if row["result"] == "denied"]
    assert len(denied) == 1
    assert denied[0]["sub"] == BEN
    assert denied[0]["correlation_id"] == "c-ben-1"
    assert denied[0]["effect"] == "write"
    for row in store.audit_rows():
        assert_values_absent(row, (ANNA,))


def test_ben_cannot_name_anna_in_his_own_write(store: Store) -> None:
    anna_before = store.read(ANNA)
    ben_before = store.read(BEN)
    r = store.write(BEN, {"sub": ANNA, "preferred_channel": "chat_window"})
    assert r.status_code == 400
    assert r.json()["class"] == "invalid_input"
    assert store.read(ANNA) == anna_before
    assert store.read(BEN) == ben_before


def test_another_persons_token_never_reaches_the_record(store: Store) -> None:
    store.write(ANNA, ANNA_NOTIFICATIONS)
    ben = store.read(BEN)
    assert ben["time_zone"] == "Europe/Berlin"
    assert ben["quiet_hours"]["enabled"] is False


# -- PLT-84-A1: audit with sub, field names without values, correlation id -------


# Synthetic values that no timestamp, id or default of the test produces: a time
# zone other than the default and UTC, minutes no frozen clock of the suite runs
# show, the channel that is not the default and days other than the default set.
SENTINEL_NOTIFICATIONS: dict[str, Any] = {
    "preferred_channel": "chat_window",
    "fallback_channel": "mail",
    "quiet_hours": {"enabled": True, "start": "21:47", "end": "05:13", "days": ["di", "do", "sa"]},
    "time_zone": "Pacific/Chatham",
}
SENTINEL_SWAP = {
    "preferred_channel": "mail",
    "fallback_channel": "chat_window",
    "time_zone": "America/St_Johns",
}
SENTINEL_VALUES = (
    "Pacific/Chatham",
    "America/St_Johns",
    "21:47",
    "05:13",
    "chat_window",
    "mail",
    "di",
    "do",
    "sa",
)


def test_write_leaves_one_audit_row_with_field_names_and_no_values(store: Store) -> None:
    r = store.write(ANNA, SENTINEL_NOTIFICATIONS, correlation="c-anna-1")
    assert r.status_code == 200
    assert r.headers[CORRELATION] == "c-anna-1"
    rows = [row for row in store.audit_rows() if row["effect"] == "write"]
    assert len(rows) == 1
    row = rows[0]
    assert row["format"] == "papaia.audit/1"
    assert row["event"] == "operation"
    assert row["result"] == "allowed"
    assert row["sub"] == ANNA
    assert row["identity_kind"] == "person"
    assert row["azp"] == "papaia-me"
    assert row["aud"] == "papaia-prefs"
    assert row["correlation_id"] == "c-anna-1"
    # The row carries the frozen clock's time, nothing of the wall clock.
    assert store.clock is not None
    frozen = dt.datetime.fromtimestamp(store.clock(), dt.UTC)
    assert (
        row["time"] == frozen.strftime("%Y-%m-%dT%H:%M:%S.") + f"{frozen.microsecond // 1000:03d}Z"
    )
    # MF-40: the changed field names; the waiting time equals the default.
    assert row["detail"] == {
        "objects": [f"preferences.{name}" for name in SENTINEL_NOTIFICATIONS],
        "count": len(SENTINEL_NOTIFICATIONS),
    }

    assert store.write(ANNA, SENTINEL_SWAP).status_code == 200
    second = [row for row in store.audit_rows() if row["effect"] == "write"][1]
    assert second["detail"]["objects"] == [f"preferences.{name}" for name in SENTINEL_SWAP]
    for audit_row in store.audit_rows():
        assert_values_absent(audit_row, SENTINEL_VALUES)
    raw = store.raw_audit()
    # A credential has no clock- or id-derived look-alike in a row: searched as text.
    assert "Bearer" not in raw
    assert store.realm.issued
    assert_no_jwt_in_text(raw, issued=store.realm.issued)


@pytest.mark.parametrize(
    ("at", "start", "end"),
    [("2026-11-25T21:47:00Z", "21:47", "05:13"), ("2026-11-25T20:00:00Z", "20:00", "07:00")],
    ids=["sentinel-time", "former-value"],
)
def test_a_row_written_at_the_time_of_a_stored_value_passes(
    store: Store, at: str, start: str, end: str
) -> None:
    """Run 45659994380: a write at 20:00 UTC failed the substring check on its own time."""
    assert store.clock is not None
    store.clock.set(at)
    quiet = {"enabled": True, "start": start, "end": end, "days": ["di", "do", "sa"]}
    assert store.write(ANNA, {"quiet_hours": quiet}).status_code == 200
    [row] = [row for row in store.audit_rows() if row["effect"] == "write"]
    assert row["time"].startswith(at[:16])
    assert_values_absent(row, (start, end, "di", "do", "sa"))
    # The former check searched the serialized row and failed on the row's own time.
    former_check_passes = all(value not in json.dumps(row) for value in (start, end))
    assert not former_check_passes


def test_reads_leave_no_audit_row(store: Store) -> None:
    store.read(ANNA)
    assert store.audit_rows() == []


# -- defaults, If-Match and etag ---------------------------------------------------


def test_a_new_person_reads_the_defaults(store: Store) -> None:
    body = store.read(ANNA)
    assert body == {
        "preferred_channel": "mail",
        "fallback_channel": "chat_window",
        "fallback_after": 10,
        "quiet_hours": {
            "enabled": False,
            "start": "20:00",
            "end": "07:00",
            "days": ["mo", "di", "mi", "do", "fr", "sa", "so"],
        },
        "time_zone": "Europe/Berlin",
        "locale": "browser",
        "appearance": "system",
        "welcome_seen": {},
        "etag": body["etag"],
        "updated_at": None,
    }


def test_write_without_if_match_is_refused(store: Store) -> None:
    r = store.client.put(ME, json={"appearance": "dark"}, headers=store.auth(ANNA))
    # D-02 names 428; the shared error classes (V-06) admit only 400 and 422 for
    # invalid input, and every refusal carries the shared envelope.
    assert r.status_code == 400
    assert r.json()["class"] == "invalid_input"
    assert store.read(ANNA)["appearance"] == "system"


def test_write_with_a_stale_etag_is_refused_and_audited(store: Store) -> None:
    stale = store.read(ANNA)["etag"]
    assert store.write(ANNA, {"appearance": "dark"}).status_code == 200
    r = store.client.put(
        ME, json={"appearance": "light"}, headers=store.auth(ANNA, if_match=f'"{stale}"')
    )
    assert r.status_code == 412
    assert r.json()["class"] == "conflict"
    assert store.read(ANNA)["appearance"] == "dark"
    denied = [row for row in store.audit_rows() if row["result"] == "denied"]
    assert [row["error_code"] for row in denied] == ["PK-CONFLICT-001"]


def test_the_first_write_of_two_with_the_same_etag_wins(store: Store) -> None:
    etag = store.read(ANNA)["etag"]
    first = store.client.put(
        ME, json={"locale": "en"}, headers=store.auth(ANNA, if_match=f'"{etag}"')
    )
    second = store.client.put(
        ME, json={"locale": "de"}, headers=store.auth(ANNA, if_match=f'"{etag}"')
    )
    assert (first.status_code, second.status_code) == (200, 412)
    assert store.read(ANNA)["locale"] == "en"


def test_partial_writes_keep_the_other_fields(store: Store) -> None:
    store.write(ANNA, ANNA_NOTIFICATIONS)
    assert store.write(ANNA, {"appearance": "dark", "locale": "en"}).status_code == 200
    body = store.read(ANNA)
    assert (body["appearance"], body["locale"]) == ("dark", "en")
    for name, value in ANNA_NOTIFICATIONS.items():
        assert body[name] == value


# -- PLT-28: language and appearance through the forms of any module (W-17) --------


def test_a_module_form_writes_language_and_appearance_with_the_persons_token(
    store: Store,
) -> None:
    r = store.write(ANNA, {"appearance": "dark", "locale": "en"}, azp="papaia-flow")
    assert r.status_code == 200, r.text
    body = store.read(ANNA)
    assert (body["appearance"], body["locale"]) == ("dark", "en")


# -- RE-44: welcome_seen per surface, each module writes only its own key -----------


def test_each_surface_writes_only_its_own_welcome_key(store: Store) -> None:
    seen = "2026-11-21T09:30:00Z"
    assert store.write(ANNA, {"welcome_seen": {"me": seen}}).status_code == 200
    r = store.write(ANNA, {"welcome_seen": {"flow": seen}}, azp="papaia-flow")
    assert r.status_code == 200
    assert store.read(ANNA)["welcome_seen"] == {"me": seen, "flow": seen}

    r = store.write(ANNA, {"welcome_seen": {"flow": "2026-11-22T09:30:00Z"}})
    assert r.status_code == 403
    assert r.json()["class"] == "forbidden_or_not_found"
    assert store.read(ANNA)["welcome_seen"]["flow"] == seen


# -- the check chain (security 2.1) in front of every route --------------------------


@pytest.mark.parametrize(
    ("claims", "status"),
    [
        ({"aud": "papaia-me"}, 401),
        ({"azp": "papaia-studio"}, 401),
        ({"azp": "svc-assist-notify", "person": False}, 403),
        ({"lifetime": -120}, 401),
    ],
    ids=["foreign-audience", "azp-not-released", "service-account", "expired"],
)
def test_tokens_outside_the_rules_are_refused_and_audited(
    store: Store, claims: dict[str, Any], status: int
) -> None:
    for method in ("get", "put"):
        r = store.client.request(
            method,
            ME,
            json={"appearance": "dark"},
            headers=store.auth(ANNA, if_match="*", **claims),
        )
        assert r.status_code == status, r.text
    rows = store.audit_rows()
    assert len(rows) == 2
    assert {row["result"] for row in rows} == {"denied"}
    assert store.read(ANNA)["appearance"] == "system"


def test_a_request_without_a_token_is_refused(store: Store) -> None:
    r = store.client.get(ME)
    assert r.status_code == 401
    assert r.json()["class"] == "unauthenticated"


def test_answers_are_not_cached(store: Store) -> None:
    r = store.client.get(ME, headers=store.auth(ANNA))
    assert r.headers["Cache-Control"] == "no-store"


# -- input validation at the boundary (unknown fields, closed sets, bounds) ----------


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"etag": "x"},
        {"updated_at": "2026-11-21T09:30:00Z"},
        {"colour": "red"},
        {"preferred_channel": "sms"},
        {"preferred_channel": "chat_window"},  # equals the default fallback channel
        {"fallback_channel": "mail"},  # equals the default preferred channel
        {"fallback_after": 7},
        {"fallback_after": True},
        {"fallback_after": "10"},
        {"quiet_hours": {"enabled": True, "start": "20:00", "end": "07:00"}},
        {"quiet_hours": {"enabled": True, "start": "20:00", "end": "07:00", "days": []}},
        {"quiet_hours": {"enabled": True, "start": "20:00", "end": "20:00", "days": ["mo"]}},
        {"quiet_hours": {"enabled": True, "start": "24:00", "end": "07:00", "days": ["mo"]}},
        {"quiet_hours": {"enabled": True, "start": "8:00", "end": "07:00", "days": ["mo"]}},
        {"quiet_hours": {"enabled": True, "start": "20:00", "end": "07:00", "days": ["mon"]}},
        {"quiet_hours": {"enabled": True, "start": "20:00", "end": "07:00", "days": ["mo", "mo"]}},
        {"quiet_hours": {"enabled": 1, "start": "20:00", "end": "07:00", "days": ["mo"]}},
        {
            "quiet_hours": {
                "enabled": True,
                "start": "20:00",
                "end": "07:00",
                "days": ["mo"],
                "note": "x",
            }
        },
        {"time_zone": "Mars/Olympus"},
        {"time_zone": "localtime"},
        {"time_zone": "Europe/Berlin\n"},
        {"locale": "fr"},
        {"appearance": "blue"},
        {"welcome_seen": {"me": "yesterday"}},
        {"welcome_seen": {"me": "2026-11-21T09:30:00+01:00"}},
        {"welcome_seen": ["me"]},
        {"welcome_seen": {"Me Area": "2026-11-21T09:30:00Z"}},
    ],
)
def test_invalid_writes_are_refused_without_change(store: Store, changes: dict[str, Any]) -> None:
    before = store.read(ANNA)
    r = store.write(ANNA, changes)
    assert r.status_code == 400, r.text
    assert r.json()["class"] == "invalid_input"
    assert store.read(ANNA) == before


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b'["appearance"]', "application/json"),
        (b'{"appearance": "dark", "appearance": "light"}', "application/json"),
        (b"appearance=dark", "application/x-www-form-urlencoded"),
        (b"{not json", "application/json"),
        (b'{"appearance": "' + b"d" * 20000 + b'"}', "application/json"),
    ],
    ids=["array", "duplicate-key", "form", "broken", "too-large"],
)
def test_bodies_that_are_no_single_json_object_are_refused(
    store: Store, content: bytes, content_type: str
) -> None:
    etag = store.read(ANNA)["etag"]
    headers = store.auth(ANNA, if_match=f'"{etag}"') | {"Content-Type": content_type}
    r = store.client.put(ME, content=content, headers=headers)
    assert r.status_code == 400
    assert store.read(ANNA)["appearance"] == "system"


def test_quiet_hours_may_run_over_midnight_and_be_switched_off(store: Store) -> None:
    off = {"enabled": False, "start": "22:30", "end": "06:15", "days": []}
    assert store.write(ANNA, {"quiet_hours": off}).status_code == 200
    assert store.read(ANNA)["quiet_hours"] == off


def test_no_fallback_channel_is_allowed(store: Store) -> None:
    assert store.write(ANNA, {"fallback_channel": "none"}).status_code == 200
    assert store.read(ANNA)["fallback_channel"] == "none"


# -- audit delivery --------------------------------------------------------------------


def test_the_outbox_is_delivered_while_the_service_runs(store: Store) -> None:
    store.write(ANNA, {"appearance": "dark"})
    with store.client:
        for _ in range(200):
            if not store.audit_rows():
                break
            time.sleep(0.02)
    assert store.audit_rows() == []
    delivered = [json.loads(line) for b in store.transport.bodies for line in b.splitlines()]
    assert [row["effect"] for row in delivered] == ["write"]


# -- PLT-84-A1/A3 (wording Ä-13): service accounts read notification fields only --------

NOTIFY_READERS = ("svc-assist-notify", "svc-flow-notify")
NOTIFICATION_FIELDS = ("preferred_channel", "fallback_channel", "fallback_after", "quiet_hours")
SERVICE_SUB = "5e1f0c2d-0000-4000-8000-0000000000c1"


def _of(sub: str) -> str:
    return f"/api/v1/preferences/{sub}"


def _service(store: Store, azp: str = "svc-assist-notify", **kw: Any) -> dict[str, str]:
    kw.setdefault("roles", ["prefs-read"])
    return store.auth(SERVICE_SUB, azp=azp, person=False, **kw)


@pytest.mark.parametrize("azp", NOTIFY_READERS)
def test_notify_accounts_read_exactly_the_notification_fields_and_time_zone(
    store: Store, azp: str
) -> None:
    assert store.write(ANNA, ANNA_NOTIFICATIONS).status_code == 200
    assert store.write(ANNA, {"locale": "en", "appearance": "dark"}).status_code == 200
    r = store.client.get(_of(ANNA), headers=_service(store, azp, correlation="c-read-1"))
    assert r.status_code == 200, r.text
    # Exactly these values and no further field (Ä-13 A1).
    assert r.json() == ANNA_NOTIFICATIONS
    assert r.headers[CORRELATION] == "c-read-1"
    # Readers keep the values at most 300 s (D-02).
    assert r.headers["Cache-Control"] == "private, max-age=300"
    assert "ETag" not in r.headers


def test_a_person_who_never_saved_is_read_with_the_defaults(store: Store) -> None:
    r = store.client.get(_of(BEN), headers=_service(store))
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {*NOTIFICATION_FIELDS, "time_zone"}
    assert (body["preferred_channel"], body["time_zone"]) == ("mail", "Europe/Berlin")


def test_a_reader_may_ask_for_some_of_the_fields(store: Store) -> None:
    store.write(ANNA, ANNA_NOTIFICATIONS)
    r = store.client.get(
        _of(ANNA), params={"fields": "time_zone,quiet_hours"}, headers=_service(store)
    )
    assert r.status_code == 200, r.text
    assert r.json() == {
        "quiet_hours": ANNA_NOTIFICATIONS["quiet_hours"],
        "time_zone": "Europe/Berlin",
    }


@pytest.mark.parametrize("azp", NOTIFY_READERS)
def test_a3_a_notify_accounts_cannot_write_annas_preferences(store: Store, azp: str) -> None:
    before = store.read(ANNA)
    for path in (_of(ANNA), ME):
        r = store.client.put(
            path,
            json={"preferred_channel": "chat_window", "fallback_channel": "mail"},
            headers=_service(store, azp, if_match=f'"{before["etag"]}"', correlation="c-a3a"),
        )
        assert r.status_code == 403, (path, r.text)
        assert r.json()["class"] == "forbidden_or_not_found"
    assert store.read(ANNA) == before
    denied = [row for row in store.audit_rows() if row["result"] == "denied"]
    assert len(denied) == 2
    for row in denied:
        assert (row["effect"], row["correlation_id"]) == ("write", "c-a3a")
        assert (row["identity_kind"], row["service_account"]) == ("service", azp)


@pytest.mark.parametrize(
    "fields", ["email", "name", "sub", "etag", "updated_at", "time_zone,email", "", ","]
)
def test_a3_b_notify_accounts_cannot_read_another_attribute(store: Store, fields: str) -> None:
    r = store.client.get(_of(ANNA), params={"fields": fields}, headers=_service(store))
    assert r.status_code == 403, r.text
    assert r.json()["class"] == "forbidden_or_not_found"


def test_a3_b_notify_accounts_cannot_read_the_whole_record(store: Store) -> None:
    r = store.client.get(ME, headers=_service(store))
    assert r.status_code == 403
    assert r.json()["class"] == "forbidden_or_not_found"


@pytest.mark.parametrize("field", ["locale", "appearance", "welcome_seen"])
def test_a3_c_notify_accounts_cannot_read_language_appearance_or_welcome(
    store: Store, field: str
) -> None:
    store.write(ANNA, {"locale": "en", "appearance": "dark"})
    store.write(ANNA, {"welcome_seen": {"me": "2026-11-21T09:30:00Z"}})
    for fields in (field, f"preferred_channel,{field}"):
        r = store.client.get(
            _of(ANNA), params={"fields": fields}, headers=_service(store, correlation="c-a3c")
        )
        assert r.status_code == 403, r.text
        assert r.json()["class"] == "forbidden_or_not_found"
        assert_values_absent_in_text(
            r.text, ('"en"', '"dark"', "2026-11-21T09:30:00Z", "2026-11-21"), what="response"
        )
    denied = [row for row in store.audit_rows() if row["result"] == "denied"]
    assert len(denied) == 2
    for row in denied:
        assert (row["effect"], row["operation"]) == ("read", "read_notifications")
        assert row["error_code"] == "PK-ACCESS-001"
        assert row["correlation_id"] == "c-a3c"
        # The reader's own identity; the person named in the path is not recorded.
        assert (row["sub"], row["service_account"]) == (SERVICE_SUB, "svc-assist-notify")
        assert_values_absent(row, (ANNA,))


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({"azp": "svc-flow-events", "person": False, "roles": ["prefs-read"]}, 403),
        ({"azp": "svc-assist-notify", "person": False}, 403),
        ({"azp": "svc-assist-notify", "person": False, "roles": ["prefs-write"]}, 403),
        ({"azp": "papaia-me", "roles": ["prefs-read"]}, 403),
        ({"azp": "papaia-studio", "person": False, "roles": ["prefs-read"]}, 401),
    ],
    ids=["not-a-reader", "no-role", "other-role", "person", "not-released"],
)
def test_only_notify_accounts_with_the_read_role_read(
    store: Store, headers: dict[str, Any], status: int
) -> None:
    store.write(ANNA, ANNA_NOTIFICATIONS)
    sub = ANNA if headers.get("person", True) else SERVICE_SUB
    r = store.client.get(_of(ANNA), headers=store.auth(sub, **headers))
    assert r.status_code == status, r.text
    assert_values_absent_in_text(r.text, ("quiet_hours",), what="response")
    reads = [row["result"] for row in store.audit_rows() if row["effect"] == "read"]
    # A refusal before the identity is known goes to the service log (kit contract/authz.md).
    assert reads == (["denied"] if status == 403 else [])


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/v1/preferences/" + "a" * 256, {}),
        ("/api/v1/preferences/-anna", {}),
        ("/api/v1/preferences/an%20na", {}),
        (f"/api/v1/preferences/{ANNA}", {"fields": "time_zone", "x": "1"}),
        (f"/api/v1/preferences/{ANNA}", {"field": "time_zone"}),
        (f"/api/v1/preferences/{ANNA}?fields=time_zone&fields=quiet_hours", None),
        (f"/api/v1/preferences/{ANNA}", {"fields": "time_zone,time_zone"}),
    ],
    ids=["too-long", "bad-start", "space", "extra-param", "unknown-param", "twice", "repeated"],
)
def test_malformed_reads_are_refused(
    store: Store, path: str, params: dict[str, str] | None
) -> None:
    r = store.client.get(path, params=params, headers=_service(store))
    assert r.status_code == 400, r.text
    assert r.json()["class"] == "invalid_input"
    assert [row["error_code"] for row in store.audit_rows()] == ["PK-INPUT-001"]


def test_allowed_service_reads_leave_no_audit_row(store: Store) -> None:
    store.client.get(_of(ANNA), headers=_service(store))
    assert store.audit_rows() == []


# -- me-web's rows join the one outbox (prefs.relay), on both dialects ------------


def _source_certificate(folder: Path) -> tuple[Path, ec.EllipticCurvePrivateKey]:
    """A self-signed stand-in of the `papaia-me` source certificate and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "papaia-me")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=1))
        .not_valid_after(now + dt.timedelta(hours=1))
        .sign(key, hashes.SHA256())
    )
    path = folder / "client.crt"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return path, key


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_handed_over_rows_join_the_outbox_once_in_its_sequence(kind: str, tmp_path: Path) -> None:
    cert, key = _source_certificate(tmp_path)
    allowlist = write_allowlist(tmp_path / "azp-allowlist.json", {"papaia-me": ["read", "write"]})
    settings = PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=_database(kind, tmp_path),
        audit=AuditSettings(cert_file=cert, key_file=tmp_path / "unused", ca_file=cert),
    )
    database = Database(settings.database)
    migrate(database)
    database.clear()
    realm = Realm()
    app = create_app(settings, jwks=realm.jwks, transport=RecordingTransport(), database=database)
    store = Store(TestClient(app), realm, database, RecordingTransport())
    row = {
        "format": "papaia.audit/1",
        "time": "2026-11-25T10:00:00.000Z",
        "correlation_id": "c-web",
        "writer": ME_WEB_WRITER,
        "result": "allowed",
        "event": "operation",
        "role": "server",
        "sub": ANNA,
        "identity_kind": "person",
        "service_account": None,
        "azp": "papaia-me",
        "catalog_id": "me.session",
        "operation": "logout",
        "effect": "delete",
    }
    assert store.write(ANNA, {"time_zone": "UTC"}).status_code == 200
    body = encode([row, row], relay_id=new_relay_id(), issued_at=int(time.time()))
    headers = {"Content-Type": "application/json", SIGNATURE_HEADER: sign(key, body)}
    for repeat in (False, True):
        r = store.client.post(RELAY_PATH, content=body, headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["repeat"] is repeat
    assert store.write(ANNA, {"time_zone": "Europe/Berlin"}).status_code == 200
    rows = store.audit_rows()
    assert [r["writer"] for r in rows] == [WRITER, ME_WEB_WRITER, ME_WEB_WRITER, WRITER]
    # One gapless sequence (a reused PostgreSQL keeps counting from its last number).
    first = rows[0]["source_seq"]
    assert [r["source_seq"] for r in rows] == list(range(first, first + 4))
