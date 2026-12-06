"""One sentence per group for the start page (concept 3.4, sketch in section 11).

The sentence is built from the declaration and the module's values only:
"E-Mail, dann Gespräch mit Assistant. Ruhezeiten einhalten: an. Einmal täglich
gesammelt." Free text values are shortened; values of the data class
`special` are never repeated here.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.core.fields import editable
from app.core.modules import GroupView
from app.core.registry import Field
from app.core.text import pick

MAX_PARTS = 4
TEXT_PREVIEW = 40


def _option_title(f: Field, value: str, lang: str) -> str:
    for o in f.options or ():
        if o.value == value:
            return pick(o.title, lang)
    return value


def _part(f: Field, value: Any, lang: str, _: Callable[[str], str]) -> str | None:  # noqa: PLR0911
    title = pick(f.title, lang)
    if value is None or value in ("", []):
        return None
    t = f.type
    if t == "boolean":
        return f"{title}: {_('on') if value else _('off')}"
    if t == "person":
        # The id says nothing to a person; the module names it on the group page.
        return None
    if t == "choice":
        return _option_title(f, value, lang)
    if t == "ordered_multi_choice":
        return _(", then ").join(_option_title(f, v, lang) for v in value)
    if t == "multi_choice":
        return f"{title}: " + ", ".join(_option_title(f, v, lang) for v in value)
    if t == "integer":
        return f"{title}: {value}"
    if f.content:
        # Content of the person (notes for a model, a memory) stays on the group page.
        return None
    if t in ("text", "multiline_text"):
        text = " ".join(str(value).split())
        short = text if len(text) <= TEXT_PREVIEW else text[: TEXT_PREVIEW - 1] + "…"
        return f"{title}: {short}"
    if t == "time_range":
        return f"{title}: {value['start']}–{value['end']}"
    if t == "date":
        return f"{title}: {value}"
    return None


def sentence(view: GroupView, lang: str, _: Callable[[str], str]) -> str:
    if view.state != "ok":
        return ""
    if view.group.collection:
        active = [i for i in view.items or [] if i.state == "active"]
        if not view.items:
            return _("No entries.")
        if len(active) == 1:
            return _("One active entry.")
        return _("%(n)s active entries.") % {"n": len(active)}
    if view.group.data_class == "special":
        return _("Set. Open to see the values.")
    parts: list[str] = []
    for f in view.fields:
        if not editable(f):
            continue
        part = _part(f, (view.values or {}).get(f.key), lang, _)
        if part:
            parts.append(part)
        if len(parts) == MAX_PARTS:
            break
    if not parts:
        return _("Nothing set yet.")
    return ". ".join(parts) + "."
