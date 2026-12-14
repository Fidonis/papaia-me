"""Wiring of the area into the platform (MF-50, MF-05).

One regression test per wiring fault that lives in this repository:

- No. 4 (ME-26): the variables the image reads are declared once, in
  `src/app/env-contract.json`, shipped at `/app/env-contract.json`; compose
  file and `.env.example` are checked against it; `LOG_LEVEL` is read; a
  variable the area does not know is named in the start log.
- No. 5 (ME-28, MF-05): the address of the area comes from one source (the
  catalog entry `me`, `ME_PUBLIC_URL` only for operation without a catalog),
  the way back to the calling module is `?from=<module>:<target>:<key>` and
  never an address, and the area's own account menu has no dead link.
- No. 6 (ME-27-A1): no service of the image's compose file publishes a host port.
- No. 2 (ME-24) and the connection of Studio and Data (ME-20): what the rendered
  registry declares appears in the area, and only that.

All checks run against stand-ins; the joint runs are in the joint test tickets.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import yaml
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient
from test_data import categories
from test_shell_pages import surface, write_catalog

from app import envcontract
from app.config import Settings
from app.main import create_app
from conftest import PUBLIC_URL, SESSION_SECRET, World, csrf, sign_in
from prefs.config import PrefsSettings
from standins.idp import PEOPLE
from standins.module import StandInModule

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ROOT / "docker" / "me" / "compose.yaml"
DIRECT_PORT = ROOT / "docker" / "me" / "compose.direct-port.yaml"
DOCKERFILE = ROOT / "docker" / "me" / "Dockerfile"
CHECK = ROOT / "scripts" / "check_env_contract.py"
FROM_FLOW = "flow:run:42"

# The environment of me-web as the core profile `me` sets it
# (papaia src/infra/me/docker-compose.yml, the core profile `me`).
CORE_ME_WEB = {
    "OIDC_ISSUER": "https://auth.example.test/realms/papaia",
    "OIDC_AUTH_URL": "https://auth.example.test/realms/papaia/protocol/openid-connect/auth",
    "OIDC_TOKEN_URL": "http://keycloak:8080/realms/papaia/protocol/openid-connect/token",
    "OIDC_JWKS_URL": "http://keycloak:8080/realms/papaia/protocol/openid-connect/certs",
    "ME_OIDC_LOGOUT_URL": "",
    "ME_OIDC_INTERNAL_ISSUER": "",
    "ME_OIDC_CLIENT_ID": "papaia-me",
    "ME_OIDC_CLIENT_SECRET": "x",
    "ME_OIDC_SCOPE": "openid profile",
    "ME_SESSION_SECRET": "s" * 32,
    "ME_PUBLIC_URL": "https://me.example.test",
    "ME_ACCOUNT_URL": "",
    "PAPAIA_CONFIG_DIR": "/config",
    "ME_REGISTRY_FILE": "/config/personal-settings/registry.yaml",
    "ME_CATALOG_FILE": "/config/platform/services.json",
    "ME_MODULE_CA_DIR": "/config/personal-settings/module-ca",
    "SSL_CERT_FILE": "/certs/local-ca.crt",
    "PAPAIA_SECURITY_PROFILE": "standard",
    "ME_SECURITY_PROFILE": "",
    "ME_MODULE_TIMEOUT": "2",
    "ME_EXPORT_TIMEOUT": "10",
    "ME_EXPORT_MAX_BYTES": "16777216",
    "ME_MODULE_PORT": "8080",
    "ME_DEFAULT_LANG": "de",
    "ME_INSTALLATION_NAME": "",
    # The core passes an unset platform domain as an empty value.
    "ME_COOKIE_DOMAIN": "",
}


class Reads(Mapping[str, str]):
    """An environment that remembers every name the settings look up."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self.data = dict(values)
        self.read: set[str] = set()

    def __getitem__(self, name: str) -> str:
        self.read.add(name)
        return self.data[name]

    def __contains__(self, name: object) -> bool:
        if isinstance(name, str):
            self.read.add(name)
        return name in self.data

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("the settings must look names up, never list the environment")

    def __len__(self) -> int:
        return len(self.data)


# -- No. 4: variables (ME-26) ----------------------------------------------------------


