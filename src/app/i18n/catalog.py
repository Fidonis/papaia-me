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


def entries(lang: str) -> dict[str, str]:
    po = LOCALE_DIR / lang / "LC_MESSAGES" / "messages.po"
    with po.open("rb") as f:
        catalog = read_po(f, locale=lang)
    return {str(m.id): str(m.string) for m in catalog if m.id}
