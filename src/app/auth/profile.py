"""The profile of the person as the sign-in service names it (page "Konto", WORK-P28).

Only a closed set of claims of the ID token is kept, as plain short text; the
area shows them and changes nothing. They are changed in the sign-in service's
account console.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from typing import Any

# In the order the page shows them.
PROFILE_CLAIMS = ("name", "given_name", "family_name", "preferred_username", "email")
MAX_CLAIM = 254


def _plain(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_CLAIM:
        return None
    if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") for c in value):
        return None
    return value.strip()


def profile_claims(claims: Mapping[str, Any]) -> dict[str, str]:
    """The profile claims of verified token claims; anything else or malformed is left out."""
    out: dict[str, str] = {}
    for key in PROFILE_CLAIMS:
        value = _plain(claims.get(key))
        if value is not None:
            out[key] = value
    return out
