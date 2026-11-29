"""Schema migrations of `prefs-db` (MF-60, MF-61, MF-62).

`prefs` brings its database up to date when it starts, before it answers a
request. Each migration has a number and a name; it runs once, in order, and
is recorded in `prefs_schema` in the same transaction as its statements, so a
failing step leaves the database as it was. The same path serves a fresh
installation (every step), an upgrade (the missing steps) and a restore of an
older dump (the steps after the dump's version).

Migration 1 is the schema as `prefs` created it before schema versioning, on
every start and without recording a version. Its statements only create what
is missing, so a database created before schema versioning is taken over with
its rows as they are.

A database recorded at a version this release does not know, or with another
name for a known version, is refused: that state was written by a later or a
different release and is not used, so that nothing is lost by guessing.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from papaia_kit.audit.outbox import outbox_ddl

from prefs.config import Dialect
from prefs.store import Database

log = logging.getLogger("prefs")

SCHEMA_TABLE = "prefs_schema"

_SCHEMA_DDL = {
    "sqlite": (
        "CREATE TABLE IF NOT EXISTS prefs_schema ("
        " version INTEGER PRIMARY KEY CHECK (version >= 1),"
        " name TEXT NOT NULL,"
        " applied_at TEXT NOT NULL)"
    ),
    "postgres": (
        "CREATE TABLE IF NOT EXISTS prefs_schema ("
        " version integer PRIMARY KEY CHECK (version >= 1),"
        " name text NOT NULL,"
        " applied_at text NOT NULL)"
    ),
}
# Only one starting instance migrates; a second one waits for the first (MF-62:
# one instance, but a restart overlapping the old container must not race).
_LOCK = {"sqlite": None, "postgres": "LOCK TABLE prefs_schema IN ACCESS EXCLUSIVE MODE"}
_RECORDED = "SELECT version, name FROM prefs_schema ORDER BY version"
_RECORD = {
    "sqlite": "INSERT INTO prefs_schema (version, name, applied_at) VALUES (?, ?, ?)",
    "postgres": "INSERT INTO prefs_schema (version, name, applied_at) VALUES (%s, %s, %s)",
}
# The columns `prefs.store` reads and writes; checked after the last step.
_SHAPE = "SELECT sub, document, etag, updated_at FROM preferences WHERE 1 = 0"


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: dict[Dialect, tuple[str, ...]]


def _baseline(dialect: Dialect) -> tuple[str, ...]:
    preferences = {
        "sqlite": (
            "CREATE TABLE IF NOT EXISTS preferences ("
            " sub TEXT PRIMARY KEY CHECK (length(sub) BETWEEN 1 AND 255),"
            " document TEXT NOT NULL,"
            " etag TEXT NOT NULL,"
            " updated_at TEXT NOT NULL)"
        ),
        "postgres": (
            "CREATE TABLE IF NOT EXISTS preferences ("
            " sub varchar(255) PRIMARY KEY,"
            " document text NOT NULL,"
            " etag varchar(64) NOT NULL,"
            " updated_at text NOT NULL)"
        ),
    }[dialect]
    # The audit outbox of the kit lives in the same database (one transaction
    # for a record and its audit row).
    return (preferences, *outbox_ddl(dialect))


# Migration 2: rows queued before the writer moved into the namespace of the source
# certificate (`papaia-prefs` -> `papaia-me/prefs`). papaia-audit refuses the old
# writer under the `papaia-me` certificate, so such a row would block the outbox for
# ever. The body is the kit's compact JSON (`"writer":"<name>"`, no spaces) without
# a hash or signature (papaia-audit builds the chain at ingest), so only the writer
# is rewritten; the quoted key cannot occur inside a JSON string, where `"` is
# escaped. Delivered rows have left the outbox and are not touched.
_REWRITE_WRITER = (
    "UPDATE audit_outbox SET body = REPLACE(body,"
    ' \'"writer":"papaia-prefs"\', \'"writer":"papaia-me/prefs"\')'
)

# Migration 3: the relay ids of me-web's audit hand-overs (prefs.relay). me-web's
# rows join prefs' outbox, so the source `papaia-me` has one outbox and one gapless
# `source_seq`; a repeated hand-over is recognised by its id and adds no row.
_RELAY = {
    "sqlite": (
        "CREATE TABLE IF NOT EXISTS audit_relay ("
        " relay_id TEXT PRIMARY KEY CHECK (length(relay_id) BETWEEN 22 AND 64),"
        " received_at INTEGER NOT NULL)",
        "CREATE INDEX IF NOT EXISTS audit_relay_received ON audit_relay (received_at)",
    ),
    "postgres": (
        "CREATE TABLE IF NOT EXISTS audit_relay ("
        " relay_id varchar(64) PRIMARY KEY,"
        " received_at bigint NOT NULL)",
        "CREATE INDEX IF NOT EXISTS audit_relay_received ON audit_relay (received_at)",
    ),
}

# Migration 4: the test messages of the last 10 minutes per person and channel
# (ME-07-A8). The limit of 3 is counted here, not in memory, so a restart does not
# reset it; rows older than the window are removed on each call (prefs.store).
_CHANNEL_TESTS = {
    "sqlite": (
        "CREATE TABLE IF NOT EXISTS channel_tests ("
        " sub TEXT NOT NULL CHECK (length(sub) BETWEEN 1 AND 255),"
        " channel TEXT NOT NULL CHECK (length(channel) BETWEEN 1 AND 32),"
        " asked_at INTEGER NOT NULL)",
        "CREATE INDEX IF NOT EXISTS channel_tests_person ON channel_tests (sub, channel)",
        "CREATE INDEX IF NOT EXISTS channel_tests_asked ON channel_tests (asked_at)",
    ),
    "postgres": (
        "CREATE TABLE IF NOT EXISTS channel_tests ("
        " sub varchar(255) NOT NULL,"
        " channel varchar(32) NOT NULL,"
        " asked_at bigint NOT NULL)",
        "CREATE INDEX IF NOT EXISTS channel_tests_person ON channel_tests (sub, channel)",
        "CREATE INDEX IF NOT EXISTS channel_tests_asked ON channel_tests (asked_at)",
    ),
}

MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="preferences and audit outbox",
        statements={"sqlite": _baseline("sqlite"), "postgres": _baseline("postgres")},
    ),
    Migration(
        version=2,
        name="audit writer papaia-me/prefs",
        statements={"sqlite": (_REWRITE_WRITER,), "postgres": (_REWRITE_WRITER,)},
    ),
    Migration(
        version=3,
        name="audit rows of me-web",
        statements={"sqlite": _RELAY["sqlite"], "postgres": _RELAY["postgres"]},
    ),
    Migration(
        version=4,
        name="test messages per person and channel",
        statements={"sqlite": _CHANNEL_TESTS["sqlite"], "postgres": _CHANNEL_TESTS["postgres"]},
    ),
)


class SchemaError(RuntimeError):
    """`prefs-db` cannot be brought to the schema of this release; `prefs` does not start."""


@dataclass(frozen=True)
class MigrationReport:
    before: int
    after: int
    applied: tuple[int, ...]


def _timestamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _recorded(conn: Any) -> list[tuple[int, str]]:
    rows, _ = Database.run(conn, _RECORDED)
    return [(int(version), str(name)) for version, name in rows]


def _check_recorded(recorded: list[tuple[int, str]], known: tuple[Migration, ...]) -> int:
    latest = known[-1].version
    names = {m.version: m.name for m in known}
    for version, name in recorded:
        if version > latest:
            raise SchemaError(
                f"prefs-db is at schema version {version}; this release knows versions up to"
                f" {latest}. Start the release that wrote it or restore an older point."
            )
        if names[version] != name:
            raise SchemaError(
                f"prefs-db records schema version {version} under another name; it was"
                " written by a different release and is not used."
            )
    versions = [version for version, _ in recorded]
    if versions != list(range(1, len(versions) + 1)):
        raise SchemaError("prefs-db records schema versions with a gap; it is not used.")
    return versions[-1] if versions else 0


def migrate(database: Database) -> MigrationReport:
    """Apply the missing migrations in one transaction; refuse a state it does not know."""
    known = MIGRATIONS
    dialect = database.dialect
    try:
        with database.transaction() as conn:
            Database.run(conn, _SCHEMA_DDL[dialect])
            lock = _LOCK[dialect]
            if lock is not None:
                Database.run(conn, lock)
            before = _check_recorded(_recorded(conn), known)
            applied: list[int] = []
            for migration in known:
                if migration.version <= before:
                    continue
                try:
                    for statement in migration.statements[dialect]:
                        Database.run(conn, statement)
                except Exception as exc:
                    # Driver messages may quote values; only the step is named.
                    raise SchemaError(
                        f"migration {migration.version} ({migration.name}) of prefs-db failed"
                        f" ({type(exc).__name__}); nothing of this start was kept."
                    ) from None
                Database.run(
                    conn, _RECORD[dialect], (migration.version, migration.name, _timestamp())
                )
                applied.append(migration.version)
            Database.run(conn, _SHAPE)
    except SchemaError:
        raise
    except Exception as exc:
        raise SchemaError(
            f"prefs-db could not be checked ({type(exc).__name__}); prefs does not start."
        ) from None
    report = MigrationReport(before=before, after=known[-1].version, applied=tuple(applied))
    if report.applied:
        log.info("prefs-db schema brought from version %d to %d", report.before, report.after)
    return report


_EXISTS = {
    "sqlite": "SELECT count(*) FROM sqlite_master WHERE type = 'table' AND name = 'prefs_schema'",
    "postgres": "SELECT count(*) FROM pg_tables WHERE tablename = 'prefs_schema'"
    " AND schemaname = current_schema()",
}


def schema_version(database: Database) -> int:
    """The highest recorded schema version; 0 for a database without a record. Reads only."""
    with database.transaction() as conn:
        rows, _ = Database.run(conn, _EXISTS[database.dialect])
        recorded = _recorded(conn) if int(rows[0][0]) else []
    return recorded[-1][0] if recorded else 0