def _me_web_reads() -> set[str]:
    full = Reads(CORE_ME_WEB)
    Settings.from_env(full)
    # Only the required values: every alias behind an empty first name is looked up too.
    sparse = Reads(
        {
            "OIDC_ISSUER": CORE_ME_WEB["OIDC_ISSUER"],
            "ME_OIDC_CLIENT_SECRET": "x",
            "ME_SESSION_SECRET": "s" * 32,
            "ME_PUBLIC_URL": "https://me.example.test",
        }
    )
    Settings.from_env(sparse)
    return full.read | sparse.read


def _prefs_reads() -> set[str]:
    env = Reads({"OIDC_ISSUER": "https://auth.example.test/realms/papaia"})
    PrefsSettings.from_env(env)
    return env.read


def test_the_contract_names_exactly_what_me_web_reads() -> None:
    """ME-26-A1: one declaration of the variables, equal to what the code reads."""
    assert envcontract.names("me-web") == _me_web_reads()


def test_the_contract_names_exactly_what_prefs_reads() -> None:
    assert envcontract.names("prefs") == _prefs_reads()


def test_the_contract_is_in_the_image_where_the_core_looks_for_it() -> None:
    """ME-26-A1: the core compares its files with `/app/env-contract.json` of the pinned image."""
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    assert "COPY src/app/env-contract.json /app/env-contract.json" in lines
    doc = json.loads(envcontract.CONTRACT_FILE.read_text(encoding="utf-8"))
    assert doc["format"] == envcontract.FORMAT
    for service in ("me-web", "prefs"):
        for var in doc["services"][service]:
            assert set(var) <= {"name", "aliases", "required", "format", "default", "runtime"}
            assert var["format"] in envcontract.FORMATS


def test_log_level_is_read_and_checked() -> None:
    """MF-50 No. 4: the core's `LOG_LEVEL` takes effect instead of being ignored."""
    assert Settings.from_env({**CORE_ME_WEB, "LOG_LEVEL": "warning"}).log_level == "WARNING"
    assert Settings.from_env(CORE_ME_WEB).log_level == "INFO"
    with pytest.raises(SystemExit) as stop:
        Settings.from_env({**CORE_ME_WEB, "LOG_LEVEL": "loud"})
    assert str(stop.value) == "setting LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR"


def test_the_core_environment_starts_without_a_note_on_variables(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ME-26-A2: with the installer's values no line on unknown or missing variables."""
    with caplog.at_level(logging.INFO):
        envcontract.report(CORE_ME_WEB, "me-web")
    assert caplog.records == []


def test_an_unknown_variable_is_named_without_its_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """MF-50 No. 4: a name the area does not read (e.g. `AUTH_PROVIDER`) shows in the log."""
    env = {**CORE_ME_WEB, "AUTH_PROVIDER": "keycloak-secret-value", "PREFS_DB_HOST": "db"}
    with caplog.at_level(logging.WARNING):
        envcontract.report(env, "me-web")
    lines = [r.getMessage() for r in caplog.records]
    assert lines == [
        "setting AUTH_PROVIDER is not read by me-web",
        "setting PREFS_DB_HOST is not read by me-web",
    ]
    # Kept as a substring check: a random secret has no clock- or id-derived look-alike.
    assert "keycloak-secret-value" not in caplog.text


def test_a_missing_required_variable_ends_the_start_with_one_line() -> None:
    """ME-26-A2: one line naming the setting, never a value."""
    env = {k: v for k, v in CORE_ME_WEB.items() if k != "ME_OIDC_CLIENT_SECRET"}
    with pytest.raises(SystemExit) as stop:
        Settings.from_env(env)
    assert str(stop.value) == "setting ME_OIDC_CLIENT_SECRET is required"


def _check(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(CHECK), *args], capture_output=True, text=True, check=False
    )


