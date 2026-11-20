"""Session-bound CSRF token (concept 3.6, pattern of the manager's `csrf.py`).

The token lives in the server-side session; plain forms send it as the field
`csrf_token`, script calls as the header `X-CSRF-Token`. Either one must match.
"""

from __future__ import annotations

import secrets

from fastapi import Request

from app.auth.session import Session

HEADER = "x-csrf-token"


def csrf_ok(request: Request, session: Session, form_token: str | None) -> bool:
    expected = session.csrf.encode()
    for submitted in (request.headers.get(HEADER), form_token):
        # As bytes: compare_digest refuses a str with non-ASCII characters.
        if submitted and secrets.compare_digest(submitted.encode(), expected):
            return True
    return False
