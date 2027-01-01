"""States of a page (MF-08) and the messages for the answers of the modules (MF-09).

The fixed sentences come from the kit (`states`, `patterns`, the consequence
list and the code catalogue), so a stopped module reads the same in every
module; the area adds only the rows of MF-09 the kit has no text for. A
module's own text is never shown as a message. Every message of a write
names, as its third part, the correlation id the area sent with the call.

The undo window is the kit's (RE-73: one value in all modules, equal to the
validity of `undo_token`); the server decides by it, the page only shows it.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from papaia_kit.errors import consequence_text, load_catalog
from papaia_kit.ui.formats import format_moment
from papaia_kit.ui.messages import UNDO_WINDOW_S, load_texts, text

from app.core.clock import offset_note

if TYPE_CHECKING:
    from app.core.modules import WriteResult

# Until the person's own time zone is read from `prefs` (MF-11), times are
# shown in the installation's zone.
UNDO_WINDOW_MS = UNDO_WINDOW_S * 1000
# The code whose "what to do" fits every stopped or broken module.
UPSTREAM_CODE = "PK-UPSTREAM-001"
RETRY_MINUTES_MAX = 24 * 60


def now() -> float:
    return time.time()


def within_window(at: float) -> bool:
    """A take-back recorded at `at` is still possible."""
    return 0 <= now() - at <= UNDO_WINDOW_S


@dataclass(frozen=True)
class Notice:
    """A message in up to three parts (pattern 8), or a status line (patterns 3, 4)."""

    kind: str  # error | warning | success | info
    what: str
    consequence: str = ""
    todo: str = ""
    correlation_id: str = ""

    @property
    def alert(self) -> bool:
        return self.kind in ("error", "warning")


@dataclass(frozen=True)
class Receipt:
    """Pattern 4 receipt: "Ausgeführt am <time>. Kennung: <id>", split around the time."""

    before: str
    iso: str
    stamp: str
    between: str
    correlation_id: str


def reference_label(lang: str) -> str:
    return load_catalog().reference_label[lang]


def _consequence(lang: str, key: str) -> str:
    return consequence_text(lang, key, {}) or ""


def stopped(lang: str, module: str, *, writing: bool, correlation_id: str = "") -> Notice:
    """MF-08 "Nicht erreichbar": timeout, 5xx, an answer too large or outside the contract."""
    return Notice(
        "error",
        text("states", lang, "stopped.text", module=module),
        _consequence(lang, "not_saved" if writing else "no_values"),
        load_catalog().texts[lang][UPSTREAM_CODE].todo,
        correlation_id,
    )


def partial(lang: str, module: str) -> str:
    """The line of a stopped module on the overview (MF-45): no values, nothing changed."""
    parts = (
        text("states", lang, "stopped.text", module=module),
        _consequence(lang, "no_values"),
        _consequence(lang, "not_changed"),
    )
    return " ".join(p for p in parts if p)


def partial_consequence(lang: str) -> str:
    """What a stopped module's card on the overview adds to the kit's line
    "<Modul> ist gerade nicht erreichbar.": no values, nothing changed (MF-45)."""
    parts = (_consequence(lang, "no_values"), _consequence(lang, "not_changed"))
    return " ".join(p for p in parts if p)


def not_found(lang: str) -> tuple[str, str, str]:
    """Title and the two sentences of "Nicht gefunden oder nicht erlaubt" (MF-08, ME-32)."""
    return (
        text("states", lang, "not_found.title"),
        text("states", lang, "not_found.text"),
        text("states", lang, "not_found.todo"),
    )


def pattern(lang: str, key: str, **values: str) -> str:
    return text("patterns", lang, key, **values)


def _minutes(seconds: int | None) -> str:
    if seconds is None:
        return "1"
    return str(min(RETRY_MINUTES_MAX, max(1, -(-seconds // 60))))


def for_write(
    result: WriteResult, lang: str, module: str, _: Callable[[str], str]
) -> Notice | None:
    """MF-09: the message of a refused write; None for the answers with their own page."""
    cid = result.correlation_id
    status = result.status
    if status in ("unreachable", "refused"):
        return stopped(lang, module, writing=True, correlation_id=cid)
    if status == "maintenance":
        return Notice(
            "error",
            _("%(module)s is being backed up right now.") % {"module": module},
            _consequence(lang, "not_saved"),
            _("Try again in a minute."),
            cid,
        )
    if status == "rate_limited":
        return Notice(
            "warning",
            _("You sent too many requests in a short time."),
            _consequence(lang, "not_executed"),
            _("Try again in %(minutes)s minutes.") % {"minutes": _minutes(result.retry_after)},
            cid,
        )
    if status == "undo_expired":
        return undo_expired(lang, _, cid)
    if status == "stale":
        return Notice(
            "warning",
            _("These settings were changed elsewhere in the meantime."),
            _consequence(lang, "not_saved"),
            _("Check the current version below and change it again."),
            cid,
        )
    return None


def undo_expired(lang: str, _: Callable[[str], str], correlation_id: str = "") -> Notice:
    return Notice(
        "warning",
        _("Undo is no longer possible, the time is up."),
        _consequence(lang, "change_kept"),
        _("Change the value by hand if needed."),
        correlation_id,
    )


def no_access(
    lang: str,
    _: Callable[[str], str],
    contact: str,
    *,
    writing: bool,
    correlation_id: str = "",
) -> Notice:
    """The settings service does not let the area in (the provider refuses the token
    exchange, for example while the pairing waits for approval): trying again later
    does not help, the contact point can set it up."""
    return Notice(
        "error",
        _("My area has no access to the settings service yet."),
        _consequence(lang, "not_saved" if writing else "no_values"),
        _("Ask %(contact)s to set up the access of My area to the settings service.")
        % {"contact": contact},
        correlation_id,
    )


def sign_in_down(_: Callable[[str], str], contact: str) -> Notice:
    """MF-08 last row (ME-43-A3): the sign-in service does not answer."""
    return Notice(
        "error",
        _("Sign-in is unreachable right now, so you cannot open My area at the moment."),
        "",
        _("Try again in a few minutes. If this persists, contact %(contact)s.")
        % {"contact": contact},
    )


def receipt(lang: str, correlation_id: str, at: float | None = None, *, time_zone: str) -> Receipt:
    """Pattern 4 receipt of a write, the time as pattern 9 of kind "log"."""
    done = dt.datetime.fromtimestamp(now() if at is None else at, dt.UTC)
    moment = format_moment(done, kind="log", lang=lang, time_zone=time_zone)
    template = load_texts("patterns", lang)["receipt"]
    before, _, rest = template.partition("{time}")
    between = rest.replace("{id}", "")
    stamp = moment.stamp + offset_note(done, time_zone)
    return Receipt(before, moment.iso, stamp, between, correlation_id)
