"""The environment variables the image reads, declared once (MF-50 No. 4, ME-26).

`env-contract.json` next to this file lists, per service of the image, every
variable its code reads, with aliases, whether it is required, its format and
default. The image carries the same file at `/app/env-contract.json`, so the
core can compare its compose file and `.env.example` with the pinned image
(`scripts/check_env_contract.py`). A test keeps the file equal to what
`Settings.from_env` and `PrefsSettings.from_env` actually look up.

At start each service names, without a value, every variable of the platform's
prefixes it is given but does not read: a name that drifted apart shows in the
first lines of the log instead of silently doing nothing.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

log = logging.getLogger(__name__)

CONTRACT_FILE = Path(__file__).with_name("env-contract.json")
FORMAT = "papaia.env-contract/1"
FORMATS = ("text", "secret", "url", "path", "integer", "seconds", "choice")
SERVICES = ("me-web", "prefs")
# Names of these prefixes belong to the platform; anything else in a container's
# environment (PATH, HOME, PYTHON…) is the runtime's business.
PREFIXES = ("ME_", "PREFS_", "OIDC_", "PAPAIA_", "AUTH_", "LOG_")


@dataclass(frozen=True)
class Variable:
    name: str
    aliases: tuple[str, ...]
    required: bool
    format: str
    default: str | None
    # Read by the Python runtime (for example SSL_CERT_FILE), not by the service's code.
    runtime: bool

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


def parse(data: bytes) -> dict[str, tuple[Variable, ...]]:
    """The services of a contract file; anything outside the format is refused."""
    doc = json.loads(data)
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError(f"not a {FORMAT} document")
    services = doc.get("services")
    if not isinstance(services, dict):
        raise ValueError("services must be an object")
    out: dict[str, tuple[Variable, ...]] = {}
    for service, entries in services.items():
        if not isinstance(entries, list):
            raise ValueError(f"{service}: a list of variables is expected")
        out[str(service)] = tuple(_variable(service, e) for e in entries)
    return out


def _variable(service: str, entry: object) -> Variable:
    keys = {"name", "aliases", "required", "format", "default", "runtime"}
    if not isinstance(entry, dict) or set(entry) - keys:
        raise ValueError(f"{service}: unknown field in a variable")
    name, aliases = entry.get("name"), entry.get("aliases", [])
    fmt, default = entry.get("format"), entry.get("default")
    if not isinstance(name, str) or not name:
        raise ValueError(f"{service}: a variable without a name")
    if not isinstance(aliases, list) or not all(isinstance(a, str) and a for a in aliases):
        raise ValueError(f"{service}: {name}: aliases must be names")
    if fmt not in FORMATS:
        raise ValueError(f"{service}: {name}: unknown format")
    if default is not None and not isinstance(default, str):
        raise ValueError(f"{service}: {name}: a default is a string")
    return Variable(
        name=name,
        aliases=tuple(aliases),
        required=entry.get("required") is True,
        format=fmt,
        default=default,
        runtime=entry.get("runtime") is True,
    )


@cache
def contract() -> dict[str, tuple[Variable, ...]]:
    return parse(CONTRACT_FILE.read_bytes())


def names(service: str) -> set[str]:
    """Every name the code of `service` looks up (aliases included)."""
    return {n for v in contract()[service] if not v.runtime for n in v.names}


def known(service: str) -> set[str]:
    """Every name `service` may be given: what its code reads and what its runtime reads."""
    return {n for v in contract()[service] for n in v.names}


def unknown(env: Mapping[str, str], service: str) -> list[str]:
    """Names of the platform's prefixes in `env` that `service` does not read."""
    allowed = known(service)
    return sorted(n for n in env if n.startswith(PREFIXES) and n not in allowed)


def report(env: Mapping[str, str], service: str) -> None:
    """One warning per unknown name, never its value (ME-26-A2)."""
    for name in unknown(env, service):
        log.warning("setting %s is not read by %s", name, service)
