"""No session another identity took over (ME-34-A2, MF-01, security 1.7).

The realm switches the takeover of sessions off (`--features-disabled=impersonation`).
The area does not rely on that alone: a sign-in whose tokens name an acting
identity besides the person is refused. Two forms are recognised, Keycloak's
impersonator claims (`impersonator.id`, `impersonator.username`, written by the
mappers of the same name) and the actor claim of RFC 8693 (`act.sub`). The refusal
names both identities in one audit row: the acting one as `sub`, the person whose
session it was as `object_ref`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# The subject pattern of `papaia.audit/1`; an id outside it is not written.
SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,254}$")
ACTING_CLAIMS = ("impersonator", "act")


@dataclass(frozen=True)
class TakenOver:
    """A session another identity acts in; `actor` is None when the token does
    not name that identity in a form the audit can carry."""

    actor: str | None


def taken_over(claims: Mapping[str, Any]) -> TakenOver | None:
    """The acting identity a token names besides its person, or None."""
    present = [claims[name] for name in ACTING_CLAIMS if claims.get(name) not in (None, "", {})]
    if not present:
        return None
    for value in present:
        if isinstance(value, Mapping):
            for key in ("id", "sub"):
                actor = value.get(key)
                if isinstance(actor, str) and SUBJECT.match(actor):
                    return TakenOver(actor)
    return TakenOver(None)
