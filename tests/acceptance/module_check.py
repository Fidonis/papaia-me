"""Conformance program for a module API of the personal-area contract (ME-19-A1).

It runs against a running module API with the tokens of one test person and
ends with passed or failed. It reads every declared group and checks each
operation in its contract form: the write itself, the refusal of a stale
version (412) and of a missing one (428), the field error (422) and, where the
contract asks for it, the fresh sign-in (403 `step_up_required`). A
declaration of version 2 holds every answer to the kit's schema
(`me-contract.v2.schema.json`); version 1 to the shapes the area reads.

The program changes nothing beyond what a person could: the write case saves
the values the module answered, refused writes must leave the group as it was
(the write with the first version only succeeds if they did). It never sends a
value of its own except an unknown key, and its messages name methods, paths,
statuses and codes, never a token or a value.

    PAPAIA_ME_TOKEN=<token, sign-in under 300 s> \\
    PAPAIA_ME_STALE_TOKEN=<token of the same person, sign-in older than 300 s> \\
    uv run --locked python tests/acceptance/module_check.py \\
        --url https://flow-api:8444/api/v1/me/settings \\
        --declaration papaia-app.yaml [--ca-file ca.pem] [--junit result.xml]

Exit code 0: passed, 1: failed, 2: wrong call.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import sys
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if __package__ in (None, ""):  # run as a file: the repository's import roots
    _ROOT = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(_ROOT / "src"), str(_ROOT / "tests")]

import httpx
import yaml
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from papaia_kit import data_classes
from papaia_kit.conformance.result import Case, SuiteResult, case, junit_xml
from papaia_kit.correlation import CORRELATION_HEADER, new_correlation_id

from app.core.modules import contract_code
from app.core.registry import V2_SCHEMA, Declaration, DeclarationError, Group, parse_declaration

SUITE = "me-module"
TOKEN_ENV = "PAPAIA_ME_TOKEN"
STALE_TOKEN_ENV = "PAPAIA_ME_STALE_TOKEN"
# A version no module hands out, and a key no declaration may hold (keys have no `-`
# in a declaration, but this one must also pass the key grammar to reach the check).
STALE_ETAG = '"papaia-conformance-stale"'
UNKNOWN_KEY = "papaia_conformance_unknown"
MAX_BODY = 256 * 1024
TIME_LIMIT = 2.0
ITEM_OPERATIONS = ("update", "delete", "end", "renew")
MAX_DECLARATION = 1024 * 1024


@dataclass(frozen=True)
class ModuleTarget:
    """What the program needs: the module API, its declaration and one test person."""

    url: str
    declaration: Declaration
    token: str
    stale_token: str
    timeout: float = TIME_LIMIT


@dataclass
class Answer:
    status: int
    headers: httpx.Headers
    body: Any
    problems: list[str] = field(default_factory=list)

    @property
    def obj(self) -> dict[str, Any]:
        return self.body if isinstance(self.body, dict) else {}


@functools.cache
def _v2_validator(name: str) -> Any:
    defs = json.loads(V2_SCHEMA.read_text(encoding="utf-8"))["$defs"]
    return Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": defs})


def v2_problems(name: str, body: Any, where: str) -> list[str]:
    """Places where `body` leaves `$defs/<name>` of the kit's schema, without values."""
    out = []
    for error in sorted(_v2_validator(name).iter_errors(body), key=lambda e: list(e.path)):
        pointer = "".join(f"/{part}" for part in error.absolute_path) or "/"
        out.append(f"{where}: outside $defs/{name} at {pointer} ({error.validator})")
    return out


def _needs_fresh_export(declaration: Declaration) -> bool:
    """The export needs a fresh sign-in from data class `personal` on (contract)."""
    for g in declaration.groups:
        try:
            if data_classes.compare(g.data_class, "personal") >= 0:
                return True
        except data_classes.UnknownDataClassError:
            continue
    return False


