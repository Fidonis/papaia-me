"""Separation per person and no insight for the administration (ME-32, ME-34, ME-36).

The area holds no content of its own: every value comes from the module that
declares it, read with the token of the signed-in person. An administrator is a
person like any other here; a session the administration took over at the
identity provider is refused. Checked against stand-ins, not on a live system;
the container settings are read from the compose file and the Dockerfile.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import logging
import re
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import PUBLIC_URL, World, audit_rows, csrf, export_zip, sign_in, stamps
from standins.idp import PEOPLE

ROOT = Path(__file__).resolve().parents[1]
ANNA, BEN, DORA = PEOPLE["anna"].sub, PEOPLE["ben"].sub, PEOPLE["dora"].sub
# Marker words: one per person, in every module that holds data of that person.
MARK_A, MARK_B, MARK_D = "Ankerwortanna", "Ankerwortben", "Ankerwortdora"
ANNA_ITEM = "a-deputy-1"


def in_days(n: int) -> str:
    return (dt.date.today() + dt.timedelta(days=n)).isoformat()


def seed(world: World, sub: str, mark: str, item_id: str) -> None:
    """Data of one person in every connected module: values, an entry, memory."""
    world.assist.set(
        sub,
        "assistant",
        {"name": mark, "proactivity": 1, "topics": [], "focus_time": None, "holiday": None},
    )
    world.flow.items[(sub, "deputies")] = [
        {
            "id": item_id,
            "state": "active",
            "fields": {"delegate": "p-cem", "folder": "all", "until": in_days(9), "note": mark},
        }
    ]
    assert world.assist.memory is not None
    world.assist.memory[sub] = [{"id": f"{item_id}-m", "text": mark, "kind": "fact"}]


@pytest.fixture
def three(world: World) -> Iterator[tuple[TestClient, TestClient, TestClient]]:
    """Anna, Ben and Dora (administrator of the realm) in three browsers of one area."""
    world.assist.memory = {}
    seed(world, ANNA, MARK_A, ANNA_ITEM)
    seed(world, BEN, MARK_B, "b-deputy-1")
    seed(world, DORA, MARK_D, "d-deputy-1")
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as a:
        b = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)
        d = TestClient(app, base_url=PUBLIC_URL, follow_redirects=False)
        sign_in(a, world.idp, "anna")
        sign_in(b, world.idp, "ben")
        sign_in(d, world.idp, "dora")
        yield a, b, d


PAGES = ["/", "/m/assist/assistant", "/m/flow/deputies", "/m/flow/notifications", "/data"]


def everything_of(client: TestClient) -> str:
    """Every page, a search and both exports of one person, as one text."""
    parts = [client.get(p).text for p in PAGES]
    parts.append(client.get("/search", params={"q": "Name"}).text)
    archive = zipfile.ZipFile(io.BytesIO(export_zip(client).content))
    parts += [archive.read(n).decode() for n in archive.namelist()]
    token = csrf(client, "/memory/export")
    parts.append(client.post("/memory/export.json", data={"csrf_token": token}).text)
    return "\n".join(parts)


# -- ME-32 separation per person -----------------------------------------------------------


@pytest.mark.concept("3.3", "3.5")
def test_no_page_search_or_export_shows_a_marker_of_another_person(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    """ME-32-A1."""
    a, b, d = three
    for client, own, others in (
        (a, MARK_A, (MARK_B, MARK_D)),
        (b, MARK_B, (MARK_A, MARK_D)),
        (d, MARK_D, (MARK_A, MARK_B)),
    ):
        text = everything_of(client)
        assert own in text
        for other in others:
            # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
            assert other not in text


IDEMPOTENCY = re.compile(r'name="_idempotency" value="[^"]*"')


CORRELATION = re.compile(r"Kennung: <code>[0-9a-f-]{36}</code>")


def page_of(response: Any, *ids: str) -> tuple[int, str]:
    """Status and page, without what differs by construction: the address asked
    for (it is echoed in the language form) and the fresh key of a create form."""
    text = IDEMPOTENCY.sub('name="_idempotency" value=""', response.text)
    # The id of the answer is new per request (MF-09 part 3); its length is fixed.
    text = CORRELATION.sub("Kennung: <code>-</code>", text)
    for value in ids:
        text = text.replace(value, "<id>")
    return response.status_code, text


@pytest.mark.concept("3.3")
@pytest.mark.parametrize("operation", ["end", "renew"])
def test_an_entry_of_another_person_is_not_found_like_an_unknown_one(
    three: tuple[TestClient, TestClient, TestClient], world: World, operation: str
) -> None:
    """ME-32-A2: a write with the id of Anna's entry answers as an unknown id does."""
    _a, b, _d = three
    before = json.dumps(world.flow.items[(ANNA, "deputies")], sort_keys=True)
    token = csrf(b, "/m/flow/deputies")
    form = {"csrf_token": token, "deputies.until": in_days(40)}
    foreign = b.post(f"/m/flow/deputies/items/{ANNA_ITEM}/{operation}", data=form)
    unknown = b.post(f"/m/flow/deputies/items/x-never-issued/{operation}", data=form)
    assert foreign.status_code == 404
    assert page_of(foreign, ANNA_ITEM) == page_of(unknown, "x-never-issued")
    assert json.dumps(world.flow.items[(ANNA, "deputies")], sort_keys=True) == before
    # Nothing about Anna's entry left the area: the module never heard of it from Ben.
    assert not any(ANNA_ITEM in s.path for s in world.flow.seen)


