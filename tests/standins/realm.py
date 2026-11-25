"""Stand-in realm for the preference store: signing key, key set and tokens.

It issues access tokens the way the platform's sign-in service does after a
token exchange: one audience, `azp` of the exchanging client, `typ: Bearer`,
`sid` for persons and none for service accounts. Nothing here talks to a real
provider.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://idp.test/realms/papaia"
AUDIENCE = "papaia-prefs"

ANNA = "0f1e2d3c-0000-4000-8000-00000000000a"
BEN = "0f1e2d3c-0000-4000-8000-00000000000b"


@dataclass
class Realm:
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "prefs-stand-in-1"
    # Every token issued, so that a test can check none of them is in a log or a page.
    issued: list[str] = field(default_factory=list)
    # The time tokens are issued at; a test that freezes the service's clock passes the same.
    clock: Callable[[], float] = time.time

    def jwks(self) -> dict[str, Any]:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        jwk.update({"kid": self.kid, "use": "sig", "alg": "RS256"})
        return {"keys": [jwk]}

    def token(
        self,
        sub: str,
        *,
        azp: str = "papaia-me",
        aud: str | list[str] = AUDIENCE,
        person: bool = True,
        lifetime: int = 300,
        **claims: Any,
    ) -> str:
        now = int(self.clock())
        body: dict[str, Any] = {
            "iss": ISSUER,
            "sub": sub,
            "aud": aud,
            "azp": azp,
            "typ": "Bearer",
            "iat": now,
            "exp": now + lifetime,
            "jti": str(uuid.uuid4()),
        }
        if person:
            body["sid"] = str(uuid.uuid4())
        body.update(claims)
        token = jwt.encode(body, self.key, algorithm="RS256", headers={"kid": self.kid})
        self.issued.append(token)
        return token


def write_allowlist(path: Path, clients: dict[str, list[str]]) -> Path:
    """`azp-allowlist.json` as the realm sync writes it, for the audience of `prefs`."""
    path.write_text(json.dumps({"version": 1, "audiences": {AUDIENCE: clients}}), encoding="utf-8")
    return path
