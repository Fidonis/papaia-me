"""`prefs-db`: one row per person, keyed by `sub`, with an etag per version.

Writes are conditional on the etag the caller read (`If-Match`), so of two
writes against the same version exactly one succeeds. The audit outbox of the
kit lives in the same database and is written in the same transaction. The
schema is created and upgraded by `prefs.migrations` at start.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any

from prefs.config import DatabaseSettings

# Etag of a person without a stored row; a stored row never carries it.
INITIAL_ETAG = "0"
CONNECT_TIMEOUT = 5

_SELECT = "SELECT document, etag, updated_at FROM preferences WHERE sub = ?"
_INSERT = (
    "INSERT INTO preferences (sub, document, etag, updated_at) VALUES (?, ?, ?, ?)"
    " ON CONFLICT (sub) DO NOTHING"
)
_UPDATE = "UPDATE preferences SET document = ?, etag = ?, updated_at = ? WHERE sub = ? AND etag = ?"
# Relay ids of me-web's hand-overs (prefs.relay): each is taken once.
_CLAIM = (
    "INSERT INTO audit_relay (relay_id, received_at) VALUES (?, ?)"
    " ON CONFLICT (relay_id) DO NOTHING"
)
_EXPIRE = "DELETE FROM audit_relay WHERE received_at < ?"
# Test messages of the last window per person and channel (ME-07-A8).
_TESTS_FORGET = "DELETE FROM channel_tests WHERE asked_at <= ?"
_TESTS_OF = "SELECT asked_at FROM channel_tests WHERE sub = ? AND channel = ? ORDER BY asked_at"
_TESTS_ADD = "INSERT INTO channel_tests (sub, channel, asked_at) VALUES (?, ?, ?)"
_SQL = {
    "select": _SELECT,
    "insert": _INSERT,
    "update": _UPDATE,
    "claim": _CLAIM,
    "expire": _EXPIRE,
    "tests_forget": _TESTS_FORGET,
    "tests_of": _TESTS_OF,
    "tests_add": _TESTS_ADD,
}
# One test message request at a time across instances: the count and the new row
# must not interleave (SQLite serialises writers with BEGIN IMMEDIATE already).
_TESTS_LOCK = {"sqlite": None, "postgres": "LOCK TABLE channel_tests IN EXCLUSIVE MODE"}
# Constant statements; only the parameter mark differs between the drivers.
_STATEMENTS = {
    "sqlite": dict(_SQL),
    "postgres": {name: sql.replace("?", "%s") for name, sql in _SQL.items()},
}


@dataclass(frozen=True)
class Stored:
    document: dict[str, Any]
    etag: str
    updated_at: str


class Database:
    """DB-API access to `prefs-db` in the dialect of the settings."""

    def __init__(self, settings: DatabaseSettings) -> None:
        self.settings = settings
        self.dialect = settings.dialect
        self._sql = _STATEMENTS[self.dialect]

    def _connect(self) -> Any:
        s = self.settings
        if s.dialect == "sqlite":
            assert s.sqlite_file is not None  # noqa: S101 - checked by DatabaseSettings
            # Autocommit mode; transaction() opens each transaction explicitly.
            return sqlite3.connect(s.sqlite_file, timeout=CONNECT_TIMEOUT, isolation_level=None)
        import pg8000.dbapi  # noqa: PLC0415 - only the postgres dialect needs the driver

        return pg8000.dbapi.connect(
            user=s.user,
            host=s.host,
            port=s.port,
            database=s.name,
            password=s.password(),
            timeout=CONNECT_TIMEOUT,
        )

    @contextmanager
    def connection(self) -> Iterator[Any]:
        """A connection the caller commits itself (the audit writer's delivery)."""
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        """One transaction: committed when the block ends, rolled back on an exception."""
        with self.connection() as conn:
            if self.dialect == "sqlite":
                # Take the write lock up front, so the etag check and the write are atomic.
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.rollback()
                raise
            conn.commit()

    def connector(self) -> Callable[[], AbstractContextManager[Any]]:
        return self.connection

    @staticmethod
    def run(conn: Any, sql: str, params: tuple[Any, ...] = ()) -> tuple[list[Any], int]:
        """Run one statement (PEP 249); return its rows and the affected row count."""
        handle = conn.cursor()
        try:
            handle.execute(sql, params)
            rows = list(handle.fetchall()) if handle.description is not None else []
            return rows, int(handle.rowcount)
        finally:
            handle.close()

    def clear(self) -> None:
        """Remove every record and pending audit row (a fresh database for a check run)."""
        with self.transaction() as conn:
            self.run(conn, "DELETE FROM preferences")
            self.run(conn, "DELETE FROM audit_outbox")
            self.run(conn, "DELETE FROM audit_relay")
            self.run(conn, "DELETE FROM channel_tests")

    def get(self, conn: Any, sub: str) -> Stored | None:
        rows, _ = self.run(conn, self._sql["select"], (sub,))
        if not rows:
            return None
        document, etag, updated_at = rows[0]
        return Stored(json.loads(document), str(etag), str(updated_at))

    def put(
        self,
        conn: Any,
        sub: str,
        document: dict[str, Any],
        *,
        expected_etag: str,
        etag: str,
        updated_at: str,
    ) -> bool:
        """Insert or replace the row if it is still at `expected_etag`; False otherwise."""
        body = json.dumps(document, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        if expected_etag == INITIAL_ETAG:
            _, count = self.run(conn, self._sql["insert"], (sub, body, etag, updated_at))
        else:
            params = (body, etag, updated_at, sub, expected_etag)
            _, count = self.run(conn, self._sql["update"], params)
        return count == 1

    def claim_relay(self, conn: Any, relay_id: str, *, now: int, keep: int) -> bool:
        """Record `relay_id` once; False when it was taken before. Forgets ids older than `keep`."""
        self.run(conn, self._sql["expire"], (now - keep,))
        _, count = self.run(conn, self._sql["claim"], (relay_id, now))
        return count == 1

    def count_test(
        self, conn: Any, sub: str, channel: str, *, now: int, window: int, limit: int
    ) -> int | None:
        """Count one test message of `sub` on `channel`, unless `limit` are in the window.

        Rows older than `window` are removed first. Returns None when the call is
        counted, else the seconds until the oldest counted call leaves the window.
        """
        lock = _TESTS_LOCK[self.dialect]
        if lock is not None:
            self.run(conn, lock)
        self.run(conn, self._sql["tests_forget"], (now - window,))
        rows, _ = self.run(conn, self._sql["tests_of"], (sub, channel))
        if len(rows) >= limit:
            return max(1, int(rows[0][0]) + window - now)
        self.run(conn, self._sql["tests_add"], (sub, channel, now))
        return None