def test_the_check_passes_on_the_files_of_this_repository() -> None:
    """ME-26-A1: `make check-env-contract` (part of `make lint`) is green here."""
    done = _check()
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_check_fails_on_an_unknown_and_on_a_missing_variable(tmp_path: Path) -> None:
    """ME-26-A1: it passes only when the files and the contract agree."""
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    env = compose["services"]["me-web"]["environment"]
    env["AUTH_PROVIDER"] = "keycloak"
    del env["ME_SESSION_SECRET"]
    changed = tmp_path / "compose.yaml"
    changed.write_text(yaml.safe_dump(compose), encoding="utf-8")
    example = tmp_path / ".env.example"
    example.write_text("LOG_LEVEL=INFO\nME_UNHEARD_OF=1\n", encoding="utf-8")
    done = _check("--compose", str(changed), "--env-example", str(example))
    assert done.returncode == 1
    assert "me-web: AUTH_PROVIDER is not read by the image" in done.stdout
    assert "me-web: ME_SESSION_SECRET is required but not set" in done.stdout
    assert ".env.example: ME_UNHEARD_OF is neither read by the image" in done.stdout


def test_the_check_takes_the_core_files_with_the_contract_of_the_image(tmp_path: Path) -> None:
    """The core runs the same check against the contract taken from the pinned image."""
    compose = {
        "services": {
            "me-web": {"environment": dict(CORE_ME_WEB)},
            "prefs": {"environment": {"OIDC_ISSUER": "${OIDC_ISSUER}"}},
            "prefs-db": {"environment": {"POSTGRES_DB": "prefs"}},
        },
        "secrets": {"prefs-db-password": {"environment": "PREFS_DB_PASSWORD"}},
    }
    core = tmp_path / "docker-compose.yml"
    core.write_text(yaml.safe_dump(compose), encoding="utf-8")
    example = tmp_path / ".env.example"
    example.write_text("ME_SESSION_SECRET=x\nPREFS_DB_PASSWORD=x\n", encoding="utf-8")
    contract = tmp_path / "env-contract.json"
    contract.write_bytes(envcontract.CONTRACT_FILE.read_bytes())
    done = _check(
        "--contract", str(contract), "--compose", str(core), "--env-example", str(example)
    )
    assert done.returncode == 0, done.stdout


# -- No. 6: no host port (ME-27-A1) ---------------------------------------------------


def test_no_service_of_the_compose_file_publishes_a_host_port() -> None:
    """ME-27-A1: me-web is reached through the edge proxy only."""
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert {name: "ports" in svc for name, svc in compose["services"].items()} == {
        "me-web": False,
        "prefs": False,
        "prefs-db": False,
    }


def test_direct_port_access_is_a_separate_file_bound_to_the_loopback() -> None:
    """For development only, and never on all interfaces (ME-27-A2)."""
    override = yaml.safe_load(DIRECT_PORT.read_text(encoding="utf-8"))
    assert list(override["services"]) == ["me-web"]
    ports = override["services"]["me-web"]["ports"]
    assert ports == ["127.0.0.1:${ME_EXT_PORT:-8130}:8000"]


# -- No. 5: one address, the way back (ME-28, MF-05) -----------------------------------


def test_the_address_of_the_area_comes_from_the_catalog(tmp_path: Path) -> None:
    """ME-28-A3: without ME_PUBLIC_URL the address is the catalog's entry `me`."""
    catalog = write_catalog(tmp_path)
    env = {k: v for k, v in CORE_ME_WEB.items() if k != "ME_PUBLIC_URL"}
    settings = Settings.from_env({**env, "ME_CATALOG_FILE": str(catalog)})
    assert settings.public_url == "https://me.example.test"
    assert settings.redirect_uri == "https://me.example.test/auth/callback"


def test_without_catalog_and_address_the_start_says_which_setting_is_missing(
    tmp_path: Path,
) -> None:
    env = {k: v for k, v in CORE_ME_WEB.items() if k != "ME_PUBLIC_URL"}
    with pytest.raises(SystemExit) as stop:
        Settings.from_env({**env, "ME_CATALOG_FILE": str(tmp_path / "missing.json")})
    assert str(stop.value) == (
        "setting ME_PUBLIC_URL is required while the catalog names no module me"
    )


def test_a_second_address_beside_the_catalog_is_named_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    catalog = write_catalog(tmp_path)
    env = {
        **CORE_ME_WEB,
        "ME_PUBLIC_URL": "https://old.example.test",
        "ME_CATALOG_FILE": str(catalog),
    }
    with caplog.at_level(logging.WARNING):
        settings = Settings.from_env(env)
    assert settings.public_url == "https://old.example.test"
    assert [r.getMessage() for r in caplog.records] == [
        "setting ME_PUBLIC_URL differs from the catalog entry me"
    ]


