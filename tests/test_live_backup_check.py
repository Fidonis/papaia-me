"""scripts/live_backup_check.py with a port Docker chooses (`PORT=0`).

Several CI runners share one Docker host, so the CI job lets Docker pick the
loopback port of the check's database and reads it back after every start
(the port changes when the project is started again after `down -v`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import live_backup_check as lbc
import pytest
import yaml


def test_fixed_port_is_published_on_loopback(tmp_path: Path) -> None:
    path = lbc._compose_file(tmp_path, "itk-x", 57040, "postgres:18.3", None)
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert spec["services"][lbc.SERVICE]["ports"] == ["127.0.0.1:57040:5432"]


def test_port_zero_lets_docker_choose_on_loopback(tmp_path: Path) -> None:
    path = lbc._compose_file(tmp_path, "itk-x", 0, "postgres:18.3", "10.211.172.0/24")
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert spec["services"][lbc.SERVICE]["ports"] == ["127.0.0.1::5432"]


@pytest.mark.parametrize(
    ("output", "port"),
    [(b"127.0.0.1:49153\n", 49153), (b"127.0.0.1:32768", 32768)],
)
def test_published_port_is_read_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, output: bytes, port: int
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake(compose: Path, *args: str, stdin: bytes | None = None) -> bytes:
        calls.append(args)
        return output

    monkeypatch.setattr(lbc, "_compose", fake)
    assert lbc._published_port(tmp_path / "compose.yaml") == port
    assert calls == [("port", lbc.SERVICE, "5432")]


@pytest.mark.parametrize("output", [b"", b"0.0.0.0:5432\n", b"127.0.0.1:abc\n", b"127.0.0.1:0\n"])
def test_unexpected_port_output_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, output: bytes
) -> None:
    def fake(compose: Path, *args: Any, stdin: bytes | None = None) -> bytes:
        return output

    monkeypatch.setattr(lbc, "_compose", fake)
    with pytest.raises(SystemExit):
        lbc._published_port(tmp_path / "compose.yaml")


@pytest.mark.parametrize(
    ("port", "ok"), [("0", True), ("1024", True), ("65535", True), ("80", False), ("65536", False)]
)
def test_port_argument(monkeypatch: pytest.MonkeyPatch, port: str, ok: bool) -> None:
    seen: list[int] = []

    def fake_run(project: str, port: int, **kwargs: Any) -> dict[str, Any]:
        seen.append(port)
        return {"rows_equal": True, "rows_after_wipe": 0, "tests": None}

    monkeypatch.setattr(lbc, "run", fake_run)
    if ok:
        assert lbc.main(["--project", "itk-x", "--port", port]) == 0
        assert seen == [int(port)]
    else:
        with pytest.raises(SystemExit):
            lbc.main(["--project", "itk-x", "--port", port])
        assert seen == []


def test_usage_in_the_makefile_names_port_zero() -> None:
    root = Path(__file__).resolve().parent.parent
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    line = next(x for x in makefile.splitlines() if x.startswith("backup-check:"))
    assert "PORT=0" in line
