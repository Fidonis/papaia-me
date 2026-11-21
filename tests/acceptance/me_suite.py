"""Acceptance suite of the area in a stack (ME-31-A1, TS-15 rule 2).

It takes only the address of the area and test persons, and drives the area
the way a browser without scripts does (every page works without them,
ME-42-A4): it follows the redirects to the sign-in page of the realm, fills in
the form, and then uses only the links and forms the pages offer. Per person:

- sign in;
- the overview;
- every group the overview links to: read it, and save a settings group with
  the values it shows (a change of the person's values is left to the pages
  that own them);
- the export of all data (with a fresh sign-in when the area asks for one);
- sign out, after which the area asks for a sign-in again.

It ends with passed or failed. Passwords come from the environment, never from
the command line, and no message carries a password, a token or a value.

    PAPAIA_ME_PASSWORD_ANNA=<password> \\
    uv run --locked python tests/acceptance/me_suite.py \\
        --me https://me.papaia.localhost --person anna [--person ben] [--junit result.xml]

Exit code 0: passed, 1: failed, 2: wrong call.
"""

from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

if __package__ in (None, ""):  # run as a file: the repository's import roots
    _ROOT = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(_ROOT / "src"), str(_ROOT / "tests")]

import httpx
from bs4 import BeautifulSoup, Tag
from papaia_kit.conformance.result import Case, SuiteResult, case

from acceptance.module_check import _url, parser, report

SUITE = "me-stack"
PASSWORD_ENV = "PAPAIA_ME_PASSWORD_"
USERNAME = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")
GROUP_LINK = re.compile(r"^/m/[a-z][a-z0-9_-]{0,63}/[a-z][a-z0-9_]{0,63}$")
# Pages and redirects one step may take, including a sign-in at the realm.
MAX_PAGES = 12


@dataclass(frozen=True)
class Person:
    username: str
    password: str = field(repr=False)


def _soup(r: httpx.Response) -> BeautifulSoup:
    kind = r.headers.get("content-type", "")
    return BeautifulSoup(r.text if "html" in kind else "", "html.parser")


Sent = list[tuple[str, str | int | float | bool | None]]


def _form_fields(form: Tag, button: Tag | None) -> Sent:
    """What a browser sends for `form`: named controls that are on, and the button."""
    out: Sent = []
    for control in form.find_all(["input", "select", "textarea"]):
        name = control.get("name")
        if not isinstance(name, str) or control.has_attr("disabled"):
            continue
        if control.name == "select":
            chosen = control.find("option", selected=True) or control.find("option")
            if isinstance(chosen, Tag):
                out.append((name, str(chosen.get("value", chosen.get_text()))))
            continue
        if control.name == "textarea":
            out.append((name, control.get_text()))
            continue
        kind = str(control.get("type", "text")).lower()
        if kind in ("submit", "button", "image", "reset", "file"):
            continue
        if kind in ("checkbox", "radio"):
            if control.has_attr("checked"):
                out.append((name, str(control.get("value", "on"))))
            continue
        out.append((name, str(control.get("value", ""))))
    if button is not None and isinstance(button.get("name"), str):
        out.append((str(button["name"]), str(button.get("value", ""))))
    return out


class Browser:
    """A browser without scripts over an httpx client that keeps the cookies."""

    def __init__(self, client: httpx.Client, me_url: str, timeout: float) -> None:
        self.client = client
        self.me = me_url.rstrip("/")
        self.timeout = timeout

    def _follow(self, r: httpx.Response) -> httpx.Response:
        for _ in range(MAX_PAGES):
            if r.status_code not in (301, 302, 303, 307, 308) or "location" not in r.headers:
                return r
            r = self.client.get(urljoin(str(r.url), r.headers["location"]), timeout=self.timeout)
        return r

    def get(self, path: str) -> httpx.Response:
        return self._follow(self.client.get(self.me + path, timeout=self.timeout))

    def submit(
        self, page: httpx.Response, form: Tag, button: Tag | None = None, **values: str
    ) -> httpx.Response:
        sent: Sent = [(k, v) for k, v in _form_fields(form, button) if k not in values]
        sent += list(values.items())
        action = urljoin(str(page.url), str(form.get("action") or page.url))
        if str(form.get("method", "get")).lower() != "post":
            r = self.client.get(action, params=sent, timeout=self.timeout)
        else:
            r = self.client.post(
                action,
                content=str(httpx.QueryParams(sent)).encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout,
            )
        return self._follow(r)

    def sign_in_if_asked(self, page: httpx.Response, person: Person) -> httpx.Response:
        """Fill in the realm's sign-in form when `page` is one (also for a fresh sign-in)."""
        form = login_form(page)
        if form is None:
            return page
        return self.submit(
            page, form, form.find("button"), username=person.username, password=person.password
        )

    def on_area(self, r: httpx.Response) -> bool:
        return urlsplit(str(r.url)).netloc == urlsplit(self.me).netloc


def login_form(page: httpx.Response) -> Tag | None:
    for form in _soup(page).find_all("form"):
        if form.find("input", attrs={"type": "password"}) is not None:
            return form
    return None


def _form_to(page: httpx.Response, action: str) -> Tag | None:
    for form in _soup(page).find_all("form"):
        if urlsplit(urljoin(str(page.url), str(form.get("action", "")))).path == action:
            return form
    return None


def _status_text(page: httpx.Response) -> str:
    return " ".join(
        t.get_text(" ", strip=True) for t in _soup(page).find_all(None, {"role": "status"})
    ).strip()


