"""Stand-in for the core service `papaia-memory` as the core's `docs/memory.md` describes it.

The person comes from the token's `sub` only, and another person's entry answers like
one that does not exist. Every write needs an `Idempotency-Key`; a repeat with the same
key and body answers the first result, with another body 409. Every change of something
that exists needs `If-Match` (428 without, 412 with an old one). A refused write leaves
its key unused. Topics are recognised by one word each; `[[no-check]]` in a shared text
stands for a model that does not answer.

`log` keeps what the service would write to its audit: operation, person, id, never a
text. `known` is what a model reads, by the same function the preview answers with.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from standins.idp import IdP

BASE = "/api/me"
SHARED = "/api/shared"
AUDIENCE = "papaia-memory"
MODULES = ("chat", "work")
KEY = re.compile(r'"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"')
TOPICS = {
    "health": "krankheit",
    "belief": "kirche",
    "union": "gewerkschaft",
    "origin": "herkunft",
    "sex": "sexualität",
    "crime": "straftat",
    "secret": "kennwort",
    "other_person": "kollege",
    "privilege": "freigabe",
}
SHARED_REFUSED = {"other_person", "secret", "health", "sex", "origin", "crime"}
# Entries and characters the service keeps for the company and for one team.
LIMITS = {"company": (300, 30000), "team": (100, 10000)}
# Marks of emoji the service takes out of a text before it stores it.
DROPPED = dict.fromkeys((0x200C, 0x200D, 0xFE0E, 0xFE0F))
DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "learning": "ask",
    "modules_off": [],
    "contribute": True,
}
AT = "2026-12-20T09:14:03Z"


def new_id() -> str:
    return str(uuid.uuid4())


def clean(text: str) -> str:
    """A text as the service stores it."""
    return unicodedata.normalize("NFC", text.translate(DROPPED)).strip()


@dataclass
class Own:
    text: str
    kind: str = "fact"
    module: str | None = None
    origin: str = "manual"  # manual | said | learned
    state: str = "active"
    at: str = AT
    replaces: str | None = None
    expires: str | None = None
    # A proposal that says the entry it names no longer holds.
    ends: bool = False
    replaced_by: str | None = None
    id: str = field(default_factory=new_id)
    version: int = 1

    @property
    def etag(self) -> str:
        return f'"{self.id}-{self.version}"'

    def item(self, replaced: str | None = None) -> dict[str, Any]:
        kind, by = {
            "manual": ("me", "person"),
            "said": ("conversation", "person"),
            "learned": ("conversation", "assistant"),
        }[self.origin]
        source = {"kind": kind, **({"ref": "c-81"} if kind == "conversation" else {})}
        return {
            "id": self.id,
            "etag": self.etag,
            "state": "active",
            "fields": {
                "text": self.text,
                "kind": self.kind,
                "scope": self.module or "all",
                "origin": {"source": source, "created_at": self.at, "created_by": by},
                **({"expires": self.expires} if self.expires else {}),
                **({"removes" if self.ends else "instead_of": replaced} if replaced else {}),
            },
            "operations": ["update", "delete"],
        }


@dataclass
class SharedEntry:
    team: str | None
    text: str
    kind: str = "rule"
    binding: bool = False
    data_class: str = "internal"
    # None once her data is erased; what came about by itself has none either.
    author: str | None = "somebody"
    approved_by: str | None = None
    withdrawn: bool = False
    at: str = AT
    expires: str | None = None  # of an entry that came about by itself
    id: str = field(default_factory=new_id)
    version: int = 1

    @property
    def etag(self) -> str:
        return f'"{self.id}-{self.version}"'

    def shown(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "etag": self.etag,
            "version": self.version,
            "text": self.text,
            "kind": self.kind,
            "binding": self.binding,
            "data_class": self.data_class,
            "changed_at": self.at,
            "gathered": self.expires is not None,
            "expires": self.expires,
        }


@dataclass
class Suggested:
    team: str | None
    sub: str
    text: str
    kind: str = "rule"
    source: str = "member"
    binding: bool = False
    data_class: str = "internal"
    entry_id: str | None = None
    base_version: int | None = None
    withdraws: bool = False
    # Somebody said otherwise, or an entry does.
    contested: bool = False
    at: str = AT
    id: str = field(default_factory=new_id)

    def shown(self, me: str) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "from": self.sub or None,
            "mine": self.sub == me,
            "text": self.text,
            "kind": self.kind,
            "binding": self.binding,
            "data_class": self.data_class,
            "entry_id": self.entry_id,
            "contested": self.contested,
            "withdraws": self.withdraws,
            "created_at": self.at,
        }


@dataclass(frozen=True)
class Team:
    id: str
    name: str
    path: str

    @property
    def depth(self) -> int:
        return self.path.count("/")


class Refused(Exception):  # noqa: N818 - an answer, not a failure of the test
    def __init__(self, status: int, code: str, **more: Any) -> None:
        super().__init__(code)
        self.status, self.code, self.more = status, code, more


@dataclass
class PlatformMemory:
    idp: IdP
    own: dict[str, list[Own]] = field(default_factory=dict)
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    teams: list[Team] = field(default_factory=list)
    members: dict[str, list[str]] = field(default_factory=dict)
    editors: dict[str, set[str]] = field(default_factory=dict)
    # Every version of every shared entry, oldest first.
    versions: list[SharedEntry] = field(default_factory=list)
    suggestions: list[Suggested] = field(default_factory=list)
    company: bool = True
    personal: bool = True
    learning: bool = True
    four_eyes: bool = False
    # How knowledge comes about by itself, and what waits of each person.
    gather: dict[str, str] = field(default_factory=lambda: {"company": "off", "team": "off"})
    contributions: dict[str, list[Own]] = field(default_factory=dict)
    # Characters all teams of a person may take in one request.
    team_room: int = 10000
    max_entries: int = 100
    max_chars: int = 10000
    # Open suggestions of one person and of one scope, each counted by source.
    max_suggestions: int = 20
    max_scope_suggestions: int = 200
    step_up_window: int = 300
    answered: dict[tuple[str, str], tuple[str, bytes, int, Any]] = field(default_factory=dict)
    seen: list[tuple[str, str, str, dict[str, str], bytes]] = field(default_factory=list)
    log: list[dict[str, str]] = field(default_factory=list)

    # -- the store -----------------------------------------------------------------------
    def entries(self, sub: str, state: str = "active") -> list[Own]:
        return [e for e in self.own.get(sub, []) if e.state == state]

    def texts(self, sub: str) -> list[str]:
        return [e.text for e in self.entries(sub)]

    def writes(self) -> list[tuple[str, str, str, dict[str, str], bytes]]:
        return [s for s in self.seen if s[0] != "GET"]

    def current(self, team: str | None = None) -> list[SharedEntry]:
        last: dict[str, SharedEntry] = {}
        for v in self.versions:
            last[v.id] = v
        rows = [v for v in last.values() if v.team == team and not v.withdrawn]
        return sorted(rows, key=lambda e: (not e.binding, e.kind != "rule"))

    def my_teams(self, sub: str) -> list[Team]:
        mine = {t.id: t for t in self.teams if t.id in self.members.get(sub, [])}
        paths = [t.path for t in mine.values()]
        above = [t for t in self.teams if any(p.startswith(t.path + "/") for p in paths)]
        found = {t.id: t for t in [*above, *mine.values()]}
        return sorted(found.values(), key=lambda t: (t.depth, t.path))

    def editable(self, sub: str) -> list[Team]:
        mine = {t.id for t in self.my_teams(sub)}
        named = [t for t in self.teams if sub in self.editors.get(t.id, set()) and t.id in mine]
        return [
            t
            for t in self.teams
            if any(t.id == n.id or t.path.startswith(n.path + "/") for n in named)
        ]

    def known(self, sub: str, module: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """What a model reads in `module`, in its order, and what found no room."""
        rows: list[tuple[tuple[int, int, int], dict[str, Any], int]] = []

        def add(e: SharedEntry | Own, level: str, binding: bool, team: Team | None) -> None:
            rank = 0 if e.kind == "rule" else 1
            depth = team.depth if team else 0
            place = {"module": 1, "person": 2, "team": 3, "company": 4}[level]
            key = (0, depth, rank) if binding else (place, -depth, rank)
            line = {
                "text": e.text,
                "kind": e.kind,
                "level": level,
                "binding": binding,
                "team": team.name if team else None,
            }
            rows.append((key, line, depth))

        for e in self.current(None) if self.company else []:
            if e.data_class != "confidential":
                add(e, "company", e.binding, None)
        for t in self.my_teams(sub):
            for e in self.current(t.id):
                if e.data_class != "confidential":
                    add(e, "team", e.binding, t)
        settings = self.settings.get(sub, DEFAULTS)
        if self.personal and settings["enabled"] and module not in settings["modules_off"]:
            for o in self.entries(sub):
                if o.module in (None, module):
                    add(o, "module" if o.module else "person", False, None)
        room, full, left = self.team_room, False, []
        teams = [r for r in rows if r[1]["level"] == "team"]
        first = sorted(teams, key=lambda r: (not r[1]["binding"], -r[2], r[1]["kind"] != "rule"))
        for row in first:
            full = full or len(row[1]["text"]) > room
            if full:
                left.append(row)
            else:
                room -= len(row[1]["text"])
        kept = sorted((r for r in rows if r not in left), key=lambda r: r[0])
        return [r[1] for r in kept], [r[1] for r in left]

    # -- the rules ---------------------------------------------------------------------------
    @staticmethod
    def _errors(*errors: tuple[str, str]) -> Refused:
        return Refused(422, "invalid", errors=[{"pointer": p, "code": c} for p, c in errors])

    def _fields(self, body: Any, known: tuple[str, ...], *, partial: bool) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise Refused(400, "malformed_request")
        errors = [
            (f"/{name}", "read_only")
            if name in ("origin", "expires", "instead_of", "removes")
            else ("", "unknown_key")
            for name in body
            if name not in known
        ]
        text = body.get("text")
        if "text" in body or not partial:
            if not isinstance(text, str):
                errors.append(("/text", "required" if text is None else "wrong_type"))
            elif not text.strip():
                errors.append(("/text", "required"))
            elif len(text.strip()) > 500:
                errors.append(("/text", "too_long"))
        if body.get("kind", "rule") not in ("rule", "fact"):
            errors.append(("/kind", "not_an_option"))
        if body.get("scope", "all") not in ("all", *MODULES):
            errors.append(("/scope", "not_an_option"))
        if not isinstance(body.get("binding", False), bool):
            errors.append(("/binding", "wrong_type"))
        if body.get("data_class", "internal") not in ("public", "internal", "confidential"):
            errors.append(("/data_class", "not_an_option"))
        if errors:
            raise self._errors(*errors)
        return {**body, **({"text": clean(text)} if isinstance(text, str) else {})}

    @staticmethod
    def _judge(text: str, refused: set[str]) -> None:
        for topic, word in TOPICS.items():
            if word in text.lower() and topic in refused:
                errors = [{"pointer": "/text", "code": "not_allowed"}]
                raise Refused(422, "invalid", module_code=f"memory.topic.{topic}", errors=errors)

    @staticmethod
    def _storable(text: str) -> None:
        hidden = any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in text)
        if hidden or text.lower().startswith(("(team", "(person", "(organisation")):
            raise Refused(422, "invalid", errors=[{"pointer": "/text", "code": "pattern_mismatch"}])

    @staticmethod
    def _full() -> Refused:
        errors = [{"pointer": "", "code": "not_allowed"}]
        return Refused(422, "invalid", module_code="memory.full", errors=errors)

    def _room(self, sub: str, text: str, *, without: str = "") -> None:
        rest = [e for e in self.entries(sub) if e.id != without]
        if len(rest) >= self.max_entries or sum(len(e.text) for e in rest) + len(text) > (
            self.max_chars
        ):
            raise self._full()

    @staticmethod
    def _match(sent: str | None, etag: str) -> None:
        if sent is None:
            raise Refused(428, "precondition_required")
        if sent != etag:
            raise Refused(412, "stale", etag=etag)

    @staticmethod
    def _tag(raw: object) -> str:
        return f'"{hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:32]}"'

    def _with_history(self, sub: str, item_id: str) -> None:
        """Deletes an entry with its older versions and what says that it ended."""
        rows, gone = self.own.get(sub, []), {item_id}
        while more := {
            e.id
            for e in rows
            if e.id not in gone and (e.replaced_by in gone or (e.ends and e.replaces in gone))
        }:
            gone |= more
        self.own[sub] = [e for e in rows if e.id not in gone]

    def _list_tag(self, sub: str, state: str) -> str:
        return self._tag([state, *sorted(e.etag for e in self.entries(sub, state))])

    def _fresh(self, claims: dict[str, Any]) -> None:
        if time.time() - int(claims.get("auth_time") or 0) > self.step_up_window:
            raise Refused(403, "step_up_required", max_age=300)

    # -- the routes ------------------------------------------------------------------------------
    def answer(  # noqa: C901, PLR0915, PLR0917 - the table of docs/memory.md in one place
        self,
        method: str,
        path: str,
        query: dict[str, str],
        body: Any,
        claims: dict[str, Any],
        etag: str | None,
    ) -> tuple[int, dict[str, Any]]:
        sub = str(claims["sub"])
        states = {"memory": "active", "proposals": "proposed"}

        def match(verb: str, pattern: str) -> tuple[str, ...] | None:
            found = re.fullmatch(pattern, path) if method == verb else None
            return (found.groups() or ("",)) if found else None

        def note(action: str, what: str = "") -> str:
            self.log.append({"action": action, "sub": sub, "id": what})
            return new_id()

        if match("GET", BASE):
            values = self.settings.get(sub, DEFAULTS)
            groups = {
                group: {"etag": self._list_tag(sub, state), "count": len(self.entries(sub, state))}
                for group, state in states.items()
            }
            learning = {"etag": self._tag(values), "values": values}
            waiting = self.contributions.get(sub, [])
            groups["contributions"] = {
                "etag": self._tag(sorted(e.etag for e in waiting)),
                "count": len(waiting),
            }
            return 200, {
                "contract": 2,
                "module": "papaia-memory",
                "groups": {"learning": learning, **groups},
            }
        if match("GET", f"{BASE}/preview"):
            if query.get("module") not in MODULES:
                raise self._errors(("/module", "not_an_option"))
            entries, left = self.known(sub, query["module"])
            return 200, {"entries": entries, "left_out": left}
        if match("GET", f"{BASE}/data/summary"):
            row = {
                "id": "memory",
                "title": {"de": "Gedächtnis", "en": "Memory"},
                "count": len(self.own.get(sub, [])) + len(self.contributions.get(sub, [])),
                "data_class": "personal",
                "purpose": {"de": "Damit Antworten passen.", "en": "So that answers fit."},
                "retention": {"de": "Bis Sie löschen.", "en": "Until you delete."},
            }
            return 200, {"contract": 2, "categories": [row]}
        if match("GET", f"{BASE}/data/export"):
            self._fresh(claims)
            return 200, {
                "format": "papaia.memory-export/1",
                "entries": [{**e.item(), "operations": []} for e in self.own.get(sub, [])],
                "settings": self.settings.get(sub, DEFAULTS),
                "suggestions": [
                    {"team": s.team, "kind": s.kind, "text": s.text, "created_at": s.at}
                    for s in self.suggestions
                    if s.sub == sub
                ],
                "editor_of": sorted(t for t, who in self.editors.items() if sub in who),
                "written": [
                    {
                        "entry_id": v.id,
                        "version": v.version,
                        "team": v.team,
                        "text": v.text,
                        "created_at": v.at,
                    }
                    for v in self.versions
                    if sub in (v.author, v.approved_by)
                ],
                "contributions": [
                    {"kind": e.kind, "text": e.text, "teams": [], "created_at": e.at}
                    for e in self.contributions.get(sub, [])
                ],
            }
        if match("POST", f"{BASE}/data/memory/erase"):
            self._fresh(claims)
            # Her switches stay, so nothing she switched off comes back on.
            n = len(self.own.pop(sub, []))
            self.suggestions = [s for s in self.suggestions if s.sub != sub]
            self.contributions.pop(sub, None)
            done = note("erase")
            return 200, {
                "receipt_id": done,
                "operation_id": done,
                "mode": "self",
                "state": "done",
                "deleted": n,
            }
        if match("PUT", f"{BASE}/learning"):
            if not isinstance(body, dict) or set(body) != set(DEFAULTS):
                raise self._errors(("", "unknown_key"))
            if body["learning"] not in ("off", "ask", "silent"):
                raise self._errors(("/learning", "not_an_option"))
            self._match(etag, self._tag(self.settings.get(sub, DEFAULTS)))
            self.settings[sub] = {**body, "modules_off": sorted(body["modules_off"])}
            values = self.settings[sub]
            if not (body["contribute"] and body["enabled"]) or body["learning"] == "off":
                self.contributions.pop(sub, None)
            return 200, {
                "etag": self._tag(values),
                "values": values,
                "operation_id": note("settings"),
            }
        if match("GET", f"{BASE}/contributions/items"):
            items = [
                {
                    "id": e.id,
                    "etag": e.etag,
                    "state": "active",
                    "fields": {"text": e.text, "expires": e.expires},
                    "operations": ["delete"],
                }
                for e in self.contributions.get(sub, [])
            ]
            return 200, {"etag": '"n-1"', "items": items, "next_page_token": None}
        if found := match("POST", f"{BASE}/contributions/items/([0-9a-f-]{{36}})/delete"):
            mine = self.contributions.get(sub, [])
            old = next((e for e in mine if e.id == found[0]), None)
            if old is None:
                raise Refused(404, "unknown_item")
            self._match(etag, old.etag)
            mine.remove(old)
            done = note("contribution_delete", old.id)
            return 200, {"operation_id": done, "receipt_id": done, "deleted": 1}
        if found := match("GET", f"{BASE}/(memory|proposals)/items"):
            limit, offset = int(query.get("limit", "20")), int(query.get("page_token", "0"))
            if not 1 <= limit <= 100 or len(query.get("q", "")) > 64:
                raise Refused(400, "malformed_request")
            state = states[found[0]]
            rows = [
                e
                for e in reversed(self.entries(sub, state))
                if query.get("q", "").lower() in e.text.lower()
            ]
            more = str(offset + limit) if len(rows) > offset + limit else None
            return 200, {
                "etag": self._list_tag(sub, state),
                "items": [
                    e.item(next((o.text for o in self.own[sub] if o.id == e.replaces), None))
                    for e in rows[offset : offset + limit]
                ],
                "next_page_token": more,
            }
        if match("POST", f"{BASE}/memory/items"):
            self._writable()
            values = self._fields(body, ("text", "kind", "scope"), partial=False)
            self._judge(values["text"], set(TOPICS))
            self._storable(values["text"])
            self._room(sub, values["text"])
            scope = values.get("scope", "all")
            new = Own(values["text"], values.get("kind", "fact"), None if scope == "all" else scope)
            new.at = now()
            self.own.setdefault(sub, []).append(new)
            return 201, {"operation_id": note("create", new.id), "item": new.item()}
        if found := match("POST", f"{BASE}/(memory|proposals)/items/([0-9a-f-]{{36}})/update"):
            self._writable()
            values = self._fields(body, ("text", "kind", "scope"), partial=True)
            if "text" in values:
                self._judge(values["text"], set(TOPICS))
                self._storable(values["text"])
            old = self._item(sub, found[1], states[found[0]])
            self._match(etag, old.etag)
            text = values.get("text", old.text)
            if old.ends and text == old.text:
                # Saved as it is, it deletes what it names, with its history.
                shown = old.item()
                for ended in (old.replaces, old.id):
                    if ended:
                        self._with_history(sub, ended)
                return 200, {"operation_id": note("confirm", old.id), "item": shown}
            self._room(sub, text, without=old.replaces or old.id)
            if old.state == "active" and text != old.text:
                self.own[sub] = [e for e in self.own[sub] if not (e.ends and e.replaces == old.id)]
            replaced = next((e for e in self.own[sub] if e.id == old.replaces), None)
            if replaced is not None:
                replaced.state, replaced.replaced_by = "replaced", old.id
            old.text, old.kind = text, values.get("kind", old.kind)
            if "scope" in values:
                old.module = None if values["scope"] == "all" else values["scope"]
            old.state, old.replaces, old.version = "active", None, old.version + 1
            old.expires, old.ends = None, False
            return 200, {"operation_id": note("update", old.id), "item": old.item()}
        if found := match("POST", f"{BASE}/(memory|proposals)/items/([0-9a-f-]{{36}})/delete"):
            old = self._item(sub, found[1], states[found[0]])
            self._match(etag, old.etag)
            self._with_history(sub, old.id)
            done = note("delete", old.id)
            return 200, {"operation_id": done, "receipt_id": done, "deleted": 1}
        if found := match("POST", f"{BASE}/(memory|proposals)/delete_all"):
            self._fresh(claims)
            state = states[found[0]]
            self._match(etag, self._list_tag(sub, state))
            both = (state, "replaced") if state == "active" else (state,)
            gone = [
                e
                for e in self.own.get(sub, [])
                if e.state in both or (e.ends and state == "active")
            ]
            self.own[sub] = [e for e in self.own.get(sub, []) if e not in gone]
            done = note("delete_all")
            return 200, {"operation_id": done, "receipt_id": done, "deleted": len(gone)}
        return self._shared(sub, match, note, body, etag)

    def _writable(self) -> None:
        if not self.personal:
            raise Refused(403, "forbidden")

    def _item(self, sub: str, item_id: str, state: str) -> Own:
        found = next((e for e in self.entries(sub, state) if e.id == item_id), None)
        if found is None:
            raise Refused(404, "unknown_item")
        return found

    def _shared(  # noqa: PLR0915
        self, sub: str, match: Any, note: Any, body: Any, etag: str | None
    ) -> tuple[int, dict[str, Any]]:
        mine, editable = self.my_teams(sub), self.editable(sub)
        ids = {t.id for t in editable}
        full = ("text", "kind", "binding", "data_class")

        def team(t: Team) -> dict[str, Any]:
            return {"id": t.id, "name": t.name, "path": t.path}

        if match("GET", f"{SHARED}/mine"):
            return 200, {
                "installation": {
                    "personal": self.personal,
                    "learning": self.learning,
                    "gather": self.gather,
                },
                "company": {
                    "on": self.company,
                    "entries": [e.shown() for e in self.current(None)] if self.company else [],
                },
                "teams": [
                    {
                        **team(t),
                        "depth": t.depth,
                        "can_edit": t.id in ids,
                        "entries": [e.shown() for e in self.current(t.id)],
                    }
                    for t in mine
                ],
                "also_editable": [team(t) for t in editable if t not in mine],
                "suggestions": [
                    {**s.shown(sub), "scope": s.team or "company"}
                    for s in self.suggestions
                    if s.sub == sub
                ],
            }
        if found := match("POST", f"{SHARED}/scopes/([A-Za-z0-9-]+)/suggest"):
            target = None if found[0] == "company" else found[0]
            allowed = self.company if target is None else target in {t.id for t in mine}
            if not allowed:
                raise Refused(404, "unknown_group")
            values = self._fields(body, ("text", "kind"), partial=False)
            self._judge_shared(values["text"])
            self._suggestion_room(sub, target, "member")
            idea = Suggested(target, sub, values["text"], values.get("kind", "rule"))
            self.suggestions.append(idea)
            return 201, {"operation_id": note("suggest", idea.id), "id": idea.id}
        if found := match("POST", f"{SHARED}/suggestions/([0-9a-f-]{{36}})/withdraw"):
            idea = self._waiting(found[0], lambda s: s.sub == sub)
            self.suggestions.remove(idea)
            return 200, {"operation_id": note("suggest_withdraw", idea.id), "deleted": 1}
        if match("GET", f"{SHARED}/scopes"):
            return 200, {
                "four_eyes": self.four_eyes,
                "company": {"on": self.company, "can_edit": False, "waiting": 0},
                "teams": [{**team(t), "depth": t.depth, "waiting": 0} for t in editable],
            }
        found = match("GET", f"{SHARED}/scopes/([A-Za-z0-9-]+)(.*)") or match(
            "POST", f"{SHARED}/scopes/([A-Za-z0-9-]+)(.*)"
        )
        if not found:
            raise Refused(404, "unknown_operation")
        scope, rest = found
        if scope not in ids:
            raise Refused(404, "unknown_group")
        if rest == "" and match("GET", ".*"):
            rows = self.current(scope)
            return 200, {
                "scope": scope,
                "four_eyes": self.four_eyes,
                "entries": [e.shown() for e in rows],
                "suggestions": [
                    {**s.shown(sub), "stale": self._stale(s)}
                    for s in self.suggestions
                    if s.team == scope
                ],
                "characters": sum(len(e.text) for e in rows),
                "limits": dict(zip(("entries", "characters"), self._limits(scope), strict=True)),
            }
        if step := re.fullmatch(r"/entries/([0-9a-f-]{36})/history", rest):
            rows = [v for v in reversed(self.versions) if v.id == step[1] and v.team == scope]
            if not rows:
                raise Refused(404, "unknown_item")
            return 200, {
                "versions": [
                    {
                        **v.shown(),
                        "withdrawn": v.withdrawn,
                        "author": None if v.expires is not None else v.author,
                        "approved_by": v.approved_by,
                    }
                    for v in rows
                ]
            }
        if rest == "/entries":
            values = {
                "kind": "rule",
                "binding": False,
                "data_class": "internal",
                **self._fields(body, full, partial=False),
            }
            self._consistent(values)
            self._judge_shared(values["text"])
            return 201, self._write(sub, scope, values, None, note)
        if step := re.fullmatch(r"/entries/([0-9a-f-]{36})/(update|withdraw)", rest):
            changed = self._fields(body or {}, full, partial=True) if step[2] == "update" else {}
            if "text" in changed:
                self._judge_shared(changed["text"])
            old = next((e for e in self.current(scope) if e.id == step[1]), None)
            if old is None:
                raise Refused(404, "unknown_item")
            self._match(etag, old.etag)
            values = {k: getattr(old, k) for k in full} | changed
            self._consistent(values)
            return 200, self._write(sub, scope, values, old, note, step[2] == "withdraw")
        if step := re.fullmatch(r"/suggestions/([0-9a-f-]{36})/(accept|reject)", rest):
            waiting = self._waiting(step[1], lambda s: s.team == scope)
            if step[2] == "reject":
                self.suggestions.remove(waiting)
                return 200, {"operation_id": note("shared_reject", waiting.id), "deleted": 1}
            changed = self._fields(body or {}, full, partial=True)
            if "text" in changed:
                self._judge_shared(changed["text"])
            values = {k: getattr(waiting, k) for k in full} | changed
            if waiting.source in ("member", "gathered"):
                self._consistent(values)
                answer = self._write(sub, scope, values, None, note)
                self.suggestions.remove(waiting)
                return 200, answer
            if waiting.sub == sub:
                raise Refused(403, "forbidden", module_code="memory.second_person")
            if changed:
                raise Refused(422, "invalid", errors=[{"pointer": "", "code": "read_only"}])
            new = self._version(scope, values, waiting.entry_id, waiting.base_version or 0)
            new.withdrawn, new.author, new.approved_by = waiting.withdraws, waiting.sub, sub
            self.suggestions.remove(waiting)
            self.versions.append(new)
            return 200, {
                "operation_id": note("shared_approve", new.id),
                "pending": False,
                "id": new.id,
                "entry": None if new.withdrawn else new.shown(),
            }
        raise Refused(404, "unknown_operation")

    def _stale(self, s: Suggested) -> bool:
        now_there = next((e for e in self.current(s.team) if e.id == s.entry_id), None)
        return s.entry_id is not None and (now_there is None or now_there.version != s.base_version)

    @staticmethod
    def _limits(scope: str | None) -> tuple[int, int]:
        return LIMITS["company" if scope == "company" else "team"]

    def _suggestion_room(self, sub: str, team: str | None, source: str) -> None:
        same = [s for s in self.suggestions if s.source == source]
        if len([s for s in same if s.sub == sub]) >= self.max_suggestions or (
            len([s for s in same if s.team == team]) >= self.max_scope_suggestions
        ):
            raise self._full()

    def _judge_shared(self, text: str) -> None:
        if "[[no-check]]" in text:
            raise Refused(503, "maintenance", module_code="memory.check_unavailable")
        self._judge(text, SHARED_REFUSED)
        self._storable(text)

    def _consistent(self, values: dict[str, Any]) -> None:
        if values["binding"] and values["kind"] != "rule":
            raise self._errors(("/binding", "not_allowed"))

    def _waiting(self, item_id: str, fits: Any) -> Suggested:
        found = next((s for s in self.suggestions if s.id == item_id and fits(s)), None)
        if found is None:
            raise Refused(404, "unknown_item")
        return found

    def _version(
        self, scope: str, values: dict[str, Any], entry: str | None, base: int
    ) -> SharedEntry:
        now_there = next((e for e in self.current(scope) if e.id == entry), None)
        if entry is not None and (now_there is None or now_there.version != base):
            raise Refused(412, "stale")
        new = SharedEntry(scope, **values)
        if entry is not None:
            new.id, new.version = entry, base + 1
        new.at = now()
        return new

    def _write(  # noqa: PLR0913, PLR0917
        self,
        sub: str,
        scope: str,
        values: dict[str, Any],
        old: SharedEntry | None,
        note: Any,
        withdraw: bool = False,
    ) -> dict[str, Any]:
        if self.four_eyes:
            self._suggestion_room(sub, scope, "change")
            change = Suggested(
                scope,
                sub,
                source="change",
                entry_id=old.id if old else None,
                base_version=old.version if old else None,
                withdraws=withdraw,
                **values,
            )
            self.suggestions.append(change)
            return {"operation_id": note("request", change.id), "pending": True, "id": change.id}
        rest = [e for e in self.current(scope) if old is None or e.id != old.id]
        most, characters = self._limits(scope)
        if not withdraw and (
            len(rest) >= most or sum(len(e.text) for e in rest) + len(values["text"]) > characters
        ):
            raise self._full()
        new = self._version(scope, values, old.id if old else None, old.version if old else 0)
        new.author, new.withdrawn = sub, withdraw
        self.versions.append(new)
        return {
            "operation_id": note("shared_write", new.id),
            "pending": False,
            "id": new.id,
            "entry": None if withdraw else new.shown(),
        }

    # -- HTTP -------------------------------------------------------------------------------------
    def app(self) -> FastAPI:
        app = FastAPI()

        @app.api_route("/{path:path}", methods=["GET", "POST", "PUT"])
        async def handle(path: str, request: Request) -> Response:
            raw = await request.body()
            headers = {k: v for k, v in request.headers.items() if k != "authorization"}
            target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            auth = request.headers.get("authorization", "")
            sub = ""
            try:
                try:
                    claims = self.idp.decode(auth.removeprefix("Bearer "), AUDIENCE)
                except jwt.PyJWTError:
                    raise Refused(401, "unauthorized") from None
                sub = str(claims["sub"])
                self.seen.append((request.method, target, sub, headers, raw))
                status, body = self._once(request, sub, claims, raw)
            except Refused as refused:
                status = refused.status
                body = {
                    "status": status,
                    "code": refused.code,
                    "correlation_id": headers.get("x-papaia-correlation-id", ""),
                    **refused.more,
                }
            kind = "application/problem+json" if status >= 400 else "application/json"
            store = {"Cache-Control": "no-store"}
            return JSONResponse(body, status, headers=store, media_type=kind)

        return app

    def _once(
        self, request: Request, sub: str, claims: dict[str, Any], raw: bytes
    ) -> tuple[int, dict[str, Any]]:
        path, query = request.url.path, dict(request.query_params)
        parsed = json.loads(raw) if raw else None
        etag = request.headers.get("if-match")
        if request.method == "GET":
            return self.answer("GET", path, query, None, claims, etag)
        key = KEY.fullmatch(request.headers.get("idempotency-key", ""))
        if key is None:
            raise Refused(400, "malformed_request")
        route, known = f"{request.method} {path}", (sub, key[1])
        if known in self.answered:
            first, body, status, answer = self.answered[known]
            if first != route or body != raw:
                raise Refused(409, "conflict")
            return status, self._again(sub, path, answer)
        status, answer = self.answer(request.method, path, query, parsed, claims, etag)
        self.answered[known] = (route, raw, status, answer)
        return status, answer

    def _again(self, sub: str, path: str, answer: dict[str, Any]) -> dict[str, Any]:
        """A repeat finds what the first request did: an entry of the person as it stands
        now, or 409 once it is gone; of a shared write only its id, without `pending`."""
        if "item" in answer:
            item_id = answer["item"]["id"]
            row = next((e for e in self.own.get(sub, []) if e.id == item_id), None)
            if row is None:
                raise Refused(409, "conflict")
            return {"operation_id": answer["operation_id"], "item": row.item()}
        if path.startswith(SHARED) and "pending" in answer:
            return {"operation_id": answer["operation_id"], "repeated": True, "id": answer["id"]}
        return answer


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
