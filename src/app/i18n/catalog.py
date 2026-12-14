"""gettext catalogues, compiled in memory from `locale/<lang>/LC_MESSAGES/messages.po`.

English is the source language and needs no catalogue.
"""

from __future__ import annotations

import gettext
import io
from functools import cache
from pathlib import Path

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

LOCALE_DIR = Path(__file__).resolve().parent.parent / "locale"
SOURCE = "en"


def languages() -> list[str]:
    found = [p.name for p in LOCALE_DIR.iterdir() if (p / "LC_MESSAGES/messages.po").is_file()]
    return sorted({SOURCE, *found})


@cache
def _translations(lang: str) -> gettext.NullTranslations:
    po = LOCALE_DIR / lang / "LC_MESSAGES" / "messages.po"
    if lang == SOURCE or not po.is_file():
        return gettext.NullTranslations()
    with po.open("rb") as f:
        catalog = read_po(f, locale=lang)
    buf = io.BytesIO()
    write_mo(buf, catalog)
    buf.seek(0)
    return gettext.GNUTranslations(buf)


def translate(text: str, lang: str) -> str:
    return _translations(lang).gettext(text)


def translate_plural(singular: str, plural: str, n: int, lang: str) -> str:
    return _translations(lang).ngettext(singular, plural, n)


def entries(lang: str) -> dict[str, str]:
    """Every source text with its translation; a message with plural forms gives its
    singular and its plural, each with the matching form."""
    po = LOCALE_DIR / lang / "LC_MESSAGES" / "messages.po"
    with po.open("rb") as f:
        catalog = read_po(f, locale=lang)
    out: dict[str, str] = {}
    for m in catalog:
        if not m.id:
            continue
        if isinstance(m.id, tuple | list):
            forms = list(m.string) if isinstance(m.string, tuple | list) else [m.string]
            for source, text in zip(m.id, [*forms, *forms[-1:]], strict=False):
                out[str(source)] = str(text or "")
        else:
            out[str(m.id)] = str(m.string)
    return out
