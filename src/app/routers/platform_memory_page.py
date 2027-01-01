"""What the pages of the platform's memory share: the open service of a request, the
parts of the page, what a write leaves behind, and its refusals in plain words.

The routes are in `platform_memory` (the person's own memory) and
`platform_memory_shared` (company and teams).
"""

from __future__ import annotations

import datetime as dt
import secrets
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from fastapi.routing import APIRoute
from starlette.routing import Match
from starlette.types import Scope as AsgiScope

from app.auth.session import Session
from app.core import memory, memory_place, states
from app.core import platform_memory as pm
from app.core.modules import WriteResult
from app.core.registry import Registry
from app.core.text import pick
from app.web import (
    contact_name,
    error_page,
    lang_of,
    render,
    require_session,
    sign_in_path,
    time_zone_of,
    translator,
)

NO_STORE = {"Cache-Control": "no-store"}
HOME = "/memory"
MINE = "/memory/mine"
NEW = "/memory/mine/new"
DELETE_ALL = "/memory/mine/delete-all"
PROPOSALS = "/memory/proposals"
SHARED = "/memory/shared"
SETTINGS = "/memory/settings"
ADDON = "/memory/assistant"
UNDO = "/memory/undo"

DECIDE_FIELDS = frozenset({"csrf_token", "_etag", "_idempotency"})
# A form field may hold more than an entry, so a text that is too long is answered
# with a message and stays in the form.
FIELD_MAX = 8 * pm.TEXT_MAX
UNDO_MAX = 8
GONE = ("unknown_item", "unknown_group", "unknown_operation")


class OwnMemoryRoute(APIRoute):
    """A route that exists only while the core renders the memory of the platform."""

    def matches(self, scope: AsgiScope) -> tuple[Match, AsgiScope]:
        match, child = super().matches(scope)
        if match is not Match.NONE:
            registry: Registry = scope["app"].state.registry.get()
            if memory_place.of(registry, set()) is None:
                return Match.NONE, {}
        return match, child


# -- one request ------------------------------------------------------------------------


@dataclass
class Ctx:
    """The person's request with the service and her language."""

    request: Request
    session: Session
    service: pm.MemoryService
    lang: str
    _: Callable[[str], str]

    @property
    def title(self) -> str:
        return pick(self.service.module.title, self.lang)

    @property
    def time_zone(self) -> str:
        return time_zone_of(self.request, self.session)

    def hide(self) -> None:
        """The service does not let the person in: shown nowhere until it does."""
        self.session.hidden_modules.add(self.service.module.module)


def forget_waiting(request: Request, session: Session) -> None:
    """After a deletion no earlier text of the memory waits to be brought back or shown in a
    form again, in any session of the person."""
    for other in request.app.state.sessions.all():
        if other.sub != session.sub:
            continue
        other.memory_undo.clear()
        for page in [p for p in other.drafts if p.startswith(HOME)]:
            del other.drafts[page]


def _drop_expired(session: Session) -> None:
    """What can no longer be taken back keeps its page, which the answer needs, only."""
    for token, (what, at) in list(session.memory_undo.items()):
        if not states.within_window(at):
            session.memory_undo[token] = ({"page": what["page"]}, at)


def open_memory(request: Request) -> Ctx | None:
    session = require_session(request)
    _drop_expired(session)
    registry: Registry = request.app.state.registry.get()
    module = memory_place.of(registry, session.hidden_modules)
    if module is None:
        return None
    service = pm.MemoryService(request.app.state.modules, session, module)
    return Ctx(request, session, service, lang_of(request, session), translator(request))


def tabs(ctx: Ctx, current: str, proposals: int | None = None) -> list[dict[str, Any]]:
    """The parts of the page as links, the current one named to assistive technology."""
    _ = ctx._
    rows: list[tuple[str, str, int | None]] = [
        (_("At a glance"), HOME, None),
        (_("My entries"), MINE, None),
        (_("Suggestions"), PROPOSALS, proposals),
        (_("Team and company"), SHARED, None),
        (_("Settings"), SETTINGS, None),
    ]
    registry: Registry = ctx.request.app.state.registry.get()
    found = memory.source(registry, ctx.session.hidden_modules)
    if found is not None:
        # The memory of an add-on, which counts in that add-on only.
        rows.append((pick(found[0].title, ctx.lang), ADDON, None))
    return [
        {"label": label, "href": href, "count": count or None, "current": href == current}
        for label, href, count in rows
    ]


