"""Checks that no token stands in a URL, a page or a log (PLT-29-A2).

A token is either a parameter with a token name (`access_token`, `id_token`,
`refresh_token`, `token`, `logout_token`, any case, even when empty), a JWT in
compact form (JWS: three base64url segments, JWE: five) whose first segment
decodes to a JSON object with `alg`, or a token the stand-in provider issued in
the test. Random base64url values such as `state`, `nonce` or a CSRF token may
hold `eyJ` and are no token. Failure messages name the parameter or the
position, never the value.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Iterable, Iterator
from urllib.parse import parse_qsl, unquote, urlsplit

TOKEN_PARAMETERS = frozenset({"access_token", "id_token", "refresh_token", "token", "logout_token"})

# Base64url runs joined by dots; a JWT starts at any segment followed by two (JWS)
# or four (JWE) more, so a JWT after a dot in a longer run is found too.
_DOTTED = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*)+")
# A JOSE header is small; a longer segment is no header.
_MAX_HEADER = 4096


def _is_jose_header(segment: str) -> bool:
    if not segment or len(segment) > _MAX_HEADER or len(segment) % 4 == 1:
        return False
    try:
        raw = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        header = json.loads(raw)
    except (binascii.Error, ValueError):
        return False
    return isinstance(header, dict) and "alg" in header


def _jwt_positions(text: str) -> Iterator[int]:
    """The character positions where a JWT (JWS or JWE) starts in `text`."""
    for run in _DOTTED.finditer(text):
        segments = run.group().split(".")
        offset = run.start()
        for i, segment in enumerate(segments):
            following = len(segments) - i - 1
            # JWS: header.payload.signature (the signature may be empty for alg none).
            jws = following >= 2 and segments[i + 1] != ""
            jwe = following >= 4
            if (jws or jwe) and _is_jose_header(segment):
                yield offset
            offset += len(segment) + 1


def _has_jwt(text: str) -> bool:
    return next(_jwt_positions(text), None) is not None


def _issued_in(text: str, issued: Iterable[str]) -> bool:
    return any(token and token in text for token in issued)


def assert_no_jwt_in_text(text: str, *, issued: Iterable[str] = ()) -> None:
    """Fail if `text` (a page, a log, audit rows) holds a JWT or a token from `issued`."""
    issued = list(issued)
    for position in _jwt_positions(text):
        raise AssertionError(f"a JWT in the text at position {position}")
    for n, token in enumerate(issued):
        if token and token in text:
            position = text.index(token)
            raise AssertionError(f"issued token no. {n} in the text at position {position}")


def assert_no_token_in_url(url: str, *, issued: Iterable[str] = ()) -> None:
    """Fail if `url` carries a token parameter, a JWT or a token from `issued` in its
    query, fragment or path. The message names the part and parameter, never a value."""
    issued = list(issued)
    parts = urlsplit(url)
    places: list[tuple[str, str]] = []
    for part, raw in (("query", parts.query), ("fragment", parts.fragment)):
        for index, (name, value) in enumerate(parse_qsl(raw, keep_blank_values=True)):
            if name.lower() in TOKEN_PARAMETERS:
                raise AssertionError(f"token parameter {name!r} in the {part}")
            places.append((f"{part} parameter no. {index} (name)", name))
            label = (
                f"{part} parameter {name!r}"
                if not _has_jwt(name) and not _issued_in(name, issued)
                else f"{part} parameter no. {index}"
            )
            places.append((label, value))
    for index, segment in enumerate(parts.path.split("/")):
        places.append((f"path segment no. {index}", unquote(segment)))
    places.append(("host", parts.netloc))
    for label, value in places:
        if _has_jwt(value):
            raise AssertionError(f"a JWT in the {label}")
        if _issued_in(value, issued):
            raise AssertionError(f"an issued token in the {label}")
