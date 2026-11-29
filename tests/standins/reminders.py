"""Stand-in for the reminders of the assistant behind the module API of contract version 2
(kit `contract/me-contract.md`; the module's side is the assistant's reminders).

It serves the collection `reminders` (role `reminders`): the group answer with
`etag` and `count`, the pages of items with `limit` and `page_token`, `create`,
and the item operations `update`, `end`, `renew` and `delete` with the mapping
of the module: `end` cancels a planned reminder and marks a delivered one as
done, `renew` snoozes a delivered one by an hour and restores a cancelled one.
Like the module it reads the person from the token's `sub` only, answers a
reminder of another person like one that does not exist (404), needs `If-Match`
on every item operation and an `Idempotency-Key` on every write, and refuses a
time in the past or a text with control characters with the contract's field
codes.

`upcoming` is what the module's due service would deliver next, read from the
same store the conversation uses, so a test can show that a change made in the
area is the one the assistant keeps. `journal` holds the module's log lines:
action, person, reminder and correlation id, never a text.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import jwt
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from standins.idp import IdP

BASE = "/api/v2/me"
GROUP = "reminders"
LIMIT_DEFAULT, LIMIT_MAX = 20, 100
TEXT_MAX = 500
AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?")
DAYS = ("mo", "tu", "we", "th", "fr", "sa", "su")
OPERATIONS = {
    "geplant": ["update", "delete", "end"],
    "verschoben": ["update", "delete", "end"],
    "angehalten": ["delete", "end"],
    "faellig": ["delete", "end", "renew"],
    "zugestellt": ["delete", "end", "renew"],
    "abgesagt": ["delete", "renew"],
}
ENDED = {"bestaetigt": "ended", "abgesagt": "ended", "verfallen": "expired"}


@dataclass
class Reminder:
    id: str
    text: str
    # Wall-clock time and zone, as the contract's `datetime` carries them.
    at: str
    tz: str = "Europe/Berlin"
    repeat: dict[str, Any] = field(default_factory=lambda: {"form": "none"})
    status: str = "geplant"
    trigger: str = "zeit"
    delivered_at: str | None = None
    channel: str | None = None
    late: bool = False
    version: int = 1


def due_moment(r: Reminder) -> dt.datetime:
    return dt.datetime.fromisoformat(r.at).replace(tzinfo=ZoneInfo(r.tz))


def wall(moment: dt.datetime, tz: str) -> str:
    return moment.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M")


@dataclass
class RemindersModule:
    idp: IdP
    audience: str
    reminders: dict[str, list[Reminder]] = field(default_factory=dict)
    journal: list[dict[str, str]] = field(default_factory=list)
    seen: list[tuple[str, str, str, dict[str, str], bytes]] = field(default_factory=list)
    answered: dict[tuple[str, str], tuple[int, dict[str, Any]]] = field(default_factory=dict)
    next_id: int = 100

    # -- the store, as the assistant reads it --------------------------------------
    def upcoming(self, sub: str) -> list[tuple[str, str]]:
        """What the due service delivers next for `sub`: text and wall-clock time."""
        return [
            (r.text, r.at)
            for r in self.reminders.get(sub, [])
            if r.status in ("geplant", "verschoben") and r.trigger == "zeit"
        ]

    def writes(self) -> list[tuple[str, str, str, dict[str, str], bytes]]:
        return [s for s in self.seen if s[0] == "POST"]

    @staticmethod
    def _tag(raw: object) -> str:
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:16]
        return f'"{digest}"'

    def item(self, r: Reminder) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "text": r.text,
            "due": {"at": r.at, "tz": r.tz},
            "repeat": r.repeat,
            "status": r.status,
            "trigger": r.trigger,
            "late": r.late,
        }
        if r.delivered_at is not None:
            fields["delivered_at"] = {"at": r.delivered_at, "tz": r.tz}
        if r.channel is not None:
            fields["channel"] = r.channel
        body = {
            "id": r.id,
            "state": ENDED.get(r.status, "active"),
            "fields": fields,
            "operations": OPERATIONS.get(r.status, ["delete"]),
        }
        return {**body, "etag": self._tag([body, r.version])}

    def collection_etag(self, sub: str) -> str:
        return self._tag([self.item(r)["etag"] for r in self.reminders.get(sub, [])])

    # -- checks of the module ----------------------------------------------------------
    @staticmethod
    def check(raw: object, *, create: bool) -> tuple[dict[str, Any], list[dict[str, str]]]:
        if not isinstance(raw, dict):
            return {}, [{"pointer": "", "code": "wrong_type"}]
        errors = [
            {
                "pointer": f"/{k}",
                "code": "read_only"
                if k in ("status", "trigger", "delivered_at", "channel", "late")
                else "unknown_key",
            }
            for k in raw
            if k not in ("text", "due", "repeat")
        ]
        out: dict[str, Any] = {}
        text = raw.get("text")
        if "text" in raw:
            if not isinstance(text, str) or not text.strip():
                errors.append({"pointer": "/text", "code": "required"})
            elif len(text) > TEXT_MAX:
                errors.append({"pointer": "/text", "code": "too_long"})
            elif not all(ch.isprintable() for ch in text):
                errors.append({"pointer": "/text", "code": "not_allowed"})
            else:
                out["text"] = text.strip()
        elif create:
            errors.append({"pointer": "/text", "code": "required"})
        if "due" in raw:
            due = raw["due"]
            if not isinstance(due, dict) or set(due) != {"at", "tz"}:
                errors.append({"pointer": "/due", "code": "wrong_type"})
            else:
                try:
                    zone = ZoneInfo(str(due["tz"]))
                except (ZoneInfoNotFoundError, ValueError):
                    errors.append({"pointer": "/due/tz", "code": "unknown_time_zone"})
                    zone = None
                at = due["at"]
                if zone is not None:
                    moment = None
                    if isinstance(at, str) and AT.fullmatch(at):
                        moment = dt.datetime.fromisoformat(at).replace(tzinfo=zone)
                    now = dt.datetime.now(dt.UTC)
                    if moment is None or moment <= now or moment > now + dt.timedelta(366):
                        errors.append({"pointer": "/due", "code": "invalid_datetime"})
                    else:
                        out["due"] = (at, str(due["tz"]))
        elif create:
            errors.append({"pointer": "/due", "code": "required"})
        if "repeat" in raw:
            rep = raw["repeat"]
            form = rep.get("form") if isinstance(rep, dict) else None
            fine = (
                form in ("none", "daily", "weekdays")
                and set(rep) == {"form"}
                or form == "weekly"
                and set(rep) == {"form", "weekdays"}
                and isinstance(rep["weekdays"], list)
                and rep["weekdays"]
                and all(d in DAYS for d in rep["weekdays"])
                or form == "monthly"
                and set(rep) == {"form", "month_day"}
                and type(rep["month_day"]) is int
                and 1 <= rep["month_day"] <= 31  # noqa: PLR2004
            )
            if not fine:
                errors.append({"pointer": "/repeat", "code": "invalid_recurrence"})
            else:
                out["repeat"] = rep
        return out, errors

    # -- answers ---------------------------------------------------------------------
    @staticmethod
    def problem(status: int, code: str, **extra: Any) -> JSONResponse:
        body = {"type": "about:blank", "status": status, "title": code, "code": code, **extra}
        return JSONResponse(body, status, media_type="application/problem+json")

    def app(self) -> FastAPI:  # noqa: C901, PLR0915 - one closure per route of the contract
        app = FastAPI()

        @app.middleware("http")
        async def no_store(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        async def person(request: Request) -> str | Response:
            body = await request.body()
            headers = {k: v for k, v in request.headers.items() if k != "authorization"}
            path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
            auth = request.headers.get("authorization", "")
            try:
                claims = self.idp.decode(auth.removeprefix("Bearer "), self.audience)
            except jwt.PyJWTError:
                self.seen.append((request.method, path, "", headers, body))
                return self.problem(401, "unauthorized")
            sub = str(claims["sub"])
            self.seen.append((request.method, path, sub, headers, body))
            return sub

        def own(sub: str, item_id: str) -> Reminder | None:
            return next((r for r in self.reminders.get(sub, []) if r.id == item_id), None)

        def repeated(sub: str, request: Request) -> Response | str:
            key = request.headers.get("idempotency-key", "")
            if not key:
                return self.problem(400, "malformed_request")
            if (sub, key) in self.answered:
                status, body = self.answered[(sub, key)]
                return JSONResponse(body, status)
            return key

        def log(action: str, sub: str, rid: str, request: Request) -> None:
            cid = request.headers.get("x-papaia-correlation-id", "")
            self.journal.append(
                {"action": action, "sub": sub, "reminder": rid, "correlation_id": cid}
            )

        @app.get(BASE)
        async def read(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            group = {"etag": self.collection_etag(sub), "count": len(self.reminders.get(sub, []))}
            return JSONResponse(
                {"contract": 2, "module": "papaia-assist", "groups": {GROUP: group}}
            )

        @app.get(f"{BASE}/{GROUP}/items")
        async def items(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            query = dict(request.query_params)
            if set(query) - {"limit", "page_token"}:
                return self.problem(400, "malformed_request")
            try:
                limit = int(query.get("limit", LIMIT_DEFAULT))
                token = query.get("page_token")
                offset = int(base64.urlsafe_b64decode(token + "==").decode()[1:]) if token else 0
            except ValueError:
                return self.problem(400, "malformed_request")
            if not 1 <= limit <= LIMIT_MAX:
                return self.problem(400, "malformed_request")
            listed = [self.item(r) for r in self.reminders.get(sub, [])]
            page = listed[offset : offset + limit]
            more = offset + limit < len(listed)
            nxt = base64.urlsafe_b64encode(f"o{offset + limit}".encode()).decode().rstrip("=")
            return JSONResponse(
                {
                    "etag": self.collection_etag(sub),
                    "items": page,
                    "next_page_token": nxt if more else None,
                }
            )

        @app.post(f"{BASE}/{GROUP}/items")
        async def create(request: Request) -> Response:
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            values, errors = self.check(json.loads(await request.body() or b"null"), create=True)
            if errors:
                return self.problem(422, "invalid", errors=errors)
            self.next_id += 1
            at, tz = values["due"]
            r = Reminder(
                f"r{self.next_id}", values["text"], at, tz, values.get("repeat", {"form": "none"})
            )
            self.reminders.setdefault(sub, []).append(r)
            log("reminder.created", sub, r.id, request)
            item = self.item(r)
            body = {"operation_id": f"op-new-{r.id}", "item": item}
            self.answered[(sub, key)] = (201, body)
            return JSONResponse(body, 201, headers={"ETag": item["etag"]})

        @app.post(f"{BASE}/{GROUP}/items/{{item_id}}/{{operation}}")
        async def operate(item_id: str, operation: str, request: Request) -> Response:  # noqa: PLR0911, C901
            sub = await person(request)
            if isinstance(sub, Response):
                return sub
            r = own(sub, item_id)
            if r is None or operation not in ("update", "delete", "end", "renew"):
                return self.problem(404, "unknown_item")
            key = repeated(sub, request)
            if isinstance(key, Response):
                return key
            sent = request.headers.get("if-match")
            if not sent:
                return self.problem(428, "precondition_required")
            current = self.item(r)
            if sent != current["etag"]:
                return self.problem(412, "stale", etag=current["etag"])
            if operation not in current["operations"]:
                return self.problem(409, "not_allowed_now")
            if operation == "delete":
                self.reminders[sub].remove(r)
                log("reminder.deleted", sub, r.id, request)
                body: dict[str, Any] = {"operation_id": "op-del", "deleted": 1}
                self.answered[(sub, key)] = (200, body)
                return JSONResponse(body)
            raw = json.loads(await request.body() or b"{}")
            if operation == "update":
                values, errors = self.check(raw, create=False)
                if errors:
                    return self.problem(422, "invalid", errors=errors)
                if "text" in values:
                    r.text = values["text"]
                if "due" in values:
                    r.at, r.tz = values["due"]
                    r.status = "verschoben"
                if "repeat" in values:
                    r.repeat = values["repeat"]
                action = "reminder.changed"
            elif raw:
                return self.problem(
                    422,
                    "invalid",
                    errors=[{"pointer": f"/{k}", "code": "not_allowed"} for k in raw],
                )
            elif operation == "end":
                ending = r.status in ("geplant", "verschoben", "angehalten")
                r.status = "abgesagt" if ending else "bestaetigt"
                action = "reminder.cancelled" if ending else "reminder.done"
            elif r.status == "abgesagt":
                r.status, action = "geplant", "reminder.restored"
            else:
                later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
                r.at, r.status, action = wall(later, r.tz), "verschoben", "reminder.snoozed"
            r.version += 1
            log(action, sub, r.id, request)
            item = self.item(r)
            body = {"operation_id": f"op-{operation}-{r.id}", "item": item}
            self.answered[(sub, key)] = (200, body)
            return JSONResponse(body, headers={"ETag": item["etag"]})

        return app
