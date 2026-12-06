"""Test message by mail from `prefs` (ME-07-A8, MF-12, MF-40, D-02; KE-25).

`POST /api/v1/channels/mail/test` sends one plain text mail to the verified
address of the person's own token, through the relay the operator configured,
at most 3 times per person and channel within 10 minutes. The limit lives in
`prefs-db`, so a restart does not reset it. Every call leaves one
`papaia.audit/1` row with channel and outcome, never the address, the subject
or the text. The relay is an in-process SMTP sink (tests/standins/smtp.py).

Runs on SQLite; with `PREFS_TEST_POSTGRES` (`make test-postgres`) also on PostgreSQL.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from collections.abc import Iterator
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_prefs import RecordingTransport, Store, _database
from value_checks import assert_values_absent, assert_values_absent_in_text

import prefs.mail
from conftest import FrozenClock
from prefs.config import PrefsSettings
from prefs.main import create_app
from prefs.migrations import migrate
from prefs.store import Database
from standins.realm import ANNA, BEN, ISSUER, Realm, write_allowlist
from standins.smtp import SmtpSink
from token_checks import assert_no_jwt_in_text

TEST = "/api/v1/channels/mail/test"
ME = "/api/v1/preferences/me"
CORRELATION = "X-Papaia-Correlation-Id"
INSTALLATION = "Muster Werke Plattform"
SENDER = "plattform@muster-werke.example"
NOTIFICATIONS_URL = "https://me.muster-werke.example/notifications"
ANNA_MAIL = "anna.probe@muster-werke.example"
BEN_MAIL = "ben.probe@muster-werke.example"


@dataclasses.dataclass
class Mail:
    store: Store
    sink: SmtpSink
    settings: PrefsSettings
    transport: RecordingTransport

    def call(
        self,
        sub: str = ANNA,
        *,
        email: str | None = ANNA_MAIL,
        verified: object = True,
        body: bytes | None = None,
        correlation: str | None = None,
        **kw: Any,
    ) -> Any:
        claims: dict[str, Any] = dict(kw)
        if email is not None:
            claims["email"] = email
        if verified is not None:
            claims["email_verified"] = verified
        headers = self.store.auth(sub, correlation=correlation, **claims)
        if body is not None:
            headers["Content-Type"] = "application/json"
        return self.store.client.post(TEST, content=body, headers=headers)

    def rows(self) -> list[dict[str, Any]]:
        return [r for r in self.store.audit_rows() if r.get("operation") == "channel.test"]

    def restart(self) -> TestClient:
        """A new instance of the service on the same database (a restart)."""
        app = create_app(
            self.settings,
            jwks=self.store.realm.jwks,
            transport=self.transport,
            database=self.store.database,
            clock=self.store.clock or (lambda: 0.0),
        )
        self.store.client = TestClient(app, raise_server_exceptions=True)
        return self.store.client


def _settings(tmp_path: Path, kind: str, sink: SmtpSink, **change: Any) -> PrefsSettings:
    allowlist = write_allowlist(
        tmp_path / "azp-allowlist.json",
        {
            "papaia-me": ["read", "write"],
            "svc-assist-notify": ["read"],
        },
    )
    values: dict[str, Any] = {
        "issuer": ISSUER,
        "allowlist_file": allowlist,
        "database": _database(kind, tmp_path),
        "smtp_host": sink.host,
        "smtp_port": sink.port,
        "mail_from": SENDER,
        "installation_name": INSTALLATION,
        "notifications_url": NOTIFICATIONS_URL,
    }
    values.update(change)
    return PrefsSettings(**values)


@pytest.fixture
def sink() -> Iterator[SmtpSink]:
    with SmtpSink() as running:
        yield running


def _mail(kind: str, tmp_path: Path, clock: FrozenClock, sink: SmtpSink, **change: Any) -> Mail:
    settings = _settings(tmp_path, kind, sink, **change)
    database = Database(settings.database)
    migrate(database)
    if kind == "postgres":
        database.clear()
    realm = Realm(clock=clock)
    transport = RecordingTransport()
    app = create_app(settings, jwks=realm.jwks, transport=transport, database=database, clock=clock)
    store = Store(TestClient(app, raise_server_exceptions=True), realm, database, transport, clock)
    return Mail(store, sink, settings, transport)


@pytest.fixture(params=["sqlite", "postgres"])
def mail(
    request: pytest.FixtureRequest, tmp_path: Path, frozen_clock: FrozenClock, sink: SmtpSink
) -> Mail:
    return _mail(request.param, tmp_path, frozen_clock, sink)


# -- one text mail to the verified address of the token ------------------------------


@pytest.mark.concept("ME-07-A8", "MF-12")
def test_a_verified_address_gets_exactly_one_text_mail(mail: Mail) -> None:
    r = mail.call(correlation="c-test-1")
    assert r.status_code == 202, r.text
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers[CORRELATION] == "c-test-1"
    assert r.json() == {"channel": "mail", "status": "sent"}
    assert len(mail.sink.received) == 1
    received = mail.sink.received[0]
    # Envelope: the operator's sender address, the token's address only.
    assert received.sender == SENDER
    assert received.recipients == [ANNA_MAIL]
    message = received.message
    assert parseaddr(str(message["To"]))[1] == ANNA_MAIL
    name, address = parseaddr(str(message["From"]))
    assert (name, address) == (INSTALLATION, SENDER)
    assert str(message["Subject"]) == f"Testnachricht von {INSTALLATION}"
    # Text only: one part, no attachment (the relay refuses anything else; KE-25).
    assert not message.is_multipart()
    assert message.get_content_type() == "text/plain"
    text = message.get_content()
    lines = text.splitlines()
    assert lines[0] == f"Dies ist eine Testnachricht von {INSTALLATION}."
    # The footer of the kit's notification mail: installation, reason, link.
    assert INSTALLATION in lines[1:]
    assert (
        "Sie erhalten diese Mail aus Mein Bereich, weil Sie Benachrichtigungen per Mail erhalten."
        in lines
    )
    assert f"Benachrichtigungen in Mein Bereich ändern: {NOTIFICATIONS_URL}" in lines


def test_the_mail_is_written_in_the_persons_language(mail: Mail) -> None:
    etag = mail.store.read(ANNA)["etag"]
    headers = mail.store.auth(ANNA, if_match=f'"{etag}"')
    assert mail.store.client.put(ME, json={"locale": "en"}, headers=headers).status_code == 200
    assert mail.call().status_code == 202
    message = mail.sink.received[0].message
    assert str(message["Subject"]) == f"Test message from {INSTALLATION}"
    lines = message.get_content().splitlines()
    assert lines[0] == f"This is a test message from {INSTALLATION}."
    assert f"Change notifications in My area: {NOTIFICATIONS_URL}" in lines


@pytest.mark.concept("ME-07-A8")
def test_the_address_comes_from_the_token_never_from_the_request(mail: Mail) -> None:
    r = mail.call(body=json.dumps({"to": BEN_MAIL}).encode())
    assert r.status_code == 422
    assert r.json()["class"] == "invalid_input"
    r = mail.call(body=b"{}")
    assert r.status_code == 202
    assert [m.recipients for m in mail.sink.received] == [[ANNA_MAIL]]


@pytest.mark.parametrize(
    "body", [b'{"channel": "mail"}', b"[]", b"null", b"not json", b'{"a": 1, "a": 2}']
)
def test_any_body_but_an_empty_one_is_refused(mail: Mail, body: bytes) -> None:
    r = mail.call(body=body)
    assert r.status_code == 422
    assert r.json()["class"] == "invalid_input"
    assert mail.sink.received == []


# -- refusals ------------------------------------------------------------------------


@pytest.mark.concept("ME-07-A8")
@pytest.mark.parametrize(
    ("email", "verified"),
    [
        (ANNA_MAIL, False),
        (ANNA_MAIL, None),
        (ANNA_MAIL, "true"),
        (None, True),
        ("", True),
        ("anna@", True),
        ("Anna <anna.probe@muster-werke.example>", True),
        ("anna.probe@muster-werke.example\r\nBcc: ben@x.example", True),
    ],
    ids=[
        "unverified",
        "no-claim",
        "string-true",
        "no-address",
        "empty",
        "no-domain",
        "display-name",
        "header-injection",
    ],
)
def test_without_a_verified_address_nothing_is_sent(
    mail: Mail, email: str | None, verified: object
) -> None:
    r = mail.call(email=email, verified=verified)
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["class"] == "conflict"
    assert body["contract_code"] == "email_not_verified"
    assert mail.sink.received == [] and mail.sink.connections == 0


@pytest.mark.parametrize(
    "claims",
    [
        {"azp": "svc-assist-notify", "person": False, "roles": ["prefs-read"]},
        {"aud": "assist-api"},
        {"azp": "papaia-studio"},
    ],
    ids=["notify-service-account", "foreign-audience", "azp-not-released"],
)
def test_only_a_persons_token_of_the_audience_prefs_may_send(
    mail: Mail, claims: dict[str, Any]
) -> None:
    r = mail.call(**claims)
    assert r.status_code in (401, 403), r.text
    assert mail.sink.received == [] and mail.sink.connections == 0


def test_without_a_relay_nothing_is_sent(
    tmp_path: Path, frozen_clock: FrozenClock, sink: SmtpSink
) -> None:
    mail = _mail("sqlite", tmp_path, frozen_clock, sink, smtp_host="")
    r = mail.call(correlation="c-off")
    assert r.status_code == 503
    assert r.json()["class"] == "upstream_unavailable"
    assert mail.sink.connections == 0
    assert [(row["result"], row["error_code"]) for row in mail.rows()] == [("error", "unavailable")]


def test_a_switched_off_mail_channel_sends_nothing(
    tmp_path: Path, frozen_clock: FrozenClock, sink: SmtpSink
) -> None:
    mail = _mail("sqlite", tmp_path, frozen_clock, sink, disabled_channels=frozenset({"mail"}))
    r = mail.call()
    assert r.status_code == 409
    assert r.json()["contract_code"] == "channel_disabled"
    assert mail.sink.connections == 0


def test_without_the_link_of_mein_bereich_the_mail_channel_sends_nothing(
    tmp_path: Path, frozen_clock: FrozenClock, sink: SmtpSink
) -> None:
    # The relay is set up, but Mein Bereich has no https address for the mail's link.
    mail = _mail("sqlite", tmp_path, frozen_clock, sink, notifications_url="")
    r = mail.call()
    assert r.status_code == 409
    assert r.json()["contract_code"] == "channel_disabled"
    assert mail.sink.connections == 0


def test_a_relay_that_refuses_answers_502_and_nothing_is_retried(mail: Mail) -> None:
    mail.sink.refuse = True
    r = mail.call()
    assert r.status_code == 502
    assert r.json()["class"] == "upstream_unavailable"
    assert mail.sink.received == []
    assert mail.sink.connections == 1
    assert [(row["result"], row["error_code"]) for row in mail.rows()] == [("error", "failed")]


def test_a_relay_that_is_not_there_answers_502(
    tmp_path: Path, frozen_clock: FrozenClock, sink: SmtpSink
) -> None:
    mail = _mail("sqlite", tmp_path, frozen_clock, sink, smtp_port=sink.free_port())
    r = mail.call()
    assert r.status_code == 502
    assert r.json()["class"] == "upstream_unavailable"


def test_a_relay_that_does_not_answer_ends_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch, mail: Mail
) -> None:
    assert prefs.mail.TIMEOUT == 10  # noqa: PLR2004 - the relay timeout of the ticket
    monkeypatch.setattr(prefs.mail, "TIMEOUT", 0.3)
    mail.sink.silent = True
    r = mail.call()
    assert r.status_code == 502
    assert mail.sink.received == []


# -- 3 per person and channel within 10 minutes, kept in prefs-db -----------------------


def _counts(mail: Mail) -> list[int]:
    return [mail.call().status_code for _ in range(4)]


@pytest.mark.concept("ME-07-A8")
def test_the_fourth_call_within_ten_minutes_is_refused_and_sends_nothing(mail: Mail) -> None:
    assert _counts(mail) == [202, 202, 202, 429]
    assert len(mail.sink.received) == 3  # noqa: PLR2004
    r = mail.call(correlation="c-limit")
    assert r.status_code == 429
    assert r.json()["class"] == "rate_limited"
    # The first of the three was sent at the frozen time: the whole window is left.
    assert r.headers["Retry-After"] == "600"
    assert len(mail.sink.received) == 3  # noqa: PLR2004
    # Another person has a limit of their own.
    assert mail.call(BEN, email=BEN_MAIL).status_code == 202


def test_after_ten_minutes_a_call_is_accepted_again(mail: Mail) -> None:
    clock = mail.store.clock
    assert clock is not None
    start = clock.now
    assert mail.call().status_code == 202
    clock.now = start + 300
    assert mail.call().status_code == 202
    assert mail.call().status_code == 202
    clock.now = start + 599
    r = mail.call()
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "1"
    clock.now = start + 600
    assert mail.call().status_code == 202
    assert mail.call().status_code == 429  # noqa: PLR2004
    assert len(mail.sink.received) == 4  # noqa: PLR2004


def test_refused_and_failed_calls_count_too(mail: Mail) -> None:
    assert mail.call(verified=False).status_code == 409  # noqa: PLR2004
    mail.sink.refuse = True
    assert mail.call().status_code == 502  # noqa: PLR2004
    mail.sink.refuse = False
    assert mail.call().status_code == 202  # noqa: PLR2004
    assert mail.call().status_code == 429  # noqa: PLR2004
    assert len(mail.sink.received) == 1


def test_the_count_survives_a_restart(mail: Mail) -> None:
    assert mail.call().status_code == 202
    assert mail.call().status_code == 202
    mail.restart()
    assert mail.call().status_code == 202
    assert mail.call().status_code == 429  # noqa: PLR2004
    assert len(mail.sink.received) == 3  # noqa: PLR2004


def test_old_rows_are_removed_on_each_call(mail: Mail) -> None:
    clock = mail.store.clock
    assert clock is not None
    assert mail.call().status_code == 202
    assert mail.call(BEN, email=BEN_MAIL).status_code == 202
    clock.now += 601
    assert mail.call().status_code == 202
    with mail.store.database.transaction() as conn:
        rows, _ = Database.run(conn, "SELECT count(*) FROM channel_tests")
    assert int(rows[0][0]) == 1


# -- quiet hours do not apply ------------------------------------------------------------


@pytest.mark.concept("ME-07-A8")
def test_quiet_hours_now_do_not_hold_the_test_mail_back(mail: Mail) -> None:
    quiet = {
        "enabled": True,
        "start": "00:00",
        "end": "23:59",
        "days": ["mo", "di", "mi", "do", "fr", "sa", "so"],
    }
    etag = mail.store.read(ANNA)["etag"]
    headers = mail.store.auth(ANNA, if_match=f'"{etag}"')
    r = mail.store.client.put(ME, json={"quiet_hours": quiet}, headers=headers)
    assert r.status_code == 200, r.text
    assert mail.call().status_code == 202
    assert len(mail.sink.received) == 1


# -- audit: one row per call, never the address, the subject or the text ------------------


@pytest.mark.concept("ME-07-A8")
def test_every_call_leaves_one_row_without_address_subject_or_text(
    mail: Mail, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert mail.call(correlation="c-a1").status_code == 202
    assert mail.call(verified=False, correlation="c-a2").status_code == 409  # noqa: PLR2004
    assert mail.call(body=b'{"x": 1}', correlation="c-a3").status_code == 422  # noqa: PLR2004
    # The refused calls counted: the fourth is over the limit.
    assert mail.call(correlation="c-a4").status_code == 429  # noqa: PLR2004
    rows = mail.rows()
    assert [(r["correlation_id"], r["result"], r["error_code"]) for r in rows] == [
        ("c-a1", "allowed", None),
        ("c-a2", "denied", "refused"),
        ("c-a3", "denied", "refused"),
        ("c-a4", "denied", "rate_limited"),
    ]
    for row in rows:
        assert row["format"] == "papaia.audit/1"
        assert row["event"] == "operation"
        assert row["sub"] == ANNA
        assert row["effect"] == "send"
        assert row["catalog_id"] == "prefs"
        assert row["object_ref"] == {"type": "channel", "id": "mail"}
    guarded = (
        ANNA_MAIL,
        "anna.probe",
        f"Testnachricht von {INSTALLATION}",
        f"Dies ist eine Testnachricht von {INSTALLATION}.",
        INSTALLATION,
        NOTIFICATIONS_URL,
        SENDER,
    )
    for row in mail.store.audit_rows():
        assert_values_absent(row, guarded)
    log_text = "\n".join(record.getMessage() for record in caplog.records)
    assert_values_absent_in_text(log_text, guarded)
    assert_no_jwt_in_text(mail.store.raw_audit() + log_text, issued=mail.store.realm.issued)


# -- settings ----------------------------------------------------------------------------


def _env(**change: str) -> dict[str, str]:
    env = {
        "OIDC_ISSUER": ISSUER,
        "PREFS_SMTP_HOST": "smtp-relay",
        "PREFS_MAIL_FROM": SENDER,
        "PREFS_INSTALLATION_NAME": INSTALLATION,
        "PREFS_NOTIFICATIONS_URL": NOTIFICATIONS_URL,
    }
    env.update(change)
    return env


def test_the_relay_settings_are_read_with_their_defaults() -> None:
    settings = PrefsSettings.from_env(_env())
    assert (settings.smtp_host, settings.smtp_port) == ("smtp-relay", 587)
    assert settings.mail_from == SENDER
    assert settings.installation_name == INSTALLATION
    assert settings.notifications_url == NOTIFICATIONS_URL
    assert PrefsSettings.from_env(_env(PREFS_SMTP_PORT="2525")).smtp_port == 2525  # noqa: PLR2004
    # Without a relay host the test message is off; nothing else is needed.
    off = PrefsSettings.from_env({"OIDC_ISSUER": ISSUER})
    assert off.smtp_host == ""


@pytest.mark.parametrize(
    "change",
    [
        {"PREFS_MAIL_FROM": ""},
        {"PREFS_MAIL_FROM": "no-address"},
        {"PREFS_MAIL_FROM": "Name <a@b.example>"},
        {"PREFS_INSTALLATION_NAME": ""},
        {"PREFS_INSTALLATION_NAME": "x" * 61},
        {"PREFS_INSTALLATION_NAME": "two\nlines"},
        {"PREFS_NOTIFICATIONS_URL": "http://me.example/notifications"},
        {"PREFS_SMTP_PORT": "0"},
        {"PREFS_SMTP_PORT": "port"},
        {"PREFS_SMTP_HOST": "smtp relay"},
    ],
)
def test_a_wrong_relay_setting_stops_the_start(change: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="PREFS_"):
        PrefsSettings.from_env(_env(**change))


def test_an_empty_link_of_mein_bereich_switches_mail_off_instead_of_stopping_the_start() -> None:
    settings = PrefsSettings.from_env(_env(PREFS_NOTIFICATIONS_URL=""))
    assert settings.mail_without_link
    assert settings.off_channels == frozenset({"mail"})
    assert PrefsSettings.from_env(_env()).off_channels == frozenset()
