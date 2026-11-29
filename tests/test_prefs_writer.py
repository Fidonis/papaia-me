"""The writer of `prefs`' audit rows is `papaia-me/prefs` (ME-44, PLT-38).

`prefs` delivers its rows with the source certificate `papaia-me`. papaia-audit
binds a row's `writer` to the certificate's source: the part before the first
`/` must equal it, or the row is refused (`audit.invalid_submission`, 422) and
stays in the outbox for ever. The token audience stays `papaia-prefs`; only the
row's writer moves into the module's namespace `papaia-me/`.

Rows an older release queued with the writer `papaia-prefs` are rewritten by
migration 2: the outbox body is plain JSON without a hash or signature (the
chain is built by papaia-audit at ingest), so the rewrite breaks nothing.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from papaia_kit.audit import validate_event
from papaia_kit.audit.transport import IngestError
from papaia_kit.audit.writer import AuditWriter
from test_prefs_migrations import _drop_all as drop_all
from test_prefs_migrations import _settings as database_settings

from prefs import migrations
from prefs.config import AUDIENCE, WRITER, DatabaseSettings, PrefsSettings
from prefs.main import create_app
from prefs.migrations import MIGRATIONS, migrate
from prefs.store import Database
from standins.realm import ANNA, ISSUER, Realm, write_allowlist

ME = "/api/v1/preferences/me"
SOURCE = "papaia-me"


class BindingIngest:
    """Ingest stand-in with papaia-audit's source binding and gapless `source_seq`.

    A row is stored when the part of its `writer` before the first `/` equals
    the certificate's source; the first row that is not stored ends the batch
    with HTTP 422, as papaia-audit answers it.
    """

    def __init__(self, source: str = SOURCE) -> None:
        self.source = source
        self.stored: list[dict[str, Any]] = []
        self.refused = 0

    def send(self, body: bytes) -> bytes:
        acks: list[dict[str, int]] = []
        for line in body.decode("utf-8").splitlines():
            row = json.loads(line)
            if row["writer"].split("/", 1)[0] != self.source:
                self.refused += 1
                if not acks:
                    raise IngestError("rejected", "status 422")
                break
            expected = len(self.stored) + 1
            if row["source_seq"] != expected:
                raise IngestError("rejected", "status 409")
            self.stored.append(row)
            acks.append({"source_seq": row["source_seq"], "seq": len(self.stored)})
        return json.dumps({"acknowledged": acks}).encode()


def _settings(tmp_path: Path) -> PrefsSettings:
    allowlist = write_allowlist(tmp_path / "azp-allowlist.json", {"papaia-me": ["read", "write"]})
    return PrefsSettings(
        issuer=ISSUER,
        allowlist_file=allowlist,
        database=DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"),
    )


def _outbox(database: Database) -> list[dict[str, Any]]:
    with database.transaction() as conn:
        rows, _ = Database.run(conn, "SELECT body FROM audit_outbox ORDER BY source_seq")
    return [json.loads(row[0]) for row in rows]


def _write(client: TestClient, realm: Realm, *, correlation: str, **kw: Any) -> int:
    token = realm.token(ANNA, **kw)
    read = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    if read.status_code != 200:  # noqa: PLR2004
        return int(read.status_code)
    r = client.put(
        ME,
        json={"time_zone": "UTC"},
        headers={
            "Authorization": f"Bearer {token}",
            "If-Match": f'"{read.json()["etag"]}"',
            "X-Papaia-Correlation-Id": correlation,
        },
    )
    return int(r.status_code)


def test_writer_and_audience_are_two_names() -> None:
    assert WRITER == "papaia-me/prefs"
    assert AUDIENCE == "papaia-prefs"
    # The writer names the source of the certificate prefs delivers with.
    assert WRITER.split("/", 1)[0] == SOURCE


def test_a_write_queues_a_row_of_the_writer_papaia_me_prefs(tmp_path: Path) -> None:
    realm = Realm()
    database = Database(_settings(tmp_path).database)
    app = create_app(
        _settings(tmp_path), jwks=realm.jwks, transport=BindingIngest(), database=database
    )
    client = TestClient(app)
    assert _write(client, realm, correlation="c-prefs-writer") == 200  # noqa: PLR2004
    rows = [row for row in _outbox(database) if row.get("effect") == "write"]
    assert len(rows) == 1
    assert rows[0]["writer"] == WRITER
    assert rows[0]["aud"] == AUDIENCE
    assert rows[0]["correlation_id"] == "c-prefs-writer"


def test_the_token_audience_stays_papaia_prefs(tmp_path: Path) -> None:
    realm = Realm()
    database = Database(_settings(tmp_path).database)
    app = create_app(
        _settings(tmp_path), jwks=realm.jwks, transport=BindingIngest(), database=database
    )
    client = TestClient(app)
    # A token for the writer's name is not a token for prefs.
    assert _write(client, realm, correlation="c-wrong-aud", aud=WRITER) == 401  # noqa: PLR2004
    assert _write(client, realm, correlation="c-right-aud") == 200  # noqa: PLR2004


def test_the_check_chain_writes_its_refusals_as_papaia_me_prefs(tmp_path: Path) -> None:
    realm = Realm()
    database = Database(_settings(tmp_path).database)
    app = create_app(
        _settings(tmp_path), jwks=realm.jwks, transport=BindingIngest(), database=database
    )
    client = TestClient(app)
    # A client outside the allow list: the chain refuses after verifying the token.
    token = realm.token(ANNA, azp="papaia-flow")
    r = client.get(ME, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401  # noqa: PLR2004
    rows = _outbox(database)
    assert rows, "the chain's refusal is recorded"
    assert {row["writer"] for row in rows} == {WRITER}


def test_a_binding_ingest_accepts_the_delivered_rows_and_the_outbox_empties(
    tmp_path: Path,
) -> None:
    realm = Realm()
    settings = _settings(tmp_path)
    database = Database(settings.database)
    ingest = BindingIngest()
    app = create_app(settings, jwks=realm.jwks, transport=ingest, database=database)
    client = TestClient(app)
    assert _write(client, realm, correlation="c-deliver") == 200  # noqa: PLR2004
    writer = AuditWriter(database.connector(), ingest, dialect=database.dialect)
    result = writer.deliver_once()
    assert result.ok, result
    assert ingest.refused == 0
    assert [row["writer"] for row in ingest.stored] == [WRITER]
    assert ingest.stored[0]["correlation_id"] == "c-deliver"
    assert writer.status().depth == 0
    assert _outbox(database) == []


def test_a_row_of_the_old_writer_is_refused_with_422() -> None:
    """Regression of the finding: `papaia-prefs` under the `papaia-me` certificate."""
    ingest = BindingIngest()
    row = {"writer": "papaia-prefs", "source_seq": 1}
    with pytest.raises(IngestError) as caught:
        ingest.send((json.dumps(row) + "\n").encode())
    assert caught.value.detail == "status 422"
    assert ingest.stored == []


# -- migration 2: queued rows of the old writer -----------------------------------


_QUEUE = {
    "sqlite": (
        "INSERT INTO audit_outbox (source_seq, created_at, body) VALUES (?, ?, ?)",
        "UPDATE audit_outbox_state SET last_source_seq = ?",
    ),
    "postgres": (
        "INSERT INTO audit_outbox (source_seq, created_at, body) VALUES (%s, %s, %s)",
        "UPDATE audit_outbox_state SET last_source_seq = %s",
    ),
}


@pytest.fixture(params=["sqlite", "postgres"])
def store_db(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
    """An empty prefs-db: SQLite, and PostgreSQL with PREFS_TEST_POSTGRES."""
    db = Database(database_settings(request.param, tmp_path))
    drop_all(db)
    yield db
    drop_all(db)


def _queue(database: Database, writers: list[str]) -> None:
    """Rows as an older release queued them (body JSON as the kit writes it)."""
    base = {
        "format": "papaia.audit/1",
        "time": "2026-11-20T10:00:00.000Z",
        "correlation_id": "c-old",
        "result": "allowed",
        "event": "operation",
        "role": "server",
        "sub": ANNA,
        "identity_kind": "person",
        "service_account": None,
        "azp": "papaia-me",
        "aud": AUDIENCE,
        "catalog_id": "prefs",
        "operation": "write_own",
        "effect": "write",
        "error_code": None,
    }
    insert, counter = _QUEUE[database.dialect]
    with database.transaction() as conn:
        for seq, writer in enumerate(writers, start=1):
            row = {**base, "writer": writer, "source_seq": seq}
            validate_event(row, stage="submission")
            body = json.dumps(row, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            Database.run(
                conn,
                insert,
                (seq, row["time"], body),
            )
        Database.run(conn, counter, (len(writers),))


def test_migration_2_rewrites_the_queued_rows_of_the_old_writer(
    store_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    database = store_db
    # The database as the release before migration 2 left it.
    with monkeypatch.context() as patch:
        patch.setattr(migrations, "MIGRATIONS", MIGRATIONS[:1])
        migrate(database)
    _queue(database, ["papaia-prefs", "papaia-prefs", WRITER])
    before = _outbox(database)

    report = migrate(database)
    assert 2 in report.applied  # noqa: PLR2004
    after = _outbox(database)
    assert [row["writer"] for row in after] == [WRITER, WRITER, WRITER]
    # Only the writer changes: same rows, same order, same fields otherwise.
    assert [{**row, "writer": None} for row in after] == [{**row, "writer": None} for row in before]
    for row in after:
        validate_event(row, stage="submission")

    # Runs once: a second start applies nothing and changes nothing.
    again = migrate(database)
    assert again.applied == ()
    assert _outbox(database) == after

    ingest = BindingIngest()
    writer = AuditWriter(database.connector(), ingest, dialect=database.dialect)
    assert writer.deliver_once().ok
    assert len(ingest.stored) == 3  # noqa: PLR2004
    assert _outbox(database) == []


def test_migration_2_on_an_empty_outbox_changes_nothing(store_db: Database) -> None:
    database = store_db
    report = migrate(database)
    assert 2 in report.applied  # noqa: PLR2004
    assert _outbox(database) == []