class _PersonRun:
    def __init__(self, browser: Browser, person: Person) -> None:
        self.b = browser
        self.person = person
        self.cases: list[Case] = []

    def add(self, name: str, failures: list[str]) -> bool:
        self.cases.append(case(SUITE, self.person.username, name, failures))
        return not failures

    def page_problems(self, r: httpx.Response, path: str) -> list[str]:
        if not self.b.on_area(r):
            return [f"{path}: ended outside the area (status {r.status_code})"]
        if r.status_code != 200:  # noqa: PLR2004
            return [f"{path}: status {r.status_code}"]
        return []

    def sign_in(self) -> httpx.Response | None:
        r = self.b.get("/")
        if login_form(r) is None:
            self.add("sign-in", ["/: no sign-in form of the realm on the way"])
            return None
        r = self.b.sign_in_if_asked(r, self.person)
        out = self.page_problems(r, "sign-in")
        if not out and _form_to(r, "/auth/logout") is None:
            out.append("sign-in: the overview offers no sign-out")
        return r if self.add("sign-in", out) else None

    def groups(self, overview: httpx.Response) -> list[str]:
        links: list[str] = []
        for a in _soup(overview).find_all("a", href=True):
            href = str(a["href"])
            if GROUP_LINK.match(href) and href not in links:
                links.append(href)
        out = self.page_problems(overview, "/")
        if not links:
            out.append("/: the overview links to no group of a module")
        self.add("overview", out)
        return links

    def group(self, path: str) -> None:
        name = path.removeprefix("/m/").replace("/", ".")
        page = self.b.get(path)
        out = self.page_problems(page, path)
        if not out and urlsplit(str(page.url)).path != path:
            out.append(f"{path}: redirected to {urlsplit(str(page.url)).path}")
        if not out and _soup(page).find("h1") is None:
            out.append(f"{path}: page without a heading")
        self.add(f"{name} read", out)
        if out:
            return
        form = _form_to(page, path)
        fieldset = form.find("fieldset") if form is not None else None
        save = form.find("button", attrs={"value": "save"}) if form is not None else None
        if form is None or save is None or (fieldset is not None and fieldset.has_attr("disabled")):
            return  # a collection or a read-only group: nothing to save on this page
        saved = self.b.sign_in_if_asked(self.b.submit(page, form, save), self.person)
        out = self.page_problems(saved, f"{path} save")
        if not out:
            if urlsplit(str(saved.url)).path != path:
                out.append(f"{path} save: ended at {urlsplit(str(saved.url)).path}")
            if _soup(saved).find(id="error-summary") is not None:
                out.append(f"{path} save: the area shows field errors")
            elif not _status_text(saved):
                out.append(f"{path} save: no confirmation shown")
        self.add(f"{name} save", out)

    def export(self) -> None:
        r = self.b.get("/data/export")
        out = self.page_problems(r, "/data/export")
        for _ in range(2):  # once more after a fresh sign-in
            if out:
                break
            form = _form_to(r, "/data/export.zip")
            if form is None:
                break
            r = self.b.sign_in_if_asked(self.b.submit(r, form, form.find("button")), self.person)
            if r.headers.get("content-type", "").startswith("application/zip"):
                break
        if not out:
            kind = r.headers.get("content-type", "")
            if r.status_code != 200 or not kind.startswith("application/zip"):  # noqa: PLR2004
                out.append(f"/data/export.zip: status {r.status_code}, {kind or 'no type'}")
            elif not r.content.startswith(b"PK"):
                out.append("/data/export.zip: not a ZIP archive")
        self.add("export", out)

    def sign_out(self) -> None:
        page = self.b.get("/")
        form = _form_to(page, "/auth/logout")
        if form is None:
            self.add("sign-out", ["/: no sign-out form"])
            return
        r = self.b.submit(page, form, form.find("button"))
        out = self.page_problems(r, "/auth/logout")
        again = self.b.client.get(self.b.me + "/", timeout=self.b.timeout)
        if again.status_code == 200:  # noqa: PLR2004
            out.append("/: still shown after signing out")
        self.add("sign-out", out)


def run_me_suite(
    client: httpx.Client, me_url: str, persons: Sequence[Person], timeout: float = 10.0
) -> SuiteResult:
    """Every step for every person; a person whose sign-in fails stops there."""
    started = time.monotonic()
    cases: list[Case] = []
    for person in persons:
        client.cookies.clear()
        run = _PersonRun(Browser(client, me_url, timeout), person)
        try:
            overview = run.sign_in()
            if overview is not None:
                for path in run.groups(overview):
                    run.group(path)
                run.export()
                run.sign_out()
        except httpx.HTTPError as exc:
            # The area or the realm stopped answering; the person's run ends here.
            run.add("reachable", [f"{me_url}: no answer ({type(exc).__name__})"])
        cases += run.cases
    return SuiteResult(SUITE, tuple(cases), time.monotonic() - started)


def main(argv: Sequence[str] | None = None) -> int:
    p = parser(__doc__ or "")
    p.add_argument("--me", required=True, type=_url, help="address of the area")
    p.add_argument("--person", action="append", required=True, help="user name of a test person")
    p.add_argument("--ca-file", type=Path, help="CA bundle for https (default: system)")
    p.add_argument("--junit", type=Path, help="write JUnit XML here")
    args = p.parse_args(argv)
    persons: list[Person] = []
    for username in args.person:
        env = PASSWORD_ENV + re.sub(r"[^A-Z0-9]", "_", username.upper())
        password = os.environ.get(env, "")
        if not USERNAME.match(username) or not password:
            print(f"set {env} for the test person (user name: letters, digits, . _ @ -)")
            return 2
        persons.append(Person(username, password))
    verify: bool | str = str(args.ca_file) if args.ca_file else True
    with httpx.Client(verify=verify, follow_redirects=False, trust_env=False) as client:
        result = run_me_suite(client, args.me, persons)
    return report(result, args.junit, print)


if __name__ == "__main__":
    sys.exit(main())