def _with_targets(world: World, *, flow_state: str = "running") -> Path:
    path = write_catalog(world.config_dir)
    doc = json.loads(path.read_text(encoding="utf-8"))
    flow = surface(
        "flow",
        "Flow",
        40,
        ["flow-member"],
        state=flow_state,
        targets={"run": {"pattern": "/runs/{run_id}"}},
    )
    doc["services"] = [flow if s["id"] == "flow" else s for s in doc["services"]]
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _crumbs(page: str) -> list[tuple[str, str | None]]:
    doc = BeautifulSoup(page, "html.parser")
    header = doc.select_one('[data-pk-zone="page-header"]')
    assert header is not None
    return [
        (a.get_text(" ", strip=True), a.get("href"))  # type: ignore[misc]
        for a in header.select("nav li a, nav li span")
    ]


@pytest.fixture
def anna(client: TestClient, world: World) -> Iterator[TestClient]:
    PEOPLE["anna"].roles = ("flow-member", "assist-member", "user")
    try:
        _with_targets(world)
        sign_in(client, world.idp, "anna")
        yield client
    finally:
        PEOPLE["anna"].roles = ()


def test_from_becomes_the_breadcrumb_back_to_the_calling_module(anna: TestClient) -> None:
    """MF-05, ME-28: `?from=` names a catalog target, never an address."""
    r = anna.get(f"/m/flow/notifications?from={FROM_FLOW}")
    assert r.status_code == 200
    crumbs = _crumbs(r.text)
    assert crumbs[0] == ("Zurück zu Flow", "https://flow.example.test/runs/42")


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example/",
        "flow:run:../../x",
        "nowhere:run:42",
        "flow:unknown:42",
        "flow:run:-",
        "flow:run:" + "a" * 300,
    ],
)
def test_a_from_that_does_not_resolve_is_dropped_silently(anna: TestClient, value: str) -> None:
    r = anna.get("/m/flow/notifications", params={"from": value})
    assert r.status_code == 200
    assert not any(label.startswith("Zurück zu") for label, _ in _crumbs(r.text))
    assert "evil.example" not in r.text


def test_a_stopped_calling_module_gets_no_dead_link(client: TestClient, world: World) -> None:
    """ME-28-A4: the area never shows a link to a module that is not running."""
    PEOPLE["anna"].roles = ("flow-member",)
    try:
        _with_targets(world, flow_state="stopped")
        sign_in(client, world.idp, "anna")
        r = client.get(f"/m/flow/notifications?from={FROM_FLOW}")
    finally:
        PEOPLE["anna"].roles = ()
    assert r.status_code == 200
    assert "https://flow.example.test/runs/42" not in r.text


def test_from_survives_the_sign_in(client: TestClient, world: World) -> None:
    """MF-05: a person coming from a module without a session of the area lands back
    on the page with the breadcrumb (no address in the parameter)."""
    _with_targets(world)
    r = client.get(f"/m/flow/notifications?from={FROM_FLOW}")
    assert r.status_code == 303
    target = unquote(parse_qs(urlsplit(r.headers["location"]).query)["next"][0])
    assert target == f"/m/flow/notifications?from={FROM_FLOW}"
    sign_in(client, world.idp, "anna", next_path=target)
    assert _crumbs(client.get(target).text)[0][0] == "Zurück zu Flow"


def test_from_is_passed_on_through_the_forms_and_after_saving(
    anna: TestClient, world: World
) -> None:
    """MF-05: list -> save -> list keeps the breadcrumb; the person stays in the area."""
    page = anna.get(f"/m/flow/notifications?from={FROM_FLOW}").text
    doc = BeautifulSoup(page, "html.parser")
    form = doc.select_one('main form[method="post"]')
    assert form is not None
    assert form["action"] == f"/m/flow/notifications?from={FROM_FLOW}"
    etag = doc.select_one('input[name="_etag"]')
    assert etag is not None
    r = anna.post(
        str(form["action"]),
        data={
            "csrf_token": csrf(anna, "/m/flow/notifications"),
            "_etag": str(etag["value"]),
            "notifications.channels": ["mail"],
            "notifications.digest": "daily",
        },
    )
    assert r.status_code == 303, r.text
    assert r.headers["location"] == f"/m/flow/notifications?from={FROM_FLOW}"