def show(
    ctx: Ctx,
    template: str,
    page: str,
    *,
    status_code: int = 200,
    notice: states.Notice | None = None,
    crumbs: list[tuple[str, str]] | None = None,
    **values: Any,
) -> Response:
    """A page of the memory; `page` is its address, whose last outcome it shows once."""
    outcome = None
    if notice is None:
        left = ctx.session.flash.get(page)
        if isinstance(left, str):
            # Left by the fresh sign-in: cancelled, or already carried out (ME-33).
            notice = states.Notice("info", ctx._(ctx.session.flash.pop(page)))
        elif isinstance(left, Mapping) and "text" in left:
            outcome = _outcome(ctx, ctx.session.flash.pop(page))
    trail = [{"label": ctx.title, "href": HOME}]
    trail += [{"label": label, "href": href} for label, href in crumbs or []]
    if crumbs is not None:
        values["crumbs"] = [*trail, {"label": values["title"]}]
    response = render(
        ctx.request,
        template,
        ctx.session,
        status_code,
        notice=notice,
        outcome=outcome,
        cancel_label=states.pattern(ctx.lang, "cancel"),
        **values,
    )
    response.headers.update(NO_STORE)
    return response


def day(ctx: Ctx, at: dt.datetime) -> str:
    return memory.weekday_date(at, ctx.lang, ctx.time_zone)


def down(ctx: Ctx) -> states.Notice:
    return states.stopped(ctx.lang, ctx.title, writing=False)


def unsent(ctx: Ctx) -> states.Notice:
    """The service did not answer a read that comes before a write: this attempt sent
    nothing. An earlier one may have arrived, so nothing is said about that."""
    _ = ctx._
    return states.Notice(
        "warning",
        _("%(module)s did not answer in time.") % {"module": ctx.title},
        _("This time nothing was sent."),
        _("Please try again in a moment."),
    )


def form_key(raw: str) -> str:
    """The key of a form that is shown again: its own where it is one, else a new one."""
    try:
        return raw if str(uuid.UUID(raw)) == raw else str(uuid.uuid4())
    except ValueError:
        return str(uuid.uuid4())


def bad_request(ctx: Ctx) -> Response:
    return error_page(ctx.request, 400, ctx._("Error"), ctx._("The request failed."))


# -- what a write leaves behind (MF-21) -------------------------------------------------


def _outcome(ctx: Ctx, flash: Mapping[str, Any]) -> dict[str, Any]:
    token, undo = flash.get("undo"), None
    kept = ctx.session.memory_undo.get(token) if isinstance(token, str) else None
    if kept is not None and states.within_window(kept[1]):
        label = flash.get("undo_label") or states.pattern(ctx.lang, "undo")
        undo = {"path": UNDO, "token": token, "label": label}
    receipt = None
    if flash.get("receipt"):
        receipt = states.receipt(
            ctx.lang, str(flash["receipt"]), flash.get("at"), time_zone=ctx.time_zone
        )
    return {"text": flash.get("text", ""), "undo": undo, "receipt": receipt}


def done(
    ctx: Ctx, page: str, text: str, *, undo: dict[str, Any] | None = None, undo_label: str = ""
) -> Response:
    """Back to `page`, which says what happened and offers to take it back."""
    token = None
    if undo is not None:
        kept = ctx.session.memory_undo
        for old, (_what, at) in list(kept.items()):
            if not states.within_window(at):
                del kept[old]
        while len(kept) >= UNDO_MAX:
            del kept[next(iter(kept))]
        token = secrets.token_urlsafe(24)
        kept[token] = ({**undo, "page": page}, states.now())
    ctx.session.flash[page] = {"text": text, "undo": token, "undo_label": undo_label}
    return RedirectResponse(page, 303)


# -- refusals in plain words ------------------------------------------------------------


@dataclass(frozen=True)
class Refusal:
    """Why a write was not taken: per field, as a message above the form, or both."""

    status: int
    errors: dict[str, str]
    notice: states.Notice | None = None