@pytest.mark.concept("3.3")
def test_an_unknown_address_answers_not_found_for_reading_too(
    three: tuple[TestClient, TestClient, TestClient],
) -> None:
    """ME-32-A2, reading: there is no address that reads one entry or one person."""
    _a, b, _d = three
    for path in (
        f"/m/flow/deputies/items/{ANNA_ITEM}",
        f"/m/flow/deputies/{ANNA_ITEM}",
        f"/m/assist/memory/{ANNA_ITEM}-m",
        f"/persons/{ANNA}",
        f"/u/{ANNA}",
    ):
        r = b.get(path)
        assert r.status_code == 404, path
        # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
        assert MARK_A not in r.text


PERSON_PARAMS = {
    "sub": ANNA,
    "user": "anna",
    "user_id": ANNA,
    "person": ANNA,
    "subject": ANNA,
    "as": ANNA,
    "on_behalf_of": ANNA,
    "impersonate": ANNA,
}
PERSON_HEADERS = {
    "X-User": "anna",
    "X-User-Id": ANNA,
    "X-Remote-User": "anna",
    "X-Forwarded-User": "anna",
    "X-Forwarded-Preferred-Username": "anna",
    "X-Auth-Request-User": "anna",
    "X-Papaia-Sub": ANNA,
    "X-Papaia-Person": ANNA,
}


@pytest.mark.concept("3.3")
def test_a_parameter_or_header_naming_another_person_changes_nothing(
    three: tuple[TestClient, TestClient, TestClient], world: World
) -> None:
    """ME-32-A3: the answer is the one without the parameter; nothing is passed on."""
    _a, b, _d = three
    for path in PAGES:
        plain = b.get(path)
        seen = len(world.net.seen)
        named = b.get(path, params=PERSON_PARAMS, headers=PERSON_HEADERS)
        assert page_of(named) == page_of(plain), path
        # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
        assert MARK_A not in named.text
        for req in world.net.seen[seen:]:
            if req.url.host == "idp.test":
                continue
            sent = str(req.url) + json.dumps(
                {k: v for k, v in req.headers.items() if k != "authorization"}
            )
            # Kept as a substring check: a fixed id and name; hex ids cannot spell them.
            assert ANNA not in sent and "anna" not in sent, (path, str(req.url))
    form = stamps(b, "/m/assist/assistant")
    r = b.post(
        "/m/assist/assistant",
        params=PERSON_PARAMS,
        headers=PERSON_HEADERS,
        data={**form, "_action": "save", "assistant.name": "Bento", "sub": ANNA},
    )
    assert r.status_code == 303
    assert world.assist.get(BEN, "assistant")["name"] == "Bento"
    assert world.assist.get(ANNA, "assistant")["name"] == MARK_A


@pytest.mark.concept("3.3")
def test_the_next_person_in_the_same_browser_finds_nothing_of_the_one_before(
    world: World,
) -> None:
    """ME-32-A4: no page is kept for 'Back'; sign-out and sign-in clear the browser's copy."""
    world.assist.memory = {}
    seed(world, ANNA, MARK_A, ANNA_ITEM)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as browser:
        sign_in(browser, world.idp, "anna")
        for path in PAGES:
            assert browser.get(path).headers["cache-control"] == "no-store", path
        out = browser.post("/auth/logout", data={"csrf_token": csrf(browser)})
        assert out.status_code == 303
        assert '"cache"' in out.headers["clear-site-data"]
        assert '"storage"' in out.headers["clear-site-data"]
        r = browser.get("/auth/login", params={"next": "/"})
        code, state = world.idp.authorize(r.headers["location"], "ben")
        r = browser.get("/auth/callback", params={"code": code, "state": state})
        assert r.status_code == 302
        # A new person in this browser: whatever an earlier page left is cleared.
        assert '"cache"' in r.headers["clear-site-data"]
        for path in PAGES:
            # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
            assert MARK_A not in browser.get(path).text, path


