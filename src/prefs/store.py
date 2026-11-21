"""`prefs-db`: one row per person, keyed by `sub`, with an etag per version.

Writes are conditional on the etag the caller read (`If-Match`), so of two
writes against the same version exactly one succeeds. The audit outbox of the
kit lives in the same database and is written in the same transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import Any

from papaia_kit.audit.outbox import outbox_ddl

from prefs.config import DatabaseSettings

# Etag of a person without a stored row; a stored row never carries it.
INITIAL_ETAG = "0"
CONNECT_TIMEOUT = 5

_DDL = {
    "sqlite": (
        "CREATE TABLE IF NOT EXISTS preferences ("
        " sub TEXT PRIMARY KEY CHECK (length(sub) BETWEEN 1 AND 255),"
        " document TEXT NOT NULL,"
        " etag TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)",
    ),
    "postgres": (
        "CREATE TABLE IF NOT EXISTS preferences ("
        " sub varchar(255) PRIMARY KEY,"
        " document text NOT NULL,"
        " etag varchar(64) NOT NULL,"
        " updated_at text NOT NULL)",
    ),
}


_SELECT = "SELECT document, etag, updated_at FROM preferences WHERE sub = ?"
_INSERT = (
    "INSERT INTO preferences (sub, document, etag, updated_at) VALUES (?, ?, ?, ?)"
    " ON CONFLICT (sub) DO NOTHING"
)
_UPDATE = "UPDATE preferences SET document = ?, etag = ?, updated_at = ? WHERE sub = ? AND etag = ?"
# Constant statements; only the parameter mark differs between the drivers.
_STATEMENTS = {
    "sqlite": {"select": _SELECT, "insert": _INSERT, "update": _UPDATE},
    "postgres": {
        name: sql.replace("?", "%s")
        for name, sql in {"select": _SELECT, "insert": _INSERT, "update": _UPDATE}.items()
    },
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

    def ensure_schema(self) -> None:
        with self.transaction() as conn:
            for statement in (*_DDL[self.dialect], *outbox_ddl(self.dialect)):
                self.run(conn, statement)

    def clear(self) -> None:
        """Remove every record and pending audit row (a fresh database for a check run)."""
        with self.transaction() as conn:
            self.run(conn, "DELETE FROM preferences")
            self.run(conn, "DELETE FROM audit_outbox")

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