@pytest.mark.parametrize("path", ["/notifications", "/groups/platform"])
def test_from_is_passed_on_by_the_pages_of_the_core_service(anna: TestClient, path: str) -> None:
    page = anna.get(f"{path}?from={FROM_FLOW}").text
    doc = BeautifulSoup(page, "html.parser")
    form = doc.select_one('main form[method="post"]')
    assert form is not None
    assert form["action"] == f"{path}?from={FROM_FLOW}"
    assert _crumbs(page)[0][0] == "Zurück zu Flow"


def test_the_confirmation_dialog_keeps_from_on_both_ways(anna: TestClient, world: World) -> None:
    """MF-05: list -> entry -> confirmation dialog -> list."""
    sub = PEOPLE["anna"].sub
    world.flow.items[(sub, "deputies")] = [
        {
            "id": "d1",
            "state": "active",
            "fields": {"delegate": "p-ben", "folder": "all", "until": "2027-01-31"},
        }
    ]
    page = anna.get(f"/m/flow/deputies/items/d1/end?from={FROM_FLOW}").text
    doc = BeautifulSoup(page, "html.parser")
    cancel = doc.select_one('dialog form[method="get"]')
    confirm = doc.select_one('dialog form[method="post"]')
    assert cancel is not None and confirm is not None
    assert cancel["action"] == "/m/flow/deputies"
    kept = cancel.select_one('input[name="from"]')
    assert kept is not None and kept["value"] == FROM_FLOW
    assert confirm["action"] == f"/m/flow/deputies/items/d1/end?from={FROM_FLOW}"


def test_the_account_menu_of_the_area_without_a_catalog_has_no_dead_link(
    client: TestClient, world: World
) -> None:
    """ME-28-A4: the kit links `/me` while no catalog is there; the area answers it."""
    sign_in(client, world.idp, "anna")
    doc = BeautifulSoup(client.get("/data").text, "html.parser")
    hrefs = {a.get("href") for a in doc.select("a")}
    assert "/me" in hrefs
    r = client.get("/me")
    assert r.status_code == 303
    assert r.headers["location"] == "/"


# -- No. 2 and ME-20: what the registry declares, and only that --------------------------


def _registry(world: World, *, keep: tuple[str, ...], extra: list[dict[str, Any]]) -> None:
    path = world.config_dir / "personal-settings" / "registry.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["modules"] = [m for m in doc["modules"] if m["module"] in keep] + extra
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")


def _declaration(module: str, title: str, audience: str) -> dict[str, Any]:
    return {
        "api": 1,
        "module": module,
        "declared_by": f"addon:papaia-{module}@1.0.0",
        "title": {"de": title, "en": title},
        "endpoint": {
            "service": f"{module}-api",
            "scheme": "http",
            "port": 8080,
            "base_path": "/api/v1/me/settings",
            "audience": audience,
        },
        "data": {
            "summary": "/api/v1/me/data/summary",
            "export": "/api/v1/me/data/export",
            "erasure": "self",
        },
        "groups": [
            {
                "id": "general",
                "title": {"de": f"{title} allgemein", "en": f"{title} general"},
                "data_class": "personal",
                "settings": [
                    {
                        "key": "start_page",
                        "type": "boolean",
                        "default": False,
                        "title": {"de": "Startseite merken", "en": "Remember start page"},
                    }
                ],
            }
        ],
    }


@pytest.fixture
def studio_and_data(world: World) -> tuple[StandInModule, StandInModule]:
    made = []
    for module, audience in (("studio", "papaia-studio"), ("data", "papaia-data")):
        standin = StandInModule(
            idp=world.idp,
            audience=audience,
            base_path="/api/v1/me/settings",
            groups={"general": {"start_page": False}},
        )
        world.net.add(f"{module}-api", standin.app())
        made.append(standin)
    _registry(
        world,
        keep=("flow", "assist"),
        extra=[
            _declaration("studio", "Studio", "papaia-studio"),
            _declaration("data", "Data", "papaia-data"),
        ],
    )
    return made[0], made[1]