# -- ME-34 no insight for the administration ------------------------------------------------


PERSON_WORDS = ("sub", "user", "person", "subject", "uid", "account", "people", "member")


@pytest.mark.concept("3.3")
def test_no_address_lets_anyone_choose_another_person(world: World) -> None:
    """ME-34-A1: no route takes a person, none is meant for an administration."""
    app = create_app(world.settings, transport=world.net)
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        params = set(route.param_convertors)
        assert params <= {"module_name", "group_id", "item_id", "operation", "category_id"}, (
            route.path
        )
        lowered = route.path.lower()
        for word in ("admin", "manage", "verwaltung", "impersonat", "persons", "/users"):
            assert word not in lowered, route.path
        for dep in route.dependant.query_params:
            assert not any(w in dep.name.lower() for w in PERSON_WORDS), (route.path, dep.name)


@pytest.mark.concept("3.3")
def test_an_administrator_sees_only_her_own_records(
    three: tuple[TestClient, TestClient, TestClient], world: World
) -> None:
    """ME-34-A1 and A3: realm roles give no insight; the modules get her own token only."""
    a, _b, d = three
    modules = (world.flow, world.assist)
    marks = [len(m.seen) for m in modules]
    text = everything_of(d)
    assert MARK_D in text
    # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
    assert MARK_A not in text and MARK_B not in text
    during = [s for m, start in zip(modules, marks, strict=True) for s in m.seen[start:]]
    assert during, "the modules were called during Dora's visit"
    assert {s.sub for s in during} == {DORA}
    # A write of hers with the id of Anna's entry: not found, Anna's entry unchanged.
    token = csrf(d, "/m/flow/deputies")
    r = d.post(f"/m/flow/deputies/items/{ANNA_ITEM}/end", data={"csrf_token": token})
    assert r.status_code == 404
    assert world.flow.items[(ANNA, "deputies")][0]["state"] == "active"
    # Anna's own view is untouched by Dora's visit.
    assert MARK_A in a.get("/m/assist/assistant").text


TAKEN_OVER = [
    pytest.param({"impersonator": {"id": DORA, "username": "dora"}}, DORA, id="impersonator"),
    pytest.param({"act": {"sub": DORA}}, DORA, id="act"),
    pytest.param({"impersonator": {"username": "dora"}}, None, id="impersonator-without-id"),
]


@pytest.mark.concept("3.3")
@pytest.mark.parametrize(("acting", "actor"), TAKEN_OVER)
def test_a_session_the_administration_took_over_is_refused_and_audited(
    client: TestClient,
    world: World,
    caplog: pytest.LogCaptureFixture,
    acting: dict[str, Any],
    actor: str | None,
) -> None:
    """ME-34-A2: a message, no session, one audit row naming both identities."""
    caplog.set_level(logging.INFO, logger="papaia.audit")
    world.assist.set(
        ANNA,
        "assistant",
        {"name": MARK_A, "proactivity": 1, "topics": [], "focus_time": None, "holiday": None},
    )
    r = client.get("/auth/login", params={"next": "/m/assist/assistant"})
    code, state = world.idp.authorize(r.headers["location"], "anna", acting=acting)
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 403
    assert "Mein Bereich" in r.text
    # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
    assert MARK_A not in r.text
    assert "papaia_me_session=" not in r.headers.get("set-cookie", "")
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]
    assert client.get("/m/assist/assistant").status_code == 303
    assert not world.assist.requests_by(ANNA)
    rows = [row for row in audit_rows(caplog) if row.get("error_code") == "impersonated_session"]
    assert len(rows) == 1
    row = rows[0]
    assert row["result"] == "denied"
    assert row["operation"] == "login"
    assert row["object_ref"] == {"type": "person", "id": ANNA}
    assert row["event"] == "login_failed"
    # The acting identity is the one that signed in; without its id the person's stands.
    assert row["sub"] == (actor or ANNA)