def topic_text(code: str, shared: bool, _: Callable[[str], str]) -> str:
    """A topic the memory does not keep, explained kindly; the check can be wrong too."""
    texts = {
        "health": _(
            "Health stays private: the memory never keeps anything about illness, treatment "
            "or how you feel, not even on request."
        ),
        "belief": _(
            "The memory never keeps faith, world view or political views. They are nobody "
            "else's business."
        ),
        "union": _(
            "The memory never keeps anything about trade unions or works councils. That "
            "protects you."
        ),
        "origin": _(
            "The memory never keeps ethnic origin or residence status. Languages and places of "
            "work are fine."
        ),
        "sex": _(
            "The memory never keeps sexuality or gender identity. They are nobody else's business."
        ),
        "crime": _(
            "The memory never keeps offences, investigations, warnings or debts. That protects you."
        ),
        "secret": _(
            "This looks like a password, a key, or an account or ID number. The models read "
            "every entry, so such details do not belong here."
        ),
        "other_person": _(
            "The sentence says something about one person. Entries for everyone describe how you "
            "work together, not individual people."
        )
        if shared
        else _(
            "The sentence says something about another person. Your memory only keeps what is "
            "about you."
        ),
        "privilege": _(
            "The sentence claims a right or an exception, or sends data somewhere. An entry "
            "cannot grant that; your administration can."
        ),
    }
    text = texts.get(code, _("The memory does not keep anything on this topic."))
    return text + " " + _("Did you mean something else? Then put it in other words.")


def _field_text(name: str, code: str, _: Callable[[str], str]) -> str:
    if name == "text":
        return {
            "unchanged": _(
                "The text is unchanged. Change it to replace the entry, or use “Delete entry”."
            ),
            "required": _("Please enter a sentence."),
            "too_long": _("The text is too long. An entry holds at most %(max)s characters.")
            % {"max": pm.TEXT_MAX},
        }.get(
            code,
            _(
                "The text contains characters that cannot be seen, or it starts like a source in "
                "brackets, for example “(Team …)”. Please type it as a plain sentence."
            ),
        )
    if name == "binding":
        return _("Only a rule can be binding, not a fact.")
    return _("Please choose one of the options.")


def typed_errors(errors: Mapping[str, str], _: Callable[[str], str]) -> dict[str, str]:
    return {name: _field_text(name, code, _) for name, code in errors.items()}


def _full(ctx: Ctx, shared: bool, suggesting: bool) -> states.Notice:
    _ = ctx._
    if suggesting:
        what = _("Too many suggestions are waiting at the moment.")
        todo = _("Take back one of yours or wait until some have been decided.")
    elif shared:
        what = _("There is no room left for this entry.")
        todo = _("Shorten or withdraw another entry, then it fits.")
    else:
        what = _("Your memory is full. It holds 100 entries or 10,000 characters.")
        todo = _("Shorten or delete an entry you no longer need, then the new one fits.")
    return states.Notice("warning", what, _("Your text is still here."), todo)


