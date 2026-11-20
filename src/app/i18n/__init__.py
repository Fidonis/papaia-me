"""Language of a request: the person's choice, else the token's `locale`, else German.

English is the source language of the messages; German is the default of the
area (concept 3.4). Only languages with a catalogue (and English) are offered.
"""

from __future__ import annotations

from collections.abc import Callable

from app.i18n.catalog import languages, translate

LANGS = ("de", "en")


def choose(choice: str | None, token_locale: str | None, default: str) -> str:
    for candidate in (choice, (token_locale or "")[:2].lower(), default):
        if candidate in LANGS and candidate in languages():
            return candidate
    return "de"


def gettext_for(lang: str) -> Callable[[str], str]:
    def _(text: str) -> str:
        return translate(text, lang)

    return _