class _Run:
    def __init__(self, client: httpx.Client, target: ModuleTarget) -> None:
        self.client = client
        self.target = target
        self.decl = target.declaration
        self.v2 = self.decl.api >= 2  # noqa: PLR2004 - the generation of the kit's schema
        parts = urlsplit(target.url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.base = parts.path.rstrip("/")
        self.cases: list[Case] = []
        self.state: dict[str, Any] = {}

    # -- transport -------------------------------------------------------------------
    def send(
        self,
        method: str,
        path: str,
        *,
        token: str | None,
        if_match: str | None = None,
        body: Any = None,
        export: bool = False,
    ) -> Answer:
        headers = {"Accept": "application/json", CORRELATION_HEADER: new_correlation_id()}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if if_match is not None:
            headers["If-Match"] = if_match
        content = None
        if method != "GET":
            headers["Idempotency-Key"] = str(uuid.uuid4())
            if body is not None:
                headers["Content-Type"] = "application/json"
                content = json.dumps(body).encode()
        where = f"{method} {path}"
        started = time.monotonic()
        try:
            r = self.client.request(
                method,
                self.origin + path,
                headers=headers,
                content=content,
            )
        except httpx.HTTPError as exc:
            return Answer(0, httpx.Headers(), None, [f"{where}: no answer ({type(exc).__name__})"])
        problems = []
        if time.monotonic() - started > self.target.timeout:
            problems.append(f"{where}: slower than {self.target.timeout:g} s")
        if not export and len(r.content) > MAX_BODY:
            problems.append(f"{where}: answer larger than 256 KiB")
        if self.v2 and "no-store" not in r.headers.get("cache-control", ""):
            problems.append(f"{where}: without Cache-Control: no-store")
        parsed: Any = None
        if r.content:
            try:
                parsed = json.loads(r.content)
            except (ValueError, RecursionError):
                problems.append(f"{where}: answer is not JSON")
        return Answer(r.status_code, r.headers, parsed, problems)

    # -- shapes ----------------------------------------------------------------------
    def expect(self, answer: Answer, where: str, status: int, shape: str | None) -> list[str]:
        out = list(answer.problems)
        if answer.status == 0:
            return out
        if answer.status != status:
            code = contract_code(answer.obj)
            return [
                *out,
                f"{where}: answered {answer.status} {code or ''}".rstrip() + f", expected {status}",
            ]
        if not isinstance(answer.body, dict):
            return [*out, f"{where}: answer is not a JSON object"]
        if self.v2 and shape is not None:
            out += v2_problems(shape, answer.body, where)
        return out

    def expect_error(self, answer: Answer, where: str, status: int, code: str) -> list[str]:
        out = self.expect(answer, where, status, "error")
        if answer.status == status and isinstance(answer.body, dict):
            got = contract_code(answer.body)
            if got != code:
                out.append(f"{where}: contract code {got!r}, expected {code!r}")
            if code == "stale" and self.v2 and not isinstance(answer.body.get("etag"), str):
                out.append(f"{where}: stale answer without the current etag")
            if code == "step_up_required":
                max_age = answer.body.get("max_age")
                if (self.v2 or max_age is not None) and not (
                    isinstance(max_age, int) and 0 <= max_age <= 300  # noqa: PLR2004
                ):
                    out.append(f"{where}: step_up_required without max_age of at most 300")
        return out

    def field_error(self, answer: Answer, where: str) -> list[str]:
        out = self.expect_error(answer, where, 422, "invalid")
        if answer.status == 422 and isinstance(answer.body, dict):  # noqa: PLR2004
            errors = answer.body.get("errors")
            listed = errors if isinstance(errors, list) else []
            if not any(
                isinstance(e, dict)
                and e.get("pointer") == f"/{UNKNOWN_KEY}"
                and e.get("code") == "unknown_key"
                for e in listed
            ):
                out.append(f"{where}: no field error unknown_key at /{UNKNOWN_KEY}")
        return out

    def add(self, group: str, name: str, failures: list[str]) -> None:
        self.cases.append(case(SUITE, group, name, failures))

    # -- cases -----------------------------------------------------------------------
    def read(self) -> None:
        where = f"GET {self.base}"
        answer = self.send("GET", self.base, token=self.target.token)
        out = self.expect(answer, where, 200, "read_response")
        body = answer.obj
        if answer.status == 200 and body:  # noqa: PLR2004
            if body.get("contract") != self.decl.api:
                out.append(f"{where}: contract is not {self.decl.api}, as declared")
            groups = body.get("groups")
            if not isinstance(groups, dict):
                out.append(f"{where}: groups is not an object")
                groups = {}
            declared = {g.id: g for g in self.decl.groups}
            for gid, entry in groups.items():
                g = declared.get(gid)
                if g is None:
                    out.append(f"{where}: group {gid!r} is not declared")
                    continue
                need = ("etag", "count") if g.collection else ("etag", "values")
                if not isinstance(entry, dict) or not isinstance(entry.get("etag"), str):
                    out.append(f"{where}: group {gid!r} without etag")
                    continue
                if not g.collection and not isinstance(entry.get("values"), dict):
                    out.append(f"{where}: group {gid!r} without values")
                    continue
                if g.collection and not isinstance(entry.get("count"), int):
                    out.append(f"{where}: collection {gid!r} without count")
                    continue
                if all(k in entry for k in need):
                    self.state[gid] = entry
            missing = [g.id for g in self.decl.groups if g.id not in groups]
            if missing:
                out.append(f"{where}: the test person does not get the groups {missing}")
        self.add("module", "read", out)

    def unauthorized(self) -> None:
        answer = self.send("GET", self.base, token=None)
        self.add(
            "module",
            "unauthorized",
            self.expect_error(answer, f"GET {self.base} without token", 401, "unauthorized"),
        )

    def settings(self, g: Group) -> None:
        path = f"{self.base}/{g.id}"
        entry = self.state.get(g.id)
        if entry is None:
            for name in ("conflict", "precondition", "field-error", "replace"):
                self.add(g.id, name, [f"PUT {path}: the group was not read"])
            return
        etag: str = entry["etag"]
        editable = {f.key for f in g.fields if f.editable}
        values = {k: v for k, v in entry["values"].items() if k in editable}
        token = self.target.token

        stale = self.send("PUT", path, token=token, if_match=STALE_ETAG, body=values)
        self.add(
            g.id, "conflict", self.expect_error(stale, f"PUT {path} (old version)", 412, "stale")
        )
        missing = self.send("PUT", path, token=token, body=values)
        self.add(
            g.id,
            "precondition",
            self.expect_error(missing, f"PUT {path} (no If-Match)", 428, "precondition_required"),
        )
        unknown = self.send(
            "PUT", path, token=token, if_match=etag, body={**values, UNKNOWN_KEY: True}
        )
        self.add(g.id, "field-error", self.field_error(unknown, f"PUT {path} (unknown key)"))
        if g.sensitive:
            old = self.send("PUT", path, token=self.target.stale_token, if_match=etag, body=values)
            self.add(
                g.id,
                "fresh-login",
                self.expect_error(old, f"PUT {path} (old sign-in)", 403, "step_up_required"),
            )
        # Last: with the version read first. It only succeeds if every refused write
        # above left the group as it was.
        where = f"PUT {path}"
        saved = self.send("PUT", path, token=token, if_match=etag, body=values)
        out = self.expect(saved, where, 200, "settings_write_result")
        if saved.status == 200 and saved.body is not None:  # noqa: PLR2004
            if not isinstance(saved.obj.get("values"), dict):
                out.append(f"{where}: write result without values")
            if not isinstance(saved.obj.get("etag"), str) and "etag" not in saved.headers:
                out.append(f"{where}: write result without the new etag")
            if self.v2 and "etag" not in saved.headers:
                out.append(f"{where}: without ETag header")
        self.add(g.id, "replace", out)

    def collection(self, g: Group) -> None:
        path = f"{self.base}/{g.id}/items"
        answer = self.send("GET", path, token=self.target.token)
        out = self.expect(answer, f"GET {path}", 200, "items_page")
        items = answer.obj.get("items")
        if answer.status == 200 and not isinstance(items, list):  # noqa: PLR2004
            out.append(f"GET {path}: items is not a list")
        listed = [i for i in (items if isinstance(items, list) else []) if isinstance(i, dict)]
        for index, item in enumerate(listed):
            if not isinstance(item.get("id"), str) or not isinstance(item.get("fields"), dict):
                out.append(f"GET {path}: item {index} without id or fields")
            if item.get("state") not in ("active", "ended", "expired"):
                out.append(f"GET {path}: item {index} with a state outside the contract")
        self.add(g.id, "items", out)

        operations = [o for o in ITEM_OPERATIONS if o in g.operations]
        target = next(
            (
                (i, o)
                for i in listed
                for o in operations
                if i.get("state") == "active"
                and isinstance(i.get("id"), str)
                and o in i.get("operations", operations)
            ),
            None,
        )
        if operations:
            if target is None:
                need = [f"{path}: the test person has no active entry the check can use"]
                self.add(g.id, "conflict", need)
                self.add(g.id, "precondition", need)
            else:
                item, op = target
                item_path = f"{path}/{item['id']}/{op}"
                body: dict[str, Any] | None = None if op == "delete" else {}
                stale = self.send(
                    "POST", item_path, token=self.target.token, if_match=STALE_ETAG, body=body
                )
                self.add(
                    g.id,
                    "conflict",
                    self.expect_error(stale, f"POST {item_path} (old version)", 412, "stale"),
                )
                missing = self.send("POST", item_path, token=self.target.token, body=body)
                self.add(
                    g.id,
                    "precondition",
                    self.expect_error(
                        missing, f"POST {item_path} (no If-Match)", 428, "precondition_required"
                    ),
                )
        if "create" in g.operations:
            unknown = self.send("POST", path, token=self.target.token, body={UNKNOWN_KEY: True})
            self.add(g.id, "field-error", self.field_error(unknown, f"POST {path} (unknown key)"))
            if g.sensitive:
                # The fresh sign-in is checked before the fields: nothing is created.
                old = self.send(
                    "POST", path, token=self.target.stale_token, body={UNKNOWN_KEY: True}
                )
                self.add(
                    g.id,
                    "fresh-login",
                    self.expect_error(old, f"POST {path} (old sign-in)", 403, "step_up_required"),
                )
        if g.delete_all:
            all_path = f"{self.base}/{g.id}/delete_all"
            stale = self.send("POST", all_path, token=self.target.token, if_match=STALE_ETAG)
            self.add(
                g.id,
                "delete-all-conflict",
                self.expect_error(stale, f"POST {all_path} (old version)", 412, "stale"),
            )
            missing = self.send("POST", all_path, token=self.target.token)
            self.add(
                g.id,
                "delete-all-precondition",
                self.expect_error(
                    missing, f"POST {all_path} (no If-Match)", 428, "precondition_required"
                ),
            )

    def data(self) -> None:
        links = self.decl.data
        if links.summary:
            where = f"GET {links.summary}"
            answer = self.send("GET", links.summary, token=self.target.token)
            out = self.expect(answer, where, 200, "summary_response")
            categories = answer.obj.get("categories")
            if answer.status == 200 and not isinstance(categories, list):  # noqa: PLR2004
                out.append(f"{where}: categories is not a list")
            for index, c in enumerate(categories if isinstance(categories, list) else []):
                if not isinstance(c, dict) or not isinstance(c.get("id"), str):
                    out.append(f"{where}: category {index} without id")
                elif not isinstance(c.get("count"), int) or isinstance(c.get("count"), bool):
                    out.append(f"{where}: category {c['id']!r} without count")
                elif links.categories and c["id"] not in {x.id for x in links.categories}:
                    out.append(f"{where}: category {c['id']!r} is not declared")
            self.add("data", "summary", out)
        if links.export:
            where = f"GET {links.export}"
            if _needs_fresh_export(self.decl):
                old = self.send("GET", links.export, token=self.target.stale_token, export=True)
                self.add(
                    "data",
                    "export-fresh-login",
                    self.expect_error(old, f"{where} (old sign-in)", 403, "step_up_required"),
                )
            answer = self.send("GET", links.export, token=self.target.token, export=True)
            self.add("data", "export", self.expect(answer, where, 200, None))


def check_module(client: httpx.Client, target: ModuleTarget) -> SuiteResult:
    """Every case against the module API at `target.url`; never skips a case."""
    started = time.monotonic()
    run = _Run(client, target)
    run.read()
    run.unauthorized()
    for g in target.declaration.groups:
        if g.collection:
            run.collection(g)
        else:
            run.settings(g)
    run.data()
    return SuiteResult(
        SUITE,
        tuple(run.cases),
        time.monotonic() - started,
        (("module", target.declaration.module), ("contract", str(target.declaration.api))),
    )


# -- command line ---------------------------------------------------------------------


def _url(raw: str) -> str:
    parts = urlsplit(raw)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or len(raw) > 2048  # noqa: PLR2004
    ):
        raise argparse.ArgumentTypeError("an http(s) address without credentials or query")
    return raw.rstrip("/")


