"""'Team und Unternehmen': the memory many people share (core service `papaia-memory`).

`/memory/shared` shows the entries of the company and of the person's teams, takes
suggestions and lists her own open ones. Whoever is named to keep a team edits it
at `/memory/teams/{team}`: new entries, changes, the history, and what others
suggested. While a second person has to approve, a change waits there and nobody
approves her own.

The service finds the right to edit again on every request; a team the person may
not edit answers like one that does not exist (404). What a page does to others is
said on the page before the button (pattern 4), and taking an entry away asks
first (pattern 5). The names of the people behind a suggestion or a version are
accounts, which this page never shows.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response

from app.core import memory, states
from app.core import platform_memory as pm
from app.core.modules import WriteResult
from app.routers import memory as addon
from app.routers.memory import read_form
from app.routers.platform_memory_page import (
    DECIDE_FIELDS,
    FIELD_MAX,
    GONE,
    SHARED,
    Ctx,
    OwnMemoryRoute,
    Refusal,
    bad_request,
    day,
    deletion_dialog,
    done,
    down,
    draft_of,
    form_key,
    kind_label,
    open_memory,
    plain_notice,
    refusal,
    show,
    step_up,
    tabs,
    typed_errors,
)
from app.web import not_found_page

SUGGEST = "/memory/shared/suggest"
SUGGEST_FIELDS = frozenset({"csrf_token", "text", "kind", "team", "_idempotency"})
SHARED_FIELDS = frozenset(
    {"csrf_token", "text", "kind", "binding", "data_class", "_etag", "_idempotency"}
)
KEY_FIELDS = frozenset({"csrf_token", "_idempotency", "_confirmed"})
CONFIRM_FIELDS = DECIDE_FIELDS | {"_confirmed"}
# Operations that others feel, with their way of asking (MF-10, ui/write-actions.yaml).
CONFIRM = {
    "suggest": "muster_4",
    "suggest_withdraw": "muster_5",
    "shared_create": "muster_4",
    "shared_update": "muster_4",
    "shared_withdraw": "muster_5",
    "shared_accept": "muster_4",
    "shared_approve": "muster_4",
    "shared_reject": "muster_5",
}

router = APIRouter(route_class=OwnMemoryRoute)


def class_label(data_class: str, _: Callable[[str], str]) -> str:
    return {
        "public": _("Public"),
        "internal": _("Internal"),
        "confidential": _("Confidential"),
    }[data_class]


def _entry_row(ctx: Ctx, e: pm.SharedEntry) -> dict[str, Any]:
    return {
        "entry": e,
        "kind": kind_label(e.kind, False, ctx._),
        "data_class": class_label(e.data_class, ctx._),
        "at": ctx._("changed on %(date)s") % {"date": day(ctx, e.at)},
        "gathered": ctx._("came about by itself, ends on %(date)s")
        % {"date": memory.day(e.gathered_until, ctx.lang)}
        if e.gathered_until is not None
        else "",
    }


def _addressed(scope: str, mine: pm.Mine, _: Callable[[str], str]) -> str:
    """Whom a suggestion of the person is for; empty for a team she has left."""
    if scope == pm.COMPANY:
        return _("for the company")
    teams = {t.id: t.name for t in (*mine.teams, *mine.also_editable)}
    return _("for the team %(name)s") % {"name": teams[scope]} if scope in teams else ""


# -- /memory/shared ---------------------------------------------------------------------


async def _shared_page(
    ctx: Ctx, *, status_code: int = 200, notice: states.Notice | None = None
) -> Response:
    # The count of her own suggestions is a detail of the parts; without it the page stands.
    read, overview = await asyncio.gather(ctx.service.mine(), ctx.service.overview())
    if read.status == "forbidden":
        ctx.hide()
        return not_found_page(ctx.request)
    mine, _ = read.value, ctx._
    if mine is None:
        status_code, notice = 503, notice or down(ctx)
    sections = []
    if mine is not None and mine.company_on:
        sections.append(
            {
                "id": pm.COMPANY,
                "name": _("Company"),
                "above": "",
                "text": _("Applies to everyone in the company."),
                "rows": [_entry_row(ctx, e) for e in mine.company],
                "can_edit": False,
            }
        )
    for t in mine.teams if mine else ():
        sections.append(
            {
                "id": t.id,
                "name": t.name,
                "above": t.above(mine.teams) if mine else "",
                "text": _("Applies to the members of this team and of the groups below it."),
                "rows": [_entry_row(ctx, e) for e in t.entries],
                "can_edit": t.can_edit,
            }
        )
    return show(
        ctx,
        "memory_shared.html",
        SHARED,
        status_code=status_code,
        notice=notice,
        title=_("Team and company"),
        crumbs=[],
        tabs=tabs(ctx, SHARED, overview.value.proposals if overview.value else None),
        loaded=mine is not None,
        sections=sections,
        also_editable=mine.also_editable if mine else (),
        above={t.id: t.above(mine.teams) for t in mine.also_editable} if mine else {},
        suggestions=[
            {
                "s": s,
                "to": _addressed(s.scope, mine, _) if mine else "",
                "kind": kind_label(s.kind, False, _),
                "at": day(ctx, s.at),
            }
            for s in (mine.suggestions if mine else ())
        ],
    )


@router.get(SHARED)
async def shared_page(request: Request) -> Response:
    ctx = open_memory(request)
    return not_found_page(request) if ctx is None else await _shared_page(ctx)


# -- suggest an entry -------------------------------------------------------------------


def _shared_form(  # noqa: PLR0913
    ctx: Ctx,
    page: str,
    typed: Mapping[str, Any],
    *,
    title: str,
    crumbs: list[tuple[str, str]],
    back: str,
    effect: str,
    submit: str,
    key: str = "",
    etag: str = "",
    lead: str = "",
    target: str = "",
    full: bool = True,
    current: dict[str, Any] | None = None,
    refused: Refusal | None = None,
    contested: bool = False,
) -> Response:
    """The form of a shared entry; `full` adds what only an editor decides."""
    _ = ctx._
    classes = [
        {"value": "internal", "label": _("Internal: for models that may read internal matters")},
        {"value": "public", "label": _("Public: for every model")},
        {
            "value": "confidential",
            "label": _("Confidential: only for models released for it"),
        },
    ]
    return show(
        ctx,
        "memory_form.html",
        page,
        status_code=refused.status if refused else 200,
        notice=refused.notice if refused else None,
        title=title,
        crumbs=crumbs,
        lead=lead
        or _("Models read this entry in every conversation, as background, not as an order."),
        effect=effect,
        target=target,
        action=page,
        back=back,
        text_label=_("What should the models know?"),
        text_hint=_(
            "One statement per entry, at most %(max)s characters. For example: We write offers in "
            "German and name the delivery date."
        )
        % {"max": pm.TEXT_MAX},
        typed={
            "text": "",
            "kind": "rule",
            "data_class": "internal",
            "binding": False,
            **typed,
        },
        errors=refused.errors if refused else {},
        kinds=[
            {"value": "rule", "label": _("Rule: what answers should follow")},
            {"value": "fact", "label": _("Fact: something about the company or the team")},
        ],
        scopes=[],
        classes=classes if full else [],
        removes="",
        contested=contested,
        current=current,
        etag=etag,
        key=form_key(key),
        submit=submit,
    )


def _suggest_form(
    ctx: Ctx,
    team: str,
    name: str,
    typed: Mapping[str, Any],
    *,
    key: str = "",
    refused: Refusal | None = None,
) -> Response:
    _ = ctx._
    return _shared_form(
        ctx,
        SUGGEST,
        {**typed, "team": team},
        title=_("Suggest an entry"),
        crumbs=[(_("Team and company"), SHARED)],
        back=SHARED,
        effect=_(
            "Whoever keeps these entries reads your suggestion and decides. Until then it does "
            "not count."
        ),
        submit=_("Send suggestion"),
        key=key,
        target=_("For the company")
        if team == pm.COMPANY
        else _("For the team %(name)s") % {"name": name},
        full=False,
        refused=refused,
    )


async def _target(ctx: Ctx, team: str) -> str | Response:
    """The name of the scope the person may suggest for, or the page that stands in."""
    read = await ctx.service.mine()
    if read.value is None:
        if read.status == "forbidden":
            return not_found_page(ctx.request)
        return await _shared_page(ctx, status_code=503, notice=down(ctx))
    own = {t.id: t.name for t in read.value.teams}
    if read.value.company_on:
        own[pm.COMPANY] = ctx._("Company")
    return own[team] if team in own else not_found_page(ctx.request)


@router.get(SUGGEST)
async def suggest_page(request: Request, team: str = "") -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    draft = draft_of(ctx, SUGGEST) or {}
    team = team or draft.get("team", "") or pm.COMPANY
    name = await _target(ctx, team)
    if isinstance(name, Response):
        return name
    typed = {k: v for k, v in draft.items() if not k.startswith("_")}
    return _suggest_form(ctx, team, name, typed, key=draft.get("_idempotency", ""))


@router.post(SUGGEST)
async def suggest(request: Request) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    values = await read_form(request, ctx.session, SUGGEST_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    _, team = ctx._, values.get("team", "")
    name = await _target(ctx, team)
    if isinstance(name, Response):
        return name
    key = form_key(values.get("_idempotency", ""))
    typed = {"text": values.get("text", ""), "kind": values.get("kind", "")}
    sent, errors = _values(values, full=False)
    if errors:
        refused = Refusal(422, typed_errors(errors, _))
        return _suggest_form(ctx, team, name, typed, key=key, refused=refused)
    result = await ctx.service.suggest(team, sent, key)
    if result.status == "step_up":
        return step_up(ctx, SUGGEST, values)
    if result.status != "ok":
        again = "" if result.status == "conflict" else key
        refused = refusal(ctx, result, shared=True, suggesting=True)
        return _suggest_form(ctx, team, name, typed, key=again, refused=refused)
    return done(ctx, SHARED, _("Thank you. Your suggestion is on its way."))


def _values(values: Mapping[str, str], *, full: bool) -> tuple[dict[str, Any], dict[str, str]]:
    text, problem = pm.typed_text(values.get("text", ""))
    out: dict[str, Any] = {"text": text, "kind": values.get("kind", "")}
    errors = {"text": problem} if problem else {}
    errors |= {"kind": "not_an_option"} if out["kind"] not in pm.KINDS else {}
    if full:
        out |= {
            "binding": values.get("binding") == "on",
            "data_class": values.get("data_class", ""),
        }
        errors |= {"data_class": "not_an_option"} if out["data_class"] not in pm.CLASSES else {}
        if out["binding"] and out["kind"] == "fact":
            errors["binding"] = "not_allowed"
    return out, errors


@router.get("/memory/shared/suggestions/{item_id}/withdraw")
async def take_back_page(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    read = await ctx.service.mine()
    if read.value is None:
        return await _shared_page(ctx, status_code=503, notice=down(ctx))
    own = next((s for s in read.value.suggestions if s.id == item_id), None)
    if own is None:
        return not_found_page(request)
    _ = ctx._
    return deletion_dialog(
        ctx,
        f"/memory/shared/suggestions/{item_id}/withdraw",
        title=_("Take back the suggestion?"),
        sentence=_("“%(entry)s” is no longer put forward. You can suggest it again at any time.")
        % {"entry": own.text},
        back=(_("Team and company"), SHARED),
        submit=_("Take back"),
    )


async def _key_of(ctx: Ctx, item_id: str) -> str | Response:
    """The key of a confirmed dialog about something without a version."""
    values = await read_form(ctx.request, ctx.session, KEY_FIELDS, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    if not pm.valid_id(item_id):
        return not_found_page(ctx.request)
    if values.get("_confirmed") != "yes":
        return RedirectResponse(ctx.request.url.path, 303)
    return form_key(values.get("_idempotency", ""))


@router.post("/memory/shared/suggestions/{item_id}/withdraw")
async def take_back(request: Request, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    key = await _key_of(ctx, item_id)
    if isinstance(key, Response):
        return key
    result = await ctx.service.take_back(item_id, key)
    if result.status == "step_up":
        return step_up(ctx, SHARED)
    if result.status == "ok":
        return done(ctx, SHARED, ctx._("Taken back."))
    refused = refusal(ctx, result, shared=True)
    notice = plain_notice(ctx, refused)
    return await _shared_page(ctx, status_code=refused.status, notice=notice)


# -- /memory/teams/{team}: for whoever keeps the entries of a team ----------------------


def team_page(team: str) -> str:
    return f"/memory/teams/{team}"


def _usage(ctx: Ctx, scope: pm.Scope) -> str:
    def number(n: int) -> str:
        return f"{n:,}".replace(",", "." if ctx.lang == "de" else ",")

    return ctx._(
        "%(entries)s of %(max_entries)s entries, %(characters)s of %(max_characters)s characters"
    ) % {
        "entries": number(len(scope.entries)),
        "max_entries": number(scope.max_entries),
        "characters": number(scope.characters),
        "max_characters": number(scope.max_characters),
    }


def _waiting_row(ctx: Ctx, scope: pm.Scope, s: pm.Suggestion) -> dict[str, Any]:
    _ = ctx._
    before = next((e for e in scope.entries if e.id == s.entry_id), None)
    if s.source == "gathered":
        what = _("Mentioned by several people")
    elif s.source == "member":
        what = _("Your suggestion") if s.mine else _("Suggestion of a member")
    elif s.withdraws:
        what = _("To be withdrawn")
    elif s.entry_id is not None:
        what = _("Change")
    else:
        what = _("New entry")
    return {
        "s": s,
        "what": what,
        "kind": kind_label(s.kind, False, _),
        "data_class": class_label(s.data_class, _),
        "at": day(ctx, s.at),
        "before": before.text if before is not None and not s.withdraws else "",
        # Nobody approves her own change; an idea of her own she may take herself.
        "decide": s.source != "change" or not s.mine,
        "stale": s.stale,
        "contested": s.contested,
        "take_back": s.source == "change" and s.mine,
    }


async def _scope_page(
    ctx: Ctx, team: str, *, status_code: int = 200, notice: states.Notice | None = None
) -> Response:
    read = await ctx.service.scope(team)
    if read.status in ("missing", "forbidden"):
        return not_found_page(ctx.request)
    scope = read.value
    if scope is None:
        return await _shared_page(ctx, status_code=503, notice=notice or down(ctx))
    _ = ctx._
    return show(
        ctx,
        "memory_team.html",
        team_page(team),
        status_code=status_code,
        notice=notice,
        title=scope.team.name,
        crumbs=[(_("Team and company"), SHARED)],
        base=team_page(team),
        scope=scope,
        usage=_usage(ctx, scope),
        rows=[_entry_row(ctx, e) for e in scope.entries],
        waiting=[_waiting_row(ctx, scope, s) for s in scope.suggestions],
        primary={"label": _("New entry"), "href": f"{team_page(team)}/new"},
    )


@router.get("/memory/teams/{team}")
async def scope_page(request: Request, team: str) -> Response:
    ctx = open_memory(request)
    return not_found_page(request) if ctx is None else await _scope_page(ctx, team)


async def _opened(request: Request, team: str) -> tuple[Ctx, pm.Scope] | Response:
    """The team as its editor sees it now, or the page that stands in."""
    ctx = open_memory(request)
    if ctx is None:
        return not_found_page(request)
    read = await ctx.service.scope(team)
    if read.value is not None:
        return ctx, read.value
    if read.status in ("missing", "forbidden"):
        return not_found_page(request)
    return await _shared_page(ctx, status_code=503, notice=down(ctx))


def _effect(ctx: Ctx, scope: pm.Scope) -> str:
    _ = ctx._
    if scope.four_eyes:
        return _(
            "A second person has to approve this. Until then nothing changes for %(team)s."
        ) % {"team": scope.team.name}
    return _(
        "Counts at once: models read it in every conversation of everyone in %(team)s and in the "
        "groups below it."
    ) % {"team": scope.team.name}


def _editor_form(
    ctx: Ctx,
    scope: pm.Scope,
    page: str,
    typed: Mapping[str, Any],
    *,
    mode: str,
    key: str = "",
    etag: str = "",
    current: pm.SharedEntry | None = None,
    refused: Refusal | None = None,
    contested: bool = False,
) -> Response:
    _ = ctx._
    titles = {
        "new": _("New entry"),
        "edit": _("Change entry"),
        "accept": _("Check the suggestion"),
    }
    back = team_page(scope.team.id)
    submit = _("Hand in for approval") if scope.four_eyes else _("Save for the team")
    return _shared_form(
        ctx,
        page,
        typed,
        title=titles[mode],
        crumbs=[(_("Team and company"), SHARED), (scope.team.name, back)],
        back=back,
        effect=_effect(ctx, scope),
        submit=submit,
        key=key,
        etag=etag,
        target=_("For the team %(name)s") % {"name": scope.team.name},
        current=_entry_row(ctx, current) if current is not None else None,
        refused=refused,
        contested=contested,
    )


def _shown_values(entry: pm.SharedEntry | pm.Suggestion) -> dict[str, Any]:
    return {
        "text": entry.text,
        "kind": entry.kind,
        "binding": entry.binding,
        "data_class": entry.data_class,
    }


def _typed(values: Mapping[str, str]) -> dict[str, Any]:
    """The form as the person sent it, to be shown again."""
    return {
        "text": values.get("text", ""),
        "kind": values.get("kind", ""),
        "binding": values.get("binding") == "on",
        "data_class": values.get("data_class", ""),
    }


def _arrived(ctx: Ctx) -> str:
    """A repeat of a write that had arrived: the service does not say again whether it
    counts or waits, and the page below shows which."""
    return ctx._("This had already arrived. The page shows what counts and what still waits.")


def _saved(ctx: Ctx, team: str, result: WriteResult) -> Response:
    _ = ctx._
    if result.pending is None:
        return done(ctx, team_page(team), _arrived(ctx))
    if result.pending:
        return done(
            ctx, team_page(team), _("Handed in. It counts once a second person approved it.")
        )
    return done(ctx, team_page(team), _("Saved. It counts from the next message on."))


@router.get("/memory/teams/{team}/new")
async def entry_new_page(request: Request, team: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    page = f"{team_page(team)}/new"
    draft = draft_of(ctx, page)
    typed = _typed(draft) if draft else {}
    key = draft.get("_idempotency", "") if draft else ""
    return _editor_form(ctx, scope, page, typed, mode="new", key=key)


@router.post("/memory/teams/{team}/new")
async def entry_new(request: Request, team: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    values = await read_form(request, ctx.session, SHARED_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    page = f"{team_page(team)}/new"
    key = form_key(values.get("_idempotency", ""))
    sent, errors = _values(values, full=True)
    if errors:
        refused = Refusal(422, typed_errors(errors, ctx._))
        typed = _typed(values)
        return _editor_form(ctx, scope, page, typed, mode="new", key=key, refused=refused)
    result = await ctx.service.shared_create(team, sent, key)
    if result.status == "step_up":
        return step_up(ctx, page, values)
    if result.status == "ok":
        return _saved(ctx, team, result)
    again = "" if result.status == "conflict" else key
    refused = refusal(ctx, result, shared=True)
    return _editor_form(ctx, scope, page, _typed(values), mode="new", key=again, refused=refused)


def _entry_in(scope: pm.Scope, entry_id: str) -> pm.SharedEntry | None:
    return next((e for e in scope.entries if e.id == entry_id), None)


@router.get("/memory/teams/{team}/entries/{entry_id}")
async def entry_edit_page(request: Request, team: str, entry_id: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    entry = _entry_in(scope, entry_id)
    if entry is None:
        return not_found_page(request)
    page = f"{team_page(team)}/entries/{entry_id}"
    draft = draft_of(ctx, page)
    typed = _typed(draft) if draft else _shown_values(entry)
    etag = draft.get("_etag", entry.etag) if draft else entry.etag
    key = draft.get("_idempotency", "") if draft else ""
    return _editor_form(ctx, scope, page, typed, mode="edit", key=key, etag=etag)


@router.post("/memory/teams/{team}/entries/{entry_id}")
async def entry_edit(request: Request, team: str, entry_id: str) -> Response:  # noqa: PLR0911
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    values = await read_form(request, ctx.session, SHARED_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    if not pm.valid_id(entry_id):
        return not_found_page(request)
    etag, key = values.get("_etag", ""), form_key(values.get("_idempotency", ""))
    if not memory.ETAG.match(etag):
        return bad_request(ctx)
    page, typed = f"{team_page(team)}/entries/{entry_id}", _typed(values)
    sent, errors = _values(values, full=True)
    if errors:
        refused = Refusal(422, typed_errors(errors, ctx._))
        return _editor_form(
            ctx, scope, page, typed, mode="edit", key=key, etag=etag, refused=refused
        )
    result = await ctx.service.shared_update(team, entry_id, sent, etag, key)
    if result.status == "step_up":
        return step_up(ctx, page, values)
    if result.status == "ok":
        return _saved(ctx, team, result)
    refused = refusal(ctx, result, shared=True)
    if result.code in GONE:
        # Withdrawn meanwhile: the text is not lost, it can become a new entry.
        return _editor_form(
            ctx, scope, f"{team_page(team)}/new", typed, mode="new", refused=_withdrawn(ctx, result)
        )
    current = None
    if result.status == "stale":
        now = await ctx.service.scope(team)
        scope = now.value or scope
        current = _entry_in(scope, entry_id)
        etag = current.etag if current is not None else etag
    again = "" if result.status == "conflict" else key
    return _editor_form(
        ctx,
        scope,
        page,
        typed,
        mode="edit",
        key=again,
        etag=etag,
        current=current,
        refused=refused,
    )


def _withdrawn(ctx: Ctx, result: WriteResult) -> Refusal:
    _ = ctx._
    notice = states.Notice(
        "warning",
        _("This entry was withdrawn in the meantime."),
        _("Your text is still here."),
        _("Save it as a new entry if you still want it."),
        result.correlation_id,
    )
    return Refusal(404, {}, notice)


@router.get("/memory/teams/{team}/entries/{entry_id}/withdraw")
async def entry_withdraw_page(request: Request, team: str, entry_id: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    entry = _entry_in(scope, entry_id)
    if entry is None:
        return not_found_page(request)
    _ = ctx._
    sentence = (
        _("“%(entry)s” no longer counts for %(team)s once a second person approved it.")
        if scope.four_eyes
        else _("“%(entry)s” no longer counts for %(team)s. The history keeps it.")
    )
    return deletion_dialog(
        ctx,
        f"{team_page(team)}/entries/{entry_id}/withdraw",
        title=_("Withdraw the entry?"),
        sentence=sentence % {"entry": entry.text, "team": scope.team.name},
        back=(scope.team.name, team_page(team)),
        above=[(_("Team and company"), SHARED)],
        submit=_("Withdraw"),
        etag=entry.etag,
    )


@router.post("/memory/teams/{team}/entries/{entry_id}/withdraw")
async def entry_withdraw(request: Request, team: str, entry_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None or not pm.valid_scope(team):
        return not_found_page(request)
    values = await read_form(request, ctx.session, CONFIRM_FIELDS, addon.FIELD_MAX)
    if isinstance(values, Response):
        return values
    if not pm.valid_id(entry_id):
        return not_found_page(request)
    etag = values.get("_etag", "")
    if not memory.ETAG.match(etag):
        return bad_request(ctx)
    if values.get("_confirmed") != "yes":
        return RedirectResponse(request.url.path, 303)
    key = form_key(values.get("_idempotency", ""))
    result = await ctx.service.shared_withdraw(team, entry_id, etag, key)
    if result.status == "step_up":
        return step_up(ctx, team_page(team))
    _ = ctx._
    if result.status == "ok":
        text = (
            _arrived(ctx)
            if result.pending is None
            else _("Handed in. It counts once a second person approved it.")
            if result.pending
            else _("Withdrawn. No model reads it any more.")
        )
        return done(ctx, team_page(team), text)
    return await _refused_in(ctx, team, result)


async def _refused_in(ctx: Ctx, team: str, result: WriteResult) -> Response:
    refused = refusal(ctx, result, shared=True)
    notice = plain_notice(ctx, refused)
    return await _scope_page(ctx, team, status_code=refused.status, notice=notice)


@router.get("/memory/teams/{team}/entries/{entry_id}/history")
async def history_page(request: Request, team: str, entry_id: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    read = await ctx.service.history(team, entry_id)
    if read.status in ("missing", "forbidden"):
        return not_found_page(request)
    if read.value is None:
        return await _scope_page(ctx, team, status_code=503, notice=down(ctx))
    _, me = ctx._, ctx.session.sub

    def by(v: pm.Version) -> str:
        if v.author is None:
            if v.entry.gathered_until is not None:
                return _("came about by itself")
            return _("by a person whose data was erased")
        return _("by you") if v.author == me else _("by another person")

    def approved(sub: str) -> str:
        return _("approved by you") if sub == me else _("approved by another person")

    return show(
        ctx,
        "memory_history.html",
        f"{team_page(team)}/entries/{entry_id}/history",
        title=_("History"),
        crumbs=[(_("Team and company"), SHARED), (scope.team.name, team_page(team))],
        back=team_page(team),
        team=scope.team.name,
        rows=[
            {
                **_entry_row(ctx, v.entry),
                "version": v.entry.version,
                "withdrawn": v.withdrawn,
                "at": day(ctx, v.entry.at),
                "by": by(v),
                "approved": approved(v.approved_by) if v.approved_by else "",
            }
            for v in read.value
        ],
    )


# -- what waits for a decision ----------------------------------------------------------


def _waiting_in(scope: pm.Scope, item_id: str) -> pm.Suggestion | None:
    return next((s for s in scope.suggestions if s.id == item_id), None)


@router.get("/memory/teams/{team}/suggestions/{item_id}")
async def decide_page(request: Request, team: str, item_id: str) -> Response:
    """An idea of a member as a form that may still change it; a change of another
    editor as it is, old beside new, to approve."""
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    waiting = _waiting_in(scope, item_id)
    if waiting is None:
        return not_found_page(request)
    page = f"{team_page(team)}/suggestions/{item_id}"
    if waiting.source != "change":
        draft = draft_of(ctx, page)
        typed = _typed(draft) if draft else _shown_values(waiting)
        key = draft.get("_idempotency", "") if draft else ""
        return _editor_form(
            ctx, scope, page, typed, mode="accept", key=key, contested=waiting.contested
        )
    if waiting.mine:
        return not_found_page(request)
    return _approve_page(ctx, scope, waiting)


def _approve_page(ctx: Ctx, scope: pm.Scope, waiting: pm.Suggestion) -> Response:
    _ = ctx._
    team = team_page(scope.team.id)
    return show(
        ctx,
        "memory_approve.html",
        f"{team}/suggestions/{waiting.id}",
        title=_("Approve the change"),
        crumbs=[(_("Team and company"), SHARED), (scope.team.name, team)],
        team=scope.team.name,
        row=_waiting_row(ctx, scope, waiting),
        effect=_(
            "Counts at once: models read it in every conversation of everyone in %(team)s and in "
            "the groups below it."
        )
        % {"team": scope.team.name}
        if not waiting.withdraws
        else _("The entry no longer counts for %(team)s from then on.") % {"team": scope.team.name},
        action=f"{team}/suggestions/{waiting.id}/approve",
        back=team,
        key=str(uuid.uuid4()),
    )


@router.post("/memory/teams/{team}/suggestions/{item_id}")
async def accept(request: Request, team: str, item_id: str) -> Response:
    """Take the idea of a member, with the values of the form."""
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    values = await read_form(request, ctx.session, SHARED_FIELDS, FIELD_MAX)
    if isinstance(values, Response):
        return values
    if not pm.valid_id(item_id):
        return not_found_page(request)
    page, typed = f"{team_page(team)}/suggestions/{item_id}", _typed(values)
    key = form_key(values.get("_idempotency", ""))
    waiting = _waiting_in(scope, item_id)
    contested = waiting is not None and waiting.contested
    sent, errors = _values(values, full=True)
    if errors:
        refused = Refusal(422, typed_errors(errors, ctx._))
        return _editor_form(
            ctx,
            scope,
            page,
            typed,
            mode="accept",
            key=key,
            refused=refused,
            contested=contested,
        )
    result = await ctx.service.accept(team, item_id, sent, key)
    if result.status == "step_up":
        return step_up(ctx, page, values)
    if result.status == "ok":
        return _saved(ctx, team, result)
    if result.code in GONE:
        return await _refused_in(ctx, team, result)
    again = "" if result.status == "conflict" else key
    refused = refusal(ctx, result, shared=True)
    return _editor_form(
        ctx,
        scope,
        page,
        typed,
        mode="accept",
        key=again,
        refused=refused,
        contested=contested,
    )


@router.post("/memory/teams/{team}/suggestions/{item_id}/approve")
async def approve(request: Request, team: str, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None or not pm.valid_scope(team):
        return not_found_page(request)
    key = await _key_of(ctx, item_id)
    if isinstance(key, Response):
        return key
    result = await ctx.service.accept(team, item_id, None, key)
    if result.status == "step_up":
        return step_up(ctx, team_page(team))
    if result.status == "ok":
        return done(ctx, team_page(team), ctx._("Approved. It counts from the next message on."))
    return await _refused_in(ctx, team, result)


@router.get("/memory/teams/{team}/suggestions/{item_id}/reject")
async def reject_page(request: Request, team: str, item_id: str) -> Response:
    opened = await _opened(request, team)
    if isinstance(opened, Response):
        return opened
    ctx, scope = opened
    waiting = _waiting_in(scope, item_id)
    if waiting is None:
        return not_found_page(request)
    _ = ctx._
    return deletion_dialog(
        ctx,
        f"{team_page(team)}/suggestions/{item_id}/reject",
        title=_("Reject the suggestion?"),
        sentence=_("“%(entry)s” is removed from the list. Nothing changes for %(team)s.")
        % {"entry": waiting.text, "team": scope.team.name},
        back=(scope.team.name, team_page(team)),
        above=[(_("Team and company"), SHARED)],
        submit=_("Reject"),
    )


@router.post("/memory/teams/{team}/suggestions/{item_id}/reject")
async def reject(request: Request, team: str, item_id: str) -> Response:
    ctx = open_memory(request)
    if ctx is None or not pm.valid_scope(team):
        return not_found_page(request)
    key = await _key_of(ctx, item_id)
    if isinstance(key, Response):
        return key
    result = await ctx.service.reject(team, item_id, key)
    if result.status == "step_up":
        return step_up(ctx, team_page(team))
    if result.status == "ok":
        return done(ctx, team_page(team), ctx._("Rejected. Nothing changes."))
    return await _refused_in(ctx, team, result)
