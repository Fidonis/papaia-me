"""Fixtures: the area wired to a stand-in identity provider and stand-in modules.

`flow` and `assist` answer, `docs` is down (connection refused), `files`
answers 403 to everything, `prefs` holds language, appearance and time zone
with the rules of the real service. All checks here run against stand-ins, not against
a live system.
"""

from __future__ import annotations

import html
import json
import os
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import app.audit
from app.config import Settings
from app.main import create_app
from standins.idp import CLIENT_ID, CLIENT_SECRET, ISSUER, PEOPLE, IdP
from standins.module import StandInModule
from standins.net import Network
from standins.prefs import StandInPrefs

FIXTURES = Path(__file__).parent / "fixtures"
PUBLIC_URL = "https://me.test"
# Key of the session cookie's signature in the tests only (ME_SESSION_SECRET).
SESSION_SECRET = "stand-in-session-key-of-at-least-32-bytes"

CHANNELS = [
    {"value": "mail", "title": {"de": "E-Mail", "en": "Mail"}},
    {"value": "chat", "title": {"de": "Gespräch mit Assistant", "en": "Assistant chat"}},
    {"value": "webhook", "title": {"de": "Webhook Team", "en": "Team webhook"}},
]


@dataclass
class World:
    idp: IdP
    net: Network
    flow: StandInModule
    assist: StandInModule
    files: StandInModule
    settings: Settings
    config_dir: Path
    prefs: StandInPrefs


def make_settings(config_dir: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "client_secret": CLIENT_SECRET,
        "session_secret": SESSION_SECRET,
        "public_url": PUBLIC_URL,
        "config_dir": config_dir,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return make_world(tmp_path)


def make_world(tmp_path: Path) -> World:
    """The stand-ins of the tests, with the area's configuration below `tmp_path`."""
    idp = IdP()
    flow = StandInModule(
        idp=idp,
        audience="flow",
        base_path="/api/v1/me/settings",
        style="flow",
        groups={
            "notifications": {"channels": ["mail"], "quiet_hours": False, "digest": "off"},
            "deputies": {},
        },
        collections={"deputies"},
        sensitive={"deputies"},
        runtime={
            "notifications": {"options": {"channels": CHANNELS}},
            "deputies": {
                "options": {
                    "folder": [
                        {"value": "all", "title": {"de": "Alle Bereiche", "en": "All areas"}},
                        {"value": "sales", "title": {"de": "Vertrieb", "en": "Sales"}},
                    ],
                }
            },
        },
        # Persons the stand-in offers in its person search (contract 3.3).
        people={
            "p-ben": "Ben Muster",
            "p-cem": "Cem Yilmaz",
            "p-bea": "Bea <b>Fett</b>",
            PEOPLE["anna"].sub: PEOPLE["anna"].name,
        },
    )
    assist = StandInModule(
        idp=idp,
        audience="assist-api",
        base_path="/api/v1/me/personal-settings",
        style="assist",
        groups={
            "assistant": {
                "name": "Fido",
                "proactivity": 2,
                "topics": ["mail"],
                "focus_time": None,
                "holiday": None,
            }
        },
        memory={},
    )
    files = StandInModule(
        idp=idp,
        audience="papaia-files",
        base_path="/api/v1/me/settings",
        groups={"sharing": {"public_links": False}},
        forbidden=True,
    )
    net = Network()
    net.add("idp.test", idp.app())
    net.add("flow-api", flow.app())
    net.add("assist-api", assist.app())
    net.add("files-api", files.app())
    prefs = StandInPrefs(idp)
    net.add("prefs", prefs.app())
    net.down.add("docs-api")

    config_dir = tmp_path / "config"
    (config_dir / "personal-settings").mkdir(parents=True)
    shutil.copy(FIXTURES / "registry.yaml", config_dir / "personal-settings" / "registry.yaml")
    return World(idp, net, flow, assist, files, make_settings(config_dir), config_dir, prefs)


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    app = create_app(world.settings, transport=world.net)
    with TestClient(app, base_url=PUBLIC_URL, follow_redirects=False) as c:
        yield c


def sign_in(client: TestClient, idp: IdP, username: str, next_path: str = "/") -> None:
    """Run the code flow as a browser would: area -> provider -> callback."""
    r = client.get("/auth/login", params={"next": next_path})
    assert r.status_code == 302, r.text
    code, state = idp.authorize(r.headers["location"], username)
    r = client.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 302, r.text


def hidden(page: str, name: str) -> str:
    """The value of the first hidden field `name` of a rendered page."""
    marker = f'name="{name}" value="'
    start = page.index(marker) + len(marker)
    return html.unescape(page[start : page.index('"', start)])


def csrf(client: TestClient, path: str = "/") -> str:
    """The CSRF token from a hidden field of a rendered page: a form of the page
    (`csrf_token`) or, where the page has none, a form of the frame (`pk_csrf`);
    both carry the session's one token."""
    page = client.get(path).text
    return hidden(page, "csrf_token" if 'name="csrf_token"' in page else "pk_csrf")


def stamps(client: TestClient, path: str) -> dict[str, str]:
    """What every form of a page of settings sends along: the CSRF token and the version
    the page showed. Without the version (a module that is down) only the token."""
    page = client.get(path).text
    sent = {"csrf_token": hidden(page, "csrf_token")} if 'name="csrf_token"' in page else {}
    sent = sent or {"csrf_token": hidden(page, "pk_csrf")}
    return {**sent, "_etag": hidden(page, "_etag")} if 'name="_etag"' in page else sent


def export_zip(client: TestClient) -> Any:
    """'Alle Daten exportieren' as the confirmation form sends it."""
    return client.post("/data/export.zip", data={"csrf_token": csrf(client, "/data/export")})


def query(location: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}


def audit_rows(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """The `papaia.audit/1` rows the area wrote to its audit log."""
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "papaia.audit"]


# -- the clock audit row times come from ---------------------------------------------

# The instant audit rows carry in tests that freeze it. ME_TEST_FROZEN_TIME
# (an RFC 3339 UTC instant) replaces it, so a run can be repeated at any time of
# day; the default differs from every guarded value of the suite.
FROZEN_TIME_DEFAULT = "2026-11-25T09:13:27Z"


def instant(text: str) -> float:
    """Seconds since the epoch of a UTC instant `YYYY-MM-DDTHH:MM:SS[.fff]Z`."""
    if not text.endswith("Z"):
        raise ValueError("the frozen time must be a UTC instant ending in Z")
    return datetime.fromisoformat(text[:-1] + "+00:00").timestamp()


class FrozenClock:
    """A clock that stands still until a test moves it (`set`)."""

    def __init__(self, at: str) -> None:
        self.now = instant(at)

    def __call__(self) -> float:
        return self.now

    def set(self, at: str) -> None:
        self.now = instant(at)


@pytest.fixture
def frozen_clock() -> FrozenClock:
    return FrozenClock(os.environ.get("ME_TEST_FROZEN_TIME") or FROZEN_TIME_DEFAULT)


@pytest.fixture
def frozen_audit_time(monkeypatch: pytest.MonkeyPatch, frozen_clock: FrozenClock) -> FrozenClock:
    """me-web's audit rows carry the frozen clock's time (`app.audit` reads `datetime.now`)."""

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> _Frozen:
            return cls.fromtimestamp(frozen_clock(), tz)

    monkeypatch.setattr(app.audit, "datetime", _Frozen)
    return frozen_clock
