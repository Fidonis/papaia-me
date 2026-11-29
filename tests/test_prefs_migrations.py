"""Install, upgrade and restore of `prefs-db` (ME-44, ME-45, ME-46; MF-60 to MF-62).

`prefs` brings its schema up to date when it starts: numbered migrations, each
applied once and recorded in `prefs_schema`. A database the first release left
behind (tables, no record of a version) is taken over as it is; a database a
later release wrote is refused instead of being used. Preferences survive an
upgrade, a second upgrade to the same version and a restore of an older dump.

Runs on SQLite; with `PREFS_TEST_POSTGRES=<host>:<port>` (and
`PREFS_TEST_POSTGRES_PASSWORD`) every test also runs against PostgreSQL.
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from value_checks import assert_values_absent_in_text

from prefs import migrations
from prefs.config import DatabaseSettings, PrefsSettings
from prefs.main import create_app
from prefs.migrations import MIGRATIONS, SchemaError, migrate, schema_version
from prefs.store import INITIAL_ETAG, Database
from standins.realm import ISSUER, Realm

ANNA = "3f0c1a52-7d0e-4f53-9a43-2b2f1c0e9a01"
BEN = "8b6f2d10-41c4-4e1e-8a6b-5f7d9c2e3b02"
ANNA_DOC = {"preferred_channel": "chat_window", "time_zone": "Europe/Vienna"}
BEN_DOC = {"appearance": "dark", "quiet_hours": {"enabled": True, "start": "20:00"}}

# The schema as prefs created it on every start before schema versioning (no version record).
UNVERSIONED_SCHEMA = {
    "sqlite": (
        "CREATE TABLE IF NOT EXISTS preferences ("
        " sub TEXT PRIMARY KEY CHECK (length(sub) BETWEEN 1 AND 255),"
        " document TEXT NOT NULL,"
        " etag TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS audit_outbox_state ("
        " id INTEGER PRIMARY KEY CHECK (id = 1),"
        " last_source_seq INTEGER NOT NULL CHECK (last_source_seq >= 0))",
        "INSERT INTO audit_outbox_state (id, last_source_seq) VALUES (1, 0)"
        " ON CONFLICT (id) DO NOTHING",
        "CREATE TABLE IF NOT EXISTS audit_outbox ("
        " source_seq INTEGER PRIMARY KEY CHECK (source_seq >= 1),"
        " created_at TEXT NOT NULL,"
        " body TEXT NOT NULL)",
    ),
    "postgres": (
        "CREATE TABLE IF NOT EXISTS preferences ("
        " sub varchar(255) PRIMARY KEY,"
        " document text NOT NULL,"
        " etag varchar(64) NOT NULL,"
        " updated_at text NOT NULL)",
        "CREATE TABLE IF NOT EXISTS audit_outbox_state ("
        " id smallint PRIMARY KEY CHECK (id = 1),"
        " last_source_seq bigint NOT NULL CHECK (last_source_seq >= 0))",
        "INSERT INTO audit_outbox_state (id, last_source_seq) VALUES (1, 0)"
        " ON CONFLICT (id) DO NOTHING",
        "CREATE TABLE IF NOT EXISTS audit_outbox ("
        " source_seq bigint PRIMARY KEY CHECK (source_seq >= 1),"
        " created_at text NOT NULL,"
        " body text NOT NULL)",
    ),
}


def _settings(kind: str, tmp_path: Path) -> DatabaseSettings:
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


def _drop_all(database: Database) -> None:
    with database.transaction() as conn:
        for table in ("prefs_schema", "preferences", "audit_outbox", "audit_outbox_state"):
            Database.run(conn, f"DROP TABLE IF EXISTS {table}")


@pytest.fixture(params=["sqlite", "postgres"])
def database(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Database]:
    db = Database(_settings(request.param, tmp_path))
    _drop_all(db)
    yield db
    _drop_all(db)


def _unversioned_schema(database: Database) -> None:
    with database.transaction() as conn:
        for statement in UNVERSIONED_SCHEMA[database.dialect]:
            Database.run(conn, statement)


def _put(database: Database, sub: str, document: dict[str, Any], etag: str) -> None:
    with database.transaction() as conn:
        assert database.put(
            conn,
            sub,
            document,
            expected_etag=INITIAL_ETAG,
            etag=etag,
            updated_at="2026-11-20T10:00:00Z",
        )


def _rows(database: Database) -> list[tuple[str, dict[str, Any], str, str]]:
    with database.transaction() as conn:
        rows, _ = Database.run(
            conn, "SELECT sub, document, etag, updated_at FROM preferences ORDER BY sub"
        )
    return [(str(s), json.loads(d), str(e), str(u)) for s, d, e, u in rows]


def _versions(database: Database) -> list[tuple[int, str]]:
    with database.transaction() as conn:
        rows, _ = Database.run(conn, "SELECT version, name FROM prefs_schema ORDER BY version")
    return [(int(v), str(n)) for v, n in rows]


LATEST = MIGRATIONS[-1].version


# -- ME-44 / MF-60: a fresh installation ---------------------------------------------


def test_fresh_database_gets_every_migration_once(database: Database) -> None:
    report = migrate(database)
    assert report.before == 0
    assert report.after == LATEST
    assert report.applied == tuple(m.version for m in MIGRATIONS)
    assert _versions(database) == [(m.version, m.name) for m in MIGRATIONS]
    assert schema_version(database) == LATEST
    _put(database, ANNA, ANNA_DOC, "e-anna")
    assert _rows(database)[0][1] == ANNA_DOC


def test_migrations_are_numbered_without_gaps() -> None:
    assert [m.version for m in MIGRATIONS] == list(range(1, len(MIGRATIONS) + 1))
    assert len({m.name for m in MIGRATIONS}) == len(MIGRATIONS)
    for m in MIGRATIONS:
        assert set(m.statements) == {"sqlite", "postgres"}


# -- ME-45 / MF-61: upgrade keeps preferences ------------------------------------------


def test_upgrade_from_before_schema_versioning_keeps_preferences(database: Database) -> None:
    _unversioned_schema(database)
    _put(database, ANNA, ANNA_DOC, "e-anna")
    _put(database, BEN, BEN_DOC, "e-ben")
    before = _rows(database)

    report = migrate(database)

    assert report.before == 0
    assert report.after == LATEST
    assert _rows(database) == before
    assert schema_version(database) == LATEST


def test_second_upgrade_to_the_same_version_changes_nothing(database: Database) -> None:
    _unversioned_schema(database)
    _put(database, ANNA, ANNA_DOC, "e-anna")
    migrate(database)
    rows, versions = _rows(database), _versions(database)

    report = migrate(database)

    assert report.applied == ()
    assert report.before == report.after == LATEST
    assert _rows(database) == rows
    assert _versions(database) == versions


def test_audit_rows_waiting_for_delivery_survive_the_upgrade(database: Database) -> None:
    _unversioned_schema(database)
    with database.transaction() as conn:
        Database.run(conn, "UPDATE audit_outbox_state SET last_source_seq = 7 WHERE id = 1")
        Database.run(
            conn, "INSERT INTO audit_outbox (source_seq, created_at, body) VALUES (7, 't', '{}')"
        )
    migrate(database)
    with database.transaction() as conn:
        state, _ = Database.run(conn, "SELECT last_source_seq FROM audit_outbox_state")
        pending, _ = Database.run(conn, "SELECT source_seq FROM audit_outbox")
    assert [int(r[0]) for r in state] == [7]
    assert [int(r[0]) for r in pending] == [7]


def test_a_failing_migration_leaves_the_database_as_it_was(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unversioned_schema(database)
    _put(database, ANNA, ANNA_DOC, "e-anna")
    broken = migrations.Migration(
        version=LATEST + 1,
        name="broken step",
        statements={
            "sqlite": ("ALTER TABLE preferences ADD COLUMN extra TEXT", "SELECT * FROM missing"),
            "postgres": ("ALTER TABLE preferences ADD COLUMN extra text", "SELECT * FROM missing"),
        },
    )
    monkeypatch.setattr(migrations, "MIGRATIONS", (*MIGRATIONS, broken))
    with pytest.raises(SchemaError) as caught:
        migrations.migrate(database)
    assert "broken step" in str(caught.value)
    assert_values_absent_in_text(str(caught.value), (ANNA,), what="error message")
    monkeypatch.undo()
    # Nothing of the run is kept: no version record, no new column.
    assert schema_version(database) == 0
    with database.transaction() as conn:
        rows, _ = Database.run(conn, "SELECT * FROM preferences")
    assert len(rows[0]) == 4  # noqa: PLR2004 - sub, document, etag, updated_at


# -- ME-46 / MF-62: restore keeps preferences ---------------------------------------------


def test_restore_of_an_older_state_keeps_its_preferences(tmp_path: Path) -> None:
    """A copy of the database is taken, the stack is wiped and the copy comes back.

    The PostgreSQL round trip through `pg_dump`/`pg_restore` with the commands of
    `docker/me/backup.yaml` is `make backup-check`; here the same steps run on a
    file copy, which is what a restore hands `prefs` at its next start.
    """
    live = Database(DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"))
    migrate(live)
    _put(live, ANNA, ANNA_DOC, "e-anna")
    _put(live, BEN, BEN_DOC, "e-ben")
    before = _rows(live)
    backup = tmp_path / "backup.sqlite3"
    shutil.copyfile(tmp_path / "prefs.sqlite3", backup)

    (tmp_path / "prefs.sqlite3").unlink()  # stack and volumes gone
    fresh = Database(DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"))
    migrate(fresh)  # the new installation starts empty
    assert _rows(fresh) == []

    shutil.copyfile(backup, tmp_path / "prefs.sqlite3")  # restore
    report = migrate(fresh)  # next start of prefs
    assert report.applied == ()
    assert _rows(fresh) == before


def test_restore_of_a_dump_from_before_schema_versioning_is_upgraded_at_start(
    database: Database,
) -> None:
    _unversioned_schema(database)
    _put(database, ANNA, ANNA_DOC, "e-anna")
    before = _rows(database)
    report = migrate(database)
    assert report.before == 0
    assert _rows(database) == before


def test_database_of_a_newer_release_is_refused(database: Database) -> None:
    migrate(database)
    with database.transaction() as conn:
        Database.run(
            conn,
            "INSERT INTO prefs_schema (version, name, applied_at) VALUES (?, ?, ?)"
            if database.dialect == "sqlite"
            else "INSERT INTO prefs_schema (version, name, applied_at) VALUES (%s, %s, %s)",
            (LATEST + 1, "from a later release", "2026-11-21T00:00:00Z"),
        )
    with pytest.raises(SchemaError) as caught:
        migrate(database)
    assert f"version {LATEST + 1}" in str(caught.value)
    assert f"up to {LATEST}" in str(caught.value)


def test_database_with_a_foreign_migration_name_is_refused(database: Database) -> None:
    migrate(database)
    with database.transaction() as conn:
        Database.run(conn, "UPDATE prefs_schema SET name = 'other branch' WHERE version = 1")
    with pytest.raises(SchemaError) as caught:
        migrate(database)
    assert "version 1" in str(caught.value)


def test_prefs_does_not_start_on_a_database_it_cannot_use(tmp_path: Path) -> None:
    db = Database(DatabaseSettings(dialect="sqlite", sqlite_file=tmp_path / "prefs.sqlite3"))
    migrate(db)
    with db.transaction() as conn:
        Database.run(
            conn,
            "INSERT INTO prefs_schema (version, name, applied_at) VALUES (?, ?, ?)",
            (LATEST + 1, "from a later release", "2026-11-21T00:00:00Z"),
        )
    settings = PrefsSettings(issuer=ISSUER, database=db.settings)
    with pytest.raises(SchemaError):
        create_app(settings, jwks=Realm().jwks, transport=object(), database=db)  # type: ignore[arg-type]
