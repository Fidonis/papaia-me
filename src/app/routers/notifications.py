"""The page "Benachrichtigungen" (`/notifications`, MF-12, ME-07, PLT-84).

One group of the core service `prefs` with one "Speichern": preferred
channel, fallback channel, fallback delay, quiet hours and time zone. The page
works as a plain form without script (concept 3.4): the order of the channels
moves with form buttons, a save puts the five fields with the ETag the form
was built from, a conflict (412) shows the current values, and "Rückgängig"
writes the previous values back within the kit's window (MF-21). A channel
the operator switched off is shown greyed out and cannot be chosen; when the
stored preferred channel is off, a hint at the top names the channel messages
take instead (ME-07-A7). Below the form, one button per available channel
asks the owner of the channel for a test message (ME-07-A8, `POST
/notifications/test`): mail through `prefs`, the chat window through the
assistant. The receipt or the error is shown at that channel. Delivery itself
is not part of this page.

When the provider refuses the area's token exchange for `papaia-prefs` (the
pairing waits for approval), the page says the area has no access yet and
names the contact point (403 for a save or a test, nothing sent) instead of
asking to try again later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from papaia_kit.correlation import new_correlation_id

from app.auth.csrf import csrf_ok
from app.auth.session import Session
from app.core import notifications as prefs
from app.core import states
from app.core.channel_test import CHANNELS as TEST_CHANNELS
from app.core.channel_test import ChannelTester, Outcome
from app.core.modules import ETAG, WriteResult
from app.core.states import Notice
from app.forms import error_text
from app.web import (
    contact_name,
    error_page,
    keep_from,
    lang_of,
    not_found_page,
    render,
    require_session,
    translator,
)
from prefs import model

log = logging.getLogger(__name__)
PAGE = "/notifications"
TEST_PAGE = "/notifications/test"
# The flash entry of a sent test message (shown once, at its channel).
TEST_KEY = "prefs/channel-test"
TEST_STATUS = {
    "rate_limited": 429,
    "down": 502,
    "no_address": 409,
    "refused": 409,
    "no_access": 403,
}
WRITE_STATUS = {"unreachable": 503, "rate_limited": 429, "invalid": 422, "no_access": 403}

router = APIRouter()


def _client(request: Request) -> prefs.PrefsClient:
    client: prefs.PrefsClient = request.app.state.prefs
    return client


def _tester(request: Request) -> ChannelTester:
    tester: ChannelTester = request.app.state.channel_tests
    return tester


class _Ask:
    """Marker: the page reads the channel states from `prefs` itself."""


ASK = _Ask()


def _form(raw: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for key, value in raw.multi_items():
        # A file in place of a value counts as a field the form does not have.
        out.setdefault(key, []).append(value if isinstance(value, str) else "\x00" * 300)
    return out


def _store_name(_: Callable[[str], str]) -> str:
    return _("The preference store")


def _errors(errors: dict[str, str], _: Callable[[str], str]) -> dict[str, str]:
    own = {
        "fallback_same": _(
            "Choose a channel other than the preferred channel or “No fallback channel”."
        ),
        "no_days": _("Choose at least one day."),
        "same_times": _("Start and end must not be the same."),
        "channel_disabled": _("Switched off by the administration. Choose another channel."),
    }
    return {key: own.get(code) or error_text(code, None, _) for key, code in errors.items()}


def _missing(
    request: Request,
    loaded_state: str,
    lang: str,
    _: Callable[[str], str],
    *,
    writing: bool,
    correlation_id: str = "",
) -> Notice:
    """Why the page has no values of `prefs`: no access for the area, or not reached."""
    if loaded_state == "no_access":
        contact = contact_name(request, lang)
        return states.no_access(lang, _, contact, writing=writing, correlation_id=correlation_id)
    return states.stopped(lang, _store_name(_), writing=writing, correlation_id=correlation_id)


def _channel_notice(
    values: dict[str, Any] | None,
    disabled: frozenset[str],
    titles: dict[str, str],
    _: Callable[[str], str],
) -> str | None:
    """The hint when the stored preferred channel is switched off (ME-07-A7)."""
    if not values or values.get("preferred_channel") not in disabled:
        return None
    channel = titles[values["preferred_channel"]]
    effective = model.effective_channel(values, disabled)
    if effective in titles:
        return _(
            "Your preferred channel “%(channel)s” is switched off. Until you choose another "
            "one, messages arrive through %(effective)s."
        ) % {"channel": channel, "effective": titles[effective]}
    return _(
        "Your preferred channel “%(channel)s” is switched off. Until you choose another "
        "one, messages arrive only under “My tasks” and in the list “Reminders”."
    ) % {"channel": channel}


async def _page(
    request: Request,
    session: Session,
    loaded: prefs.Preferences,
    *,
    status_code: int = 200,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
    form_etag: str | None = None,
    notice: Notice | None = None,
    outcome: dict[str, Any] | None = None,
    channel_states: frozenset[str] | None | _Ask = ASK,
    test: tuple[str, Notice] | None = None,
) -> Response:
    lang = lang_of(request, session)
    _ = translator(request)
    shown = values if values is not None else loaded.values
    writable = loaded.state == "ok"
    state_notice = None
    if loaded.state != "ok" and not (notice and notice.alert):
        state_notice = _missing(request, loaded.state, lang, _, writing=False)
    texts = _errors(errors or {}, _)
    channel_titles = {"chat_window": _("Conversation with Assistant"), "mail": _("Email")}
    known: frozenset[str] | None = None
    if loaded.state == "ok":
        if isinstance(channel_states, _Ask):
            known = await _client(request).channel_states(session)
        else:
            known = channel_states
    # Without the states every option stays open: prefs refuses a switched-off channel.
    disabled = known or frozenset()
    offered = _tester(request).offered(known)
    order = []
    if shown is not None:
        for channel in (shown.get("preferred_channel"), shown.get("fallback_channel")):
            if channel in channel_titles:
                order.append({"value": channel, "title": channel_titles[channel]})
    summary = [
        {"href": "#" + key.replace(".", "-"), "text": text} for key, text in texts.items() if key
    ]
    if "" in texts:
        summary.append({"href": "", "text": texts[""]})
    return render(
        request,
        "notifications.html",
        session,
        status_code,
        values=shown,
        writable=writable,
        errors=texts,
        error_summary=summary,
        channels=[(c, channel_titles[c], c in disabled) for c in prefs.CHANNELS],
        channel_notice=_channel_notice(loaded.values, disabled, channel_titles, _),
        fallback_after=prefs.FALLBACK_AFTER,
        days=list(
            zip(
                prefs.DAYS,
                (_("Mon"), _("Tue"), _("Wed"), _("Thu"), _("Fri"), _("Sat"), _("Sun")),
                strict=True,
            )
        ),
        zones=prefs.time_zones(lang),
        order=order,
        message=notice,
        outcome=outcome,
        state_notice=state_notice,
        form_etag=form_etag or loaded.etag or "",
        test_channels=[
            (c, _("Send a test message by %(channel)s") % {"channel": channel_titles[c]})
            for c in offered
        ],
        test_channel=test[0] if test else None,
        test_notice=test[1] if test else None,
    )


def _outcome(session: Session, flash: object, lang: str, _: Callable[[str], str]) -> Any:
    if not isinstance(flash, dict):
        return None
    kind = flash.get("kind")
    undo = None
    previous = session.undo.get(prefs.KEY)
    if kind == "saved" and previous is not None and states.within_window(previous[1]):
        undo = {"action": PAGE, "label": states.pattern(lang, "undo")}
    text = {
        "saved": _("Saved. Applies in all modules within 5 minutes at the latest."),
        "undone": states.pattern(lang, "undone"),
    }.get(str(kind), "")
    return {"text": text, "undo": undo, "receipt": None}


@router.get(PAGE)
async def notifications_page(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    loaded = await _client(request).read(session)
    if loaded.state == "forbidden":
        return not_found_page(request)
    flash = session.flash.pop(prefs.KEY, None)
    sent = session.flash.pop(TEST_KEY, None)
    test = None
    if isinstance(sent, dict) and sent.get("channel") in TEST_CHANNELS:
        test = (str(sent["channel"]), Notice("success", _test_texts(_)["sent"]))
    return await _page(
        request,
        session,
        loaded,
        outcome=_outcome(session, flash, lang_of(request, session), _),
        test=test,
    )


@router.post(PAGE)
async def notifications_save(request: Request) -> Response:  # noqa: PLR0911
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = _form(await request.form())
    if not csrf_ok(request, session, (form.get("csrf_token") or [""])[-1]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    try:
        prefs.check_names(form)
    except prefs.FormRefusedError:
        return error_page(request, 400, _("Error"), _("The request failed."))
    client = _client(request)
    loaded = await client.read(session)
    if loaded.state == "forbidden":
        return not_found_page(request)
    if loaded.state != "ok" or loaded.values is None or loaded.etag is None:
        # Saving is closed while the store is stopped (ME-43-A1); the id is logged.
        correlation_id = new_correlation_id()
        log.info(
            "me.write_refused module=prefs state=%s correlation_id=%s", loaded.state, correlation_id
        )
        if loaded.state == "no_access":
            client.refuse_write(session, correlation_id)
        notice = _missing(
            request, loaded.state, lang, _, writing=True, correlation_id=correlation_id
        )
        status_code = 403 if loaded.state == "no_access" else 503
        return await _page(request, session, loaded, status_code=status_code, notice=notice)
    # Read once per request; the checks below and the page shown again use the same states.
    disabled = await client.disabled(session)
    form = prefs.keep_switched_off(form, loaded.values, disabled)
    action = (form.get("_action") or ["save"])[-1]
    typed = prefs.submitted(form)
    # The version the page showed, also for an undo; without one nothing is written.
    etag = (form.get("_etag") or [""])[-1]
    if not ETAG.fullmatch(etag):
        stale = WriteResult("stale")
        return await _refused(
            request, session, loaded=loaded, result=stale, typed=typed, etag=loaded.etag
        )

    if action.startswith("move:"):
        parts = action.split(":")
        if len(parts) == 3 and parts[2] in ("up", "down"):  # noqa: PLR2004
            typed = prefs.move(typed, parts[1], parts[2])
        return await _page(
            request,
            session,
            loaded,
            values=typed,
            form_etag=etag,
            notice=Notice("info", _("Order changed, not saved yet.")),
            channel_states=disabled,
        )
    if action == "undo":
        previous = session.undo.get(prefs.KEY)
        if previous is None:
            return await _page(
                request,
                session,
                loaded,
                status_code=409,
                notice=Notice("info", _("There is nothing to undo.")),
                channel_states=disabled,
            )
        if not states.within_window(previous[1]):
            # MF-21: past the window the server writes nothing, whatever the page shows.
            session.undo.pop(prefs.KEY, None)
            return await _page(
                request,
                session,
                loaded,
                status_code=409,
                notice=states.undo_expired(lang, _),
                channel_states=disabled,
            )
        values = dict(previous[0])
        typed = dict(loaded.values)
    elif action == "save":
        values, errors = prefs.parse_form(form)
        if not errors:
            # A newly chosen channel the operator switched off (ME-07-A7); prefs decides too.
            errors = prefs.switched_off(loaded.values, values, disabled)
        if errors:
            return await _page(
                request,
                session,
                loaded,
                status_code=422,
                values=typed,
                errors=errors,
                form_etag=etag,
                channel_states=disabled,
            )
    else:
        return error_page(request, 400, _("Error"), _("The request failed."))

    result = await client.write(session, values, etag)
    if result.status == "ok":
        if action == "undo":
            session.undo.pop(prefs.KEY, None)
            session.flash[prefs.KEY] = {"kind": "undone"}
        else:
            session.undo[prefs.KEY] = (dict(loaded.values), states.now())
            session.flash[prefs.KEY] = {"kind": "saved"}
        return RedirectResponse(keep_from(request, PAGE), 303)
    return await _refused(request, session, loaded=loaded, result=result, typed=typed, etag=etag)


async def _refused(
    request: Request,
    session: Session,
    *,
    loaded: prefs.Preferences,
    result: WriteResult,
    typed: dict[str, Any],
    etag: str,
) -> Response:
    lang = lang_of(request, session)
    _ = translator(request)
    if result.status == "forbidden":
        return not_found_page(request)
    if result.status == "invalid":
        return await _page(
            request,
            session,
            loaded,
            status_code=422,
            values=typed,
            errors=result.errors,
            form_etag=etag,
        )
    if result.status == "no_access":
        notice = _missing(
            request, "no_access", lang, _, writing=True, correlation_id=result.correlation_id
        )
    else:
        notice = states.for_write(result, lang, _store_name(_), _) or states.stopped(
            lang, _store_name(_), writing=True, correlation_id=result.correlation_id
        )
    if result.status == "stale":
        # The current values, read again; the person changes them once more.
        fresh = await _client(request).read(session)
        return await _page(request, session, fresh, status_code=409, notice=notice)
    return await _page(
        request,
        session,
        loaded,
        status_code=WRITE_STATUS.get(result.status, 502),
        values=typed,
        form_etag=etag,
        notice=notice,
    )


# -- "Testnachricht senden" (ME-07-A8) ----------------------------------------------------

TEST_NAMES = frozenset({"csrf_token", "channel"})


def _test_texts(_: Callable[[str], str]) -> dict[str, str]:
    return {
        "sent": _("Test message sent. It should arrive within a minute."),
        "nothing_sent": _("Nothing was sent."),
        "todo": _("Try again later or choose another preferred channel."),
        "mail_down": _("The test message could not be sent because the mail exit does not answer."),
        "chat_down": _("The test message could not be sent because Assistant does not answer."),
        "no_address": _(
            "The test message could not be sent because your account has no confirmed email "
            "address."
        ),
        "no_address_todo": _(
            "Confirm your email address in your account or choose another preferred channel."
        ),
        "refused": _(
            "The test message could not be sent because this channel is not available to you."
        ),
        "refused_todo": _("Choose another preferred channel."),
        "no_access": _("My area has no access to the settings service yet."),
    }


def _test_notice(
    channel: str, outcome: Outcome, lang: str, _: Callable[[str], str], contact: str
) -> Notice:
    """The message at the channel (MF-09): receipt, limit, or what failed and what to do."""
    texts = _test_texts(_)
    cid = outcome.correlation_id
    if outcome.status == "no_access":
        todo = _("Ask %(contact)s to set up the access of My area to the settings service.") % {
            "contact": contact
        }
        return Notice("error", texts["no_access"], texts["nothing_sent"], todo, cid)
    if outcome.status == "sent":
        return Notice("success", texts["sent"])
    if outcome.status == "rate_limited":
        limited = WriteResult("rate_limited", correlation_id=cid, retry_after=outcome.retry_after)
        return states.for_write(limited, lang, "", _) or Notice("warning", texts["nothing_sent"])
    if outcome.status == "no_address":
        return Notice(
            "error", texts["no_address"], texts["nothing_sent"], texts["no_address_todo"], cid
        )
    if outcome.status == "refused":
        return Notice("error", texts["refused"], texts["nothing_sent"], texts["refused_todo"], cid)
    down = texts["mail_down"] if channel == "mail" else texts["chat_down"]
    return Notice("error", down, texts["nothing_sent"], texts["todo"], cid)


@router.post(TEST_PAGE)
async def notifications_test(request: Request) -> Response:
    session = require_session(request)
    _ = translator(request)
    lang = lang_of(request, session)
    form = _form(await request.form())
    if not csrf_ok(request, session, (form.get("csrf_token") or [""])[-1]):
        return error_page(
            request, 403, _("Request refused"), _("The form has expired. Please reload the page.")
        )
    channel = (form.get("channel") or [""])[-1]
    if (
        set(form) != TEST_NAMES
        or any(len(values) != 1 for values in form.values())
        or channel not in TEST_CHANNELS
    ):
        return error_page(request, 400, _("Error"), _("The request failed."))
    client = _client(request)
    loaded = await client.read(session)
    if loaded.state == "forbidden":
        return not_found_page(request)
    known = await client.channel_states(session) if loaded.state == "ok" else None
    tester = _tester(request)
    contact = contact_name(request, lang)
    if channel not in tester.offered(known):
        # Not offered (switched off, no assistant, no access, or prefs cannot tell):
        # nothing is called.
        refused = tester.refuse(
            session, channel, down=known is None, no_access=loaded.state == "no_access"
        )
        return await _page(
            request,
            session,
            loaded,
            status_code=TEST_STATUS[refused.status],
            notice=_test_notice(channel, refused, lang, _, contact),
            channel_states=known,
        )
    outcome = await tester.send(session, channel)
    if outcome.status == "sent":
        session.flash[TEST_KEY] = {"channel": channel}
        return RedirectResponse(keep_from(request, PAGE), 303)
    return await _page(
        request,
        session,
        loaded,
        status_code=TEST_STATUS.get(outcome.status, 502),
        channel_states=known,
        test=(channel, _test_notice(channel, outcome, lang, _, contact)),
    )