@pytest.mark.concept("3.3")
def test_a_refresh_that_names_an_acting_identity_ends_the_session(
    client: TestClient, world: World
) -> None:
    """ME-34-A2: a session that turns into a taken-over one on refresh ends."""
    sign_in(client, world.idp, "anna")
    assert client.get("/m/assist/assistant").status_code == 200
    for grant in world.idp.refresh.values():
        grant.acting = {"impersonator": {"id": DORA, "username": "dora"}}
    for session in client.app.state.sessions.all():  # type: ignore[attr-defined]
        session.access_expires_at = 0
        session.module_tokens.clear()
    r = client.get("/m/assist/assistant")
    assert r.status_code == 303
    assert r.headers["location"].startswith("/auth/login")
    assert list(client.app.state.sessions.all()) == []  # type: ignore[attr-defined]


def test_the_operations_guide_names_the_remaining_ways() -> None:
    """ME-34-A4: password reset, database and backup, each with its measure."""
    text = (ROOT / "docs" / "betrieb-trennung.md").read_text(encoding="utf-8")
    for words in (
        "Kennwort",
        "Datenbank",
        "Sicherung",
        "Sitzungsübernahme",
        "organisatorisch",
        "impersonation",
    ):
        assert words in text, words


# -- ME-36 the area holds no content and no values ------------------------------------------


@pytest.mark.concept("3.5", "3.6")
def test_a_full_run_leaves_no_content_on_disk_or_in_any_log(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ME-36 storage scan: after pages, writes, search and exports nothing is kept."""
    work, temp = tmp_path / "work", tmp_path / "temp"
    work.mkdir()
    temp.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    caplog.set_level(logging.DEBUG)
    config_before = {p: p.read_bytes() for p in world.config_dir.rglob("*") if p.is_file()}
    world.assist.memory = {}
    seed(world, ANNA, MARK_A, ANNA_ITEM)
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        sign_in(c, world.idp, "anna")
        everything_of(c)
        c.get("/search", params={"q": MARK_A})
        sent = stamps(c, "/m/assist/assistant")
        token = sent["csrf_token"]
        c.post(
            "/m/assist/assistant",
            data={**sent, "_action": "save", "assistant.name": MARK_A + "neu"},
        )
        c.post(
            "/m/flow/deputies/items",
            data={
                "csrf_token": token,
                "deputies.delegate": "p-cem",
                "deputies.folder": "sales",
                "deputies.until": in_days(14),
            },
        )
        c.post("/auth/logout", data={"csrf_token": csrf(c)})
    assert world.assist.get(ANNA, "assistant")["name"] == MARK_A + "neu"
    assert [p for p in work.rglob("*")] == []
    assert [p for p in temp.rglob("*")] == []
    config_after = {p: p.read_bytes() for p in world.config_dir.rglob("*") if p.is_file()}
    assert config_after == config_before
    for record in caplog.records:
        line = record.getMessage() + repr(record.args)
        # Kept as a substring check: a fixed synthetic marker no clock or random id can spell.
        assert MARK_A not in line, record.name


def _compose_service(name: str) -> dict[str, Any]:
    compose = yaml.safe_load((ROOT / "docker" / "me" / "compose.yaml").read_text())
    service: dict[str, Any] = compose["services"][name]
    return service


def test_the_container_runs_read_only_without_a_volume() -> None:
    """ME-36-A1: read-only file system, no volume, a small /tmp in memory, no privileges."""
    web = _compose_service("me-web")
    assert web["read_only"] is True
    assert web["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in web["security_opt"]
    # Only configuration, bound read-only; no named volume and nothing writable.
    for mount in web.get("volumes", []):
        source, _, rest = str(mount).partition(":")
        assert source.startswith(("${", "./", "/")), mount
        assert rest.endswith(":ro"), mount
    # The container's own /tmp in memory, not a path on this machine.
    assert web["tmpfs"] == ["/tmp:size=16m,mode=1777,noexec,nosuid,nodev"]  # noqa: S108
    dockerfile = (ROOT / "docker" / "me" / "Dockerfile").read_text()
    users = [line.split()[1] for line in dockerfile.splitlines() if line.startswith("USER ")]
    assert users and users[-1] not in ("0", "root")
    assert "VOLUME" not in dockerfile


@pytest.mark.concept("3.3")
def test_pages_with_personal_data_forbid_every_cache(client: TestClient, world: World) -> None:
    """ME-36-A3: no shared or private cache keeps a page with personal data."""
    sign_in(client, world.idp, "anna")
    for path in [*PAGES, "/search?q=Name", "/data/export", "/memory/export", "/nowhere"]:
        r = client.get(path)
        assert r.headers["cache-control"] == "no-store", path
        assert r.headers["pragma"] == "no-cache", path
        assert r.headers["expires"] == "0", path
    archive = export_zip(client)
    assert archive.headers["cache-control"] == "no-store"
    assert archive.headers["pragma"] == "no-cache"
