"""Back up and restore `prefs-db` with the commands of docker/me/backup.yaml.

Starts the database image of docker/me/compose.yaml alone, under its own
Compose project, published on 127.0.0.1 only. Steps (ME-46-A1 for `prefs`):

1. `prefs` migrations on the empty database; two persons' preferences stored;
2. the `dump` command of the declaration run in the container (standard output);
3. the project removed with its volumes, started again empty, migrated;
4. the `load` command run in the container (standard input), migrations again;
5. the stored rows compared with those before the dump.

With `--pytest`, the PostgreSQL variants of the preference and migration tests
run against the same database before it is removed. The project is always
removed at the end (`down -v`). The output names counts and versions only; the
generated database password is never printed.

With `--port 0` Docker chooses the loopback port and the check reads it back
after every start, so checks on a shared host (CI runners) do not collide.

Usage::

    uv run python scripts/live_backup_check.py --project NAME --port PORT [--subnet CIDR] [--pytest]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from prefs.config import DatabaseSettings  # noqa: E402 - after the source path
from prefs.migrations import migrate  # noqa: E402
from prefs.store import INITIAL_ETAG, Database  # noqa: E402

PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
SERVICE = "prefs-db"
PERSONS = {
    "3f0c1a52-7d0e-4f53-9a43-2b2f1c0e9a01": {"preferred_channel": "chat_window"},
    "8b6f2d10-41c4-4e1e-8a6b-5f7d9c2e3b02": {"appearance": "dark", "time_zone": "UTC"},
}


def _declaration() -> dict[str, Any]:
    data = yaml.safe_load((ROOT / "docker/me/backup.yaml").read_text(encoding="utf-8"))
    item = next(i for i in data["backup"]["items"] if i["name"] == SERVICE)
    compose = yaml.safe_load((ROOT / "docker/me/compose.yaml").read_text(encoding="utf-8"))
    return {
        "dump": item["dump"],
        "load": item["load"],
        "image": compose["services"][SERVICE]["image"],
    }


def _compose_file(folder: Path, project: str, port: int, image: str, subnet: str | None) -> Path:
    (folder / "db-password").write_text(secrets.token_urlsafe(24), encoding="utf-8")
    (folder / "db-password").chmod(0o644)  # read by the postgres user of the image
    spec = {
        "name": project,
        "services": {
            SERVICE: {
                "image": image,
                "environment": {
                    "POSTGRES_DB": "prefs",
                    "POSTGRES_USER": "prefs",
                    "POSTGRES_PASSWORD_FILE": "/run/secrets/db-password",
                },
                "secrets": ["db-password"],
                "volumes": [f"{SERVICE}:/var/lib/postgresql"],
                "ports": [f"127.0.0.1:{port}:5432" if port else "127.0.0.1::5432"],
                "healthcheck": {
                    "test": ["CMD", "pg_isready", "-U", "prefs", "-d", "prefs"],
                    "interval": "2s",
                    "timeout": "3s",
                    "retries": 30,
                },
            }
        },
        "networks": {
            "default": {"name": f"{project}-net"}
            | ({"ipam": {"config": [{"subnet": subnet}]}} if subnet else {})
        },
        "secrets": {"db-password": {"file": str(folder / "db-password")}},
        "volumes": {SERVICE: {"name": f"{project}-{SERVICE}"}},
    }
    path = folder / "compose.yaml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return path


def _compose(compose: Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(  # noqa: S603 - fixed program, arguments from the declaration
        ["docker", "compose", "-f", str(compose), *args],  # noqa: S607
        input=stdin,
        capture_output=True,
        check=False,
        timeout=180,
    )
    if done.returncode != 0:
        raise SystemExit(f"docker compose {args[0]} failed: {done.stderr.decode()[-400:]}")
    return done.stdout


def _published_port(compose: Path) -> int:
    """The loopback port Docker gave the database (`--port 0`)."""
    answer = _compose(compose, "port", SERVICE, "5432").decode(errors="replace").strip()
    host, _, port = answer.rpartition(":")
    if host != "127.0.0.1" or not port.isdigit() or not 0 < int(port) < 65536:  # noqa: PLR2004
        raise SystemExit(f"unexpected published port of {SERVICE}: {answer[:80]!r}")
    return int(port)


def _rows(database: Database) -> list[tuple[str, str, str, str]]:
    with database.transaction() as conn:
        rows, _ = Database.run(
            conn, "SELECT sub, document, etag, updated_at FROM preferences ORDER BY sub"
        )
    return [(str(a), str(b), str(c), str(d)) for a, b, c, d in rows]


def run(project: str, port: int, *, subnet: str | None, with_pytest: bool) -> dict[str, Any]:
    declared = _declaration()
    with tempfile.TemporaryDirectory(prefix="prefs-backup-") as tmp:
        folder = Path(tmp)
        compose = _compose_file(folder, project, port, declared["image"], subnet)
        exec_args = ("exec", "-T", SERVICE)

        def start() -> tuple[Database, int]:
            _compose(compose, "up", "-d", "--wait")
            bound = port or _published_port(compose)
            settings = DatabaseSettings(
                dialect="postgres",
                host="127.0.0.1",
                port=bound,
                password_file=folder / "db-password",
            )
            return Database(settings), bound

        try:
            database, bound = start()
            first = migrate(database)
            with database.transaction() as conn:
                for sub, document in PERSONS.items():
                    database.put(
                        conn,
                        sub,
                        document,
                        expected_etag=INITIAL_ETAG,
                        etag=secrets.token_urlsafe(8),
                        updated_at="2026-11-22T08:00:00Z",
                    )
            before = _rows(database)
            dump = _compose(compose, *exec_args, *declared["dump"])

            _compose(compose, "down", "-v")
            database, bound = start()
            empty = migrate(database)
            empty_rows = len(_rows(database))

            _compose(compose, *exec_args, *declared["load"], stdin=dump)
            after_load = migrate(database)
            after = _rows(database)
            tests = None
            if with_pytest:
                env = {
                    **os.environ,
                    "PREFS_TEST_POSTGRES": f"127.0.0.1:{bound}",
                    "PREFS_TEST_POSTGRES_PASSWORD": (folder / "db-password").read_text(),
                }
                done = subprocess.run(  # noqa: S603 - fixed arguments
                    [
                        sys.executable,
                        "-m",
                        "pytest",
                        "-q",
                        "-p",
                        "no:cacheprovider",
                        "tests/test_prefs.py",
                        "tests/test_prefs_migrations.py",
                    ],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                tests = {"exit": done.returncode, "summary": done.stdout.strip().splitlines()[-1:]}
        finally:
            _compose(compose, "down", "-v")
    return {
        "dump_bytes": len(dump),
        "persons_before": len(before),
        "rows_after_wipe": empty_rows,
        "persons_after_restore": len(after),
        "rows_equal": before == after,
        "schema": {
            "fresh": [first.before, first.after],
            "after_wipe": [empty.before, empty.after],
            "after_load": [after_load.before, after_load.after, list(after_load.applied)],
        },
        "tests": tests,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", required=True, help="Compose project name of the check")
    parser.add_argument(
        "--port", required=True, type=int, help="host port on 127.0.0.1; 0 lets Docker choose"
    )
    parser.add_argument("--subnet", help="IPv4 subnet of the check's network (CIDR)")
    parser.add_argument("--pytest", action="store_true", help="also run the PostgreSQL tests")
    args = parser.parse_args(argv)
    port_ok = args.port == 0 or 1024 <= args.port <= 65535  # noqa: PLR2004
    if not PROJECT.fullmatch(args.project) or not port_ok:
        parser.error("project must match [a-z0-9][a-z0-9_-]* and port be 0 or lie in 1024..65535")
    if args.subnet is not None:
        try:
            ipaddress.IPv4Network(args.subnet)
        except ValueError:
            parser.error("subnet must be an IPv4 network in CIDR form")
    result = run(args.project, args.port, subnet=args.subnet, with_pytest=args.pytest)
    print(json.dumps(result, indent=2))
    ok = result["rows_equal"] and result["rows_after_wipe"] == 0
    if result["tests"] is not None:
        ok = ok and result["tests"]["exit"] == 0
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