def test_studio_and_data_appear_with_their_settings_and_my_data(
    client: TestClient,
    world: World,
    studio_and_data: tuple[StandInModule, StandInModule],
) -> None:
    """ME-20-A1/A2 (area side): declared modules show settings, overview counts and export."""
    studio, data = studio_and_data
    sub = PEOPLE["anna"].sub
    studio.set(sub, "general", {"start_page": True})
    data.set(sub, "general", {"start_page": True})
    sign_in(client, world.idp, "anna")
    nav = BeautifulSoup(client.get("/").text, "html.parser").select_one("nav.pk-nav")
    assert nav is not None
    links = {a.get("href") for a in nav.select("a")}
    assert {"/m/studio/general", "/m/data/general"} <= links
    for module in ("studio", "data"):
        assert client.get(f"/m/{module}/general").status_code == 200
    page = BeautifulSoup(client.get("/data").text, "html.parser")
    for title in ("Studio", "Data"):
        h3 = page.find("h3", string=title)
        assert h3 is not None, title
        card = h3.find_parent("article")
        assert card is not None
        assert categories(card)["Einstellungen"]["Anzahl"] == "1"


@pytest.mark.concept("ME-01-A3")
def test_me_01_a3_a_word_only_in_a_studio_group_title_leads_to_that_group(
    client: TestClient, world: World
) -> None:
    standin = StandInModule(
        idp=world.idp,
        audience="papaia-studio",
        base_path="/api/v1/me/settings",
        groups={"general": {"start_page": False}},
    )
    world.net.add("studio-api", standin.app())
    studio = _declaration("studio", "Studio", "papaia-studio")
    studio["groups"][0]["title"] = {"de": "Favoritenleiste", "en": "Favourites bar"}
    _registry(world, keep=("flow", "assist"), extra=[studio])
    sign_in(client, world.idp, "anna")
    found = BeautifulSoup(client.get("/search?q=favoritenleiste").text, "html.parser")
    hits = [a["href"] for a in found.select("main li a")]
    assert hits == ["/m/studio/general"]
    group = BeautifulSoup(client.get(hits[0]).text, "html.parser")
    legend = group.select_one("fieldset#group-general legend")
    assert legend is not None and legend.get_text(strip=True) == "Favoritenleiste"


def test_without_assistant_in_the_registry_its_pages_are_gone_and_the_rest_works(
    client: TestClient, world: World
) -> None:
    """ME-24-A3: Assistant deactivated and re-rendered: no trace, the area stays usable."""
    _registry(world, keep=("flow",), extra=[])
    sign_in(client, world.idp, "anna")
    home = client.get("/")
    assert home.status_code == 200
    nav = BeautifulSoup(home.text, "html.parser").select_one("nav.pk-nav")
    assert nav is not None
    assert not [a for a in nav.select("a") if str(a.get("href", "")).startswith("/m/assist/")]
    assert "Assistant" not in nav.get_text()
    assert client.get("/m/assist/assistant").status_code == 404
    assert client.get("/m/flow/notifications").status_code == 200


def test_with_assistant_in_the_registry_its_groups_show(client: TestClient, world: World) -> None:
    """ME-24-A1 (area side): the rendered registry holds Assistant; its group shows."""
    sign_in(client, world.idp, "anna")
    nav = BeautifulSoup(client.get("/").text, "html.parser").select_one("nav.pk-nav")
    assert nav is not None
    assert "/m/assist/assistant" in {a.get("href") for a in nav.select("a")}
    page = client.get("/m/assist/assistant")
    assert page.status_code == 200
    assert "Fido" in page.text


def test_create_app_reads_the_environment_once_and_reports_it(
    monkeypatch: pytest.MonkeyPatch, world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """ME-26-A2 at the real entry point: the factory names unknown variables in its log."""
    for name, value in {
        **CORE_ME_WEB,
        "ME_PUBLIC_URL": PUBLIC_URL,
        "ME_SESSION_SECRET": SESSION_SECRET,
        "PAPAIA_CONFIG_DIR": str(world.config_dir),
        "ME_REGISTRY_FILE": str(world.config_dir / "personal-settings" / "registry.yaml"),
        "ME_CATALOG_FILE": str(world.config_dir / "platform" / "services.json"),
        "AUTH_PROVIDER": "keycloak",
    }.items():
        monkeypatch.setenv(name, value)
    with caplog.at_level(logging.WARNING):
        create_app()
    assert "setting AUTH_PROVIDER is not read by me-web" in caplog.text