def _timeout(raw: str) -> float:
    value = float(raw)
    if not 0 < value <= 30:  # noqa: PLR2004
        raise argparse.ArgumentTypeError("between 0 and 30 seconds")
    return value


def parser(description: str) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )


def report(result: SuiteResult, junit: Path | None, out: Callable[[str], None]) -> int:
    for item in result.cases:
        out(f"{'passed' if item.ok else 'failed'}  {item.group}/{item.name}")
        for failure in item.failures:
            out(f"        {failure}")
    if junit is not None:
        junit.write_bytes(junit_xml([result]))
    word = "passed" if result.ok else "failed"
    out(f"{result.name}: {word} ({len(result.failed)} of {len(result.cases)} cases failed)")
    return 0 if result.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    p = parser(__doc__ or "")
    p.add_argument("--url", required=True, type=_url, help="module API with its base path")
    p.add_argument("--declaration", required=True, type=Path, help="personal_settings file")
    p.add_argument("--ca-file", type=Path, help="CA bundle for https (default: system)")
    p.add_argument("--timeout", type=_timeout, default=TIME_LIMIT)
    p.add_argument("--junit", type=Path, help="write JUnit XML here")
    args = p.parse_args(argv)
    token, stale = os.environ.get(TOKEN_ENV, ""), os.environ.get(STALE_TOKEN_ENV, "")
    if not token or not stale:
        print(f"set {TOKEN_ENV} and {STALE_TOKEN_ENV} (tokens of one test person)")
        return 2
    try:
        raw = args.declaration.read_bytes()
        if len(raw) > MAX_DECLARATION:
            raise DeclarationError("declaration larger than 1 MiB")
        declaration = parse_declaration(yaml.safe_load(raw))
    except (OSError, yaml.YAMLError, DeclarationError) as exc:
        print(f"declaration refused: {exc}")
        return 2
    verify: bool | str = str(args.ca_file) if args.ca_file else True
    target = ModuleTarget(args.url, declaration, token, stale, args.timeout)
    # The time limit is the client's; a slower answer also fails its case.
    with httpx.Client(
        verify=verify, follow_redirects=False, trust_env=False, timeout=args.timeout
    ) as client:
        result = check_module(client, target)
    return report(result, args.junit, print)


if __name__ == "__main__":
    sys.exit(main())
