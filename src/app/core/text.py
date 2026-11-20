"""Plain text from declarations and module answers (concept 3.1).

Texts are per language, bounded (title 80, hint 300 characters) and free of
control characters, including the bidirectional overrides that can make a text
read differently from what it is. Autoescape in the templates does the rest:
nothing here is ever marked safe.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

LANGS = ("de", "en")
TITLE_MAX = 80
HINT_MAX = 300

# Cc (controls), Cf (format: bidi overrides, zero-width), Co, Cs, Cn.
_STRIP = {"Cc", "Cf", "Co", "Cs", "Cn"}
_SPACE = re.compile(r"\s+")


class TextError(ValueError):
    pass


def clean(value: str) -> str:
    kept = "".join(ch for ch in value if unicodedata.category(ch) not in _STRIP or ch == " ")
    return _SPACE.sub(" ", kept).strip()


def localized(raw: object, limit: int, *, required: bool = True) -> dict[str, str]:
    """A checked {de, en} text; a missing language takes the other one."""
    if raw is None and not required:
        return {}
    if not isinstance(raw, Mapping):
        raise TextError("text must be a mapping of languages")
    out: dict[str, str] = {}
    for lang in LANGS:
        value = raw.get(lang)
        if value is None:
            continue
        if not isinstance(value, str):
            raise TextError(f"text in {lang} must be a string")
        text = clean(value)
        if len(text) > limit:
            raise TextError(f"text in {lang} longer than {limit}")
        if text:
            out[lang] = text
    if not out:
        if required:
            raise TextError("text missing")
        return {}
    for lang in LANGS:
        out.setdefault(lang, next(iter(out.values())))
    return out


def pick(text: Mapping[str, str], lang: str) -> str:
    if not text:
        return ""
    return text.get(lang) or next(iter(text.values()))
