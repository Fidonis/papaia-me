"""ME-27-A3: security headers on every page and the attributes of every cookie.

The edge proxy passes the answers of `me-web` through unchanged; it adds only
`Strict-Transport-Security` (MF-43). So the headers checked here are those a
browser receives through the proxy, for every page of `ui/pages.yaml` and for
the answers around them (sign-in, a 404, a refused form). The proxy itself is
checked in the joint test against the integration stack.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from conftest import World, sign_in

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "ui" / "pages.yaml"
# Stand-in values for the placeholders of the page list; an id that does not
# exist gives a 404, which must carry the same headers.
PLACEHOLDERS = {
    "module": "flow",
    "group": "notifications",
    "item": "item-1",
    "operation": "end",
    "category": "settings",
    "entry_id": "m-1",
    "item_id": "m-1",
    "team": "t-1",
    "reminder_id": "r-1",
    "delegation": "d-1",
    "purpose": "read",
    "account": "a-1",
    "service": "flow",
}
# Values that let a script run from somewhere other than this origin's files.
UNSAFE_SCRIPT = ("'unsafe-inline'", "'unsafe-eval'", "'unsafe-hashes'", "*", "data:", "http:")
# The kit's display cookie (`<appearance>.<locale>.<etag>`): its theme script reads
# it, so it cannot be HttpOnly; it carries no secret and nothing of the person.
SCRIPT_READABLE = {"pk_ui": re.compile(r"^[a-z]+\.[a-z]{2,7}\.[A-Za-z0-9._~-]{1,256}$")}


def directives(policy: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for part in policy.split(";"):
        words = part.split()
        if words:
            out.setdefault(words[0].lower(), [w.lower() for w in words[1:]])
    return out


def header_problems(headers: Mapping[str, str]) -> list[str]:
    """What the answer lacks: a CSP without inline script and without foreign frames."""
    problems: list[str] = []
    policy = headers.get("content-security-policy")
    if policy is None:
        return ["no Content-Security-Policy"]
    found = directives(policy)
    script = found.get("script-src", found.get("default-src"))
    if script is None:
        problems.append("no script-src and no default-src")
    elif any(value in script for value in UNSAFE_SCRIPT) or any(
        value.startswith(("'nonce-", "'sha")) for value in script
    ):
        problems.append(f"script-src allows inline or foreign script: {' '.join(script)}")
    frames = found.get("frame-ancestors")
    if frames not in (["'none'"], ["'self'"]):
        problems.append(f"frame-ancestors does not forbid foreign frames: {frames}")
    if headers.get("x-content-type-options", "").lower() != "nosniff":
        problems.append("no X-Content-Type-Options: nosniff")
    if not headers.get("referrer-policy"):
        problems.append("no Referrer-Policy")
    return problems


def cookie_problems(set_cookies: list[str]) -> list[str]:
    """Every cookie Secure and SameSite; HttpOnly unless it is the kit's display cookie."""
    problems: list[str] = []
    for header in set_cookies:
        name, _, rest = header.partition("=")
        value = rest.split(";", 1)[0].strip('"')
        attributes = {a.strip().split("=", 1)[0].lower(): a.strip() for a in rest.split(";")[1:]}
        if "secure" not in attributes:
            problems.append(f"{name}: not Secure")
        same_site = attributes.get("samesite", "").lower()
        if same_site not in ("samesite=lax", "samesite=strict"):
            problems.append(f"{name}: SameSite is not Lax or Strict")
        readable = SCRIPT_READABLE.get(name)
        if "httponly" not in attributes and (readable is None or not readable.match(value)):
            problems.append(f"{name}: not HttpOnly")
    return problems


def page_paths() -> list[str]:
    raw = yaml.safe_load(PAGES.read_text(encoding="utf-8"))
    # A state page without a path of its own (no_access) is a page of the kit.
    paths = {page["path"].format(**PLACEHOLDERS) for page in raw["pages"] if "path" in page}
    return sorted(paths)


# -- the checks themselves fail where they must ------------------------------------------