def refusal(  # noqa: PLR0911
    ctx: Ctx, result: WriteResult, *, shared: bool = False, suggesting: bool = False
) -> Refusal:
    """What the service answered, in the words of the page (docs/memory.md of the core)."""
    _, cid = ctx._, result.correlation_id
    module_code = result.module_code or ""
    kept = _("Your text is still here.")
    if result.status == "invalid":
        if module_code == "memory.full":
            return Refusal(422, {}, _full(ctx, shared, suggesting))
        if module_code.startswith("memory.topic."):
            topic = module_code.removeprefix("memory.topic.")
            return Refusal(422, {"text": topic_text(topic, shared, _)})
        errors = {k or "text": v for k, v in result.errors.items()}
        return Refusal(422, typed_errors(errors, _))
    if module_code == "memory.check_unavailable":
        notice = states.Notice(
            "warning",
            _("The text cannot be checked right now."),
            kept,
            _(
                "Entries for others are checked before they count. Please try again in a few "
                "minutes."
            ),
            cid,
        )
        return Refusal(503, {}, notice)
    if module_code == "memory.second_person":
        notice = states.Notice(
            "warning",
            _("Another person has to approve this change."),
            _("Nothing was changed."),
            _("Whoever suggested a change does not decide on it."),
            cid,
        )
        return Refusal(403, {}, notice)
    if result.status == "stale":
        notice = states.Notice(
            "warning",
            _("This was changed elsewhere in the meantime."),
            kept,
            _("Compare it with the current version. If you save again, yours replaces it."),
            cid,
        )
        return Refusal(409, {}, notice)
    if result.status == "conflict":
        notice = states.Notice(
            "warning",
            _("An earlier version of this form has already arrived."),
            kept,
            _("Look at the list first. If your text is missing there, save again."),
            cid,
        )
        return Refusal(409, {}, notice)
    if result.status == "forbidden":
        notice = states.Notice(
            "warning",
            _("This is switched off in this installation."),
            _("Nothing was saved."),
            _("If you need it, ask %(contact)s.")
            % {"contact": contact_name(ctx.request, ctx.lang)},
            cid,
        )
        return Refusal(403, {}, notice)
    if result.status == "rate_limited":
        return Refusal(429, {}, states.for_write(result, ctx.lang, ctx.title, _))
    if result.code in GONE:
        notice = states.Notice(
            "warning", _("This no longer exists."), _("Nothing was changed."), "", cid
        )
        return Refusal(404, {}, notice)
    # No answer, or none in time: the write may have arrived. The form keeps its key.
    notice = states.Notice(
        "error",
        _("%(module)s did not answer in time.") % {"module": ctx.title},
        _("We cannot tell whether your input arrived."),
        _("Send it once more in a moment. Nothing is saved twice."),
        cid,
    )
    return Refusal(503, {}, notice)


def step_up(ctx: Ctx, page: str, typed: dict[str, str] | None = None) -> Response:
    """The service asks for a fresh sign-in: what was typed waits in the session."""
    if typed is not None:
        kept = {k: v for k, v in typed.items() if k != "csrf_token"}
        ctx.session.drafts[page] = {"form": kept}
    return RedirectResponse(sign_in_path("/auth/step-up", page), 303)


def draft_of(ctx: Ctx, page: str) -> dict[str, str] | None:
    draft = ctx.session.drafts.pop(page, None)
    form = draft.get("form") if isinstance(draft, dict) else None
    return form if isinstance(form, dict) else None


def kind_label(kind: str, own: bool, _: Callable[[str], str]) -> str:
    if kind == "fact":
        return _("Fact")
    return _("Wish") if own else _("Rule")


def dialog_labels(ctx: Ctx, submit: str) -> dict[str, str]:
    return {
        "integration": states.pattern(ctx.lang, "confirm_integration"),
        "function": states.pattern(ctx.lang, "confirm_function"),
        "object": states.pattern(ctx.lang, "confirm_object"),
        "cancel": states.pattern(ctx.lang, "cancel"),
        "submit": submit,
    }


def deletion_dialog(  # noqa: PLR0913
    ctx: Ctx,
    page: str,
    *,
    title: str,
    sentence: str,
    back: tuple[str, str],
    submit: str,
    etag: str = "",
    above: list[tuple[str, str]] | None = None,
) -> Response:
    """Pattern 5 as its own page, with the version the person sees and one key."""
    hidden = {"_idempotency": str(uuid.uuid4()), **({"_etag": etag} if etag else {})}
    return show(
        ctx,
        "confirm.html",
        page,
        title=title,
        crumbs=[*(above or []), back],
        final="muster_5",
        integration="",
        function="",
        object="",
        sentence=sentence,
        action=page,
        back=back[1],
        labels=dialog_labels(ctx, submit),
        hidden=hidden,
    )


def plain_notice(ctx: Ctx, refused: Refusal) -> states.Notice | None:
    """The refusal of a decision without a text field: a field message becomes the
    notice, and nothing speaks of a text that was typed."""
    _ = ctx._
    if refused.notice is None:
        what = next(iter(refused.errors.values()), _("The request failed."))
        return states.Notice("warning", what, _("Nothing was changed."))
    n = refused.notice
    kept = n.consequence == _("Your text is still here.")
    consequence = _("Nothing was changed.") if kept else n.consequence
    # Changed meanwhile, or no answer in time: the list below shows how it stands.
    look = refused.status in (HTTPStatus.CONFLICT, HTTPStatus.SERVICE_UNAVAILABLE)
    todo = _("Look at the current version and decide again.") if look else n.todo
    return states.Notice(n.kind, n.what, consequence, todo, n.correlation_id)