GOOD = {
    "content-security-policy": "default-src 'none'; script-src 'self'; frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


@pytest.mark.concept("ME-27-A3")
@pytest.mark.parametrize(
    ("policy", "problem"),
    [
        ("default-src 'none'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'", "inline"),
        ("default-src 'none'; script-src 'self' 'nonce-abc'; frame-ancestors 'none'", "inline"),
        ("default-src *; frame-ancestors 'none'", "inline"),
        ("default-src 'none'; script-src 'self'", "frame-ancestors"),
        ("default-src 'none'; script-src 'self'; frame-ancestors *", "frame-ancestors"),
        ("frame-ancestors 'none'", "no script-src"),
    ],
)
def test_the_header_check_fails_on_inline_script_and_on_foreign_frames(
    policy: str, problem: str
) -> None:
    assert header_problems(GOOD) == []
    found = header_problems({**GOOD, "content-security-policy": policy})
    assert any(problem in p for p in found), found
    assert header_problems({k: v for k, v in GOOD.items() if k != "x-content-type-options"})


@pytest.mark.concept("ME-27-A3")
def test_the_cookie_check_fails_on_each_missing_attribute() -> None:
    good = "me_session=abc; HttpOnly; Path=/; SameSite=lax; Secure"
    assert cookie_problems([good]) == []
    assert cookie_problems(["me_session=abc; Path=/; SameSite=lax; Secure"]) == [
        "me_session: not HttpOnly"
    ]
    assert cookie_problems(["me_session=abc; HttpOnly; SameSite=lax"]) == ["me_session: not Secure"]
    assert cookie_problems(["me_session=abc; HttpOnly; Secure; SameSite=none"])
    # The display cookie may be read by script only with its own form of value.
    assert cookie_problems(["pk_ui=dark.en.abc; Path=/; SameSite=lax; Secure"]) == []
    assert cookie_problems(["pk_ui=token-value; Path=/; SameSite=lax; Secure"])


# -- every page and every cookie of the area ---------------------------------------------


def _answers(client: TestClient, world: World) -> list[tuple[str, httpx.Response]]:
    seen: list[tuple[str, httpx.Response]] = [
        ("/ (signed out)", client.get("/")),
        ("/healthz", client.get("/healthz")),
    ]
    sign_in(client, world.idp, "anna")
    seen += [(path, client.get(path)) for path in page_paths()]
    seen += [
        ("/m/nope/x", client.get("/m/nope/x")),
        ("POST /m/flow/notifications", client.post("/m/flow/notifications", data={})),
    ]
    return seen


@pytest.mark.concept("ME-27-A3")
def test_every_page_carries_the_security_headers(client: TestClient, world: World) -> None:
    answers = _answers(client, world)
    assert len(answers) > len(page_paths())
    for path, answer in answers:
        assert answer.status_code < 500, (path, answer.status_code)  # noqa: PLR2004
        assert header_problems(answer.headers) == [], path
        if not path.startswith("/healthz"):
            assert answer.headers["cache-control"] == "no-store", path


@pytest.mark.concept("ME-27-A3")
def test_every_cookie_of_the_area_is_secure_samesite_and_httponly(
    client: TestClient, world: World
) -> None:
    set_cookies: list[str] = []
    r = client.get("/auth/login")
    set_cookies += r.headers.get_list("set-cookie")
    code, state = world.idp.authorize(r.headers["location"], "anna")
    r = client.get("/auth/callback", params={"code": code, "state": state})
    set_cookies += r.headers.get_list("set-cookie")
    pk_csrf = re.search(r'name="pk_csrf" value="([^"]+)"', client.get("/").text)
    assert pk_csrf is not None
    for path, field, value in (
        ("/_kit/sidebar", "sidebar", "collapsed"),
        ("/_kit/appearance", "appearance", "dark"),
    ):
        r = client.post(path, data={"pk_csrf": pk_csrf.group(1), field: value})
        assert r.status_code == 303, path  # noqa: PLR2004
        set_cookies += r.headers.get_list("set-cookie")
    names = {c.partition("=")[0] for c in set_cookies}
    assert {"pk_ui", "pk_sidebar"} <= names and len(names) >= 4  # noqa: PLR2004
    assert cookie_problems(set_cookies) == []
