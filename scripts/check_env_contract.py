"""Compose file and `.env.example` agree with the variables the image reads (ME-26-A1).

The image declares what it reads in `src/app/env-contract.json` (in the image:
`/app/env-contract.json`). This check passes only when

- every variable in the `environment` of a service the contract names is read by
  that service (or by its runtime), so nothing is set that has no effect;
- every required variable of such a service is set (one name of its aliases);
- every name in `.env.example` is read by the image or used by a compose file
  (`${NAME}` interpolation or a secret's `environment`);
- with `--complete` (the default on this repository's own files) `.env.example`
  also lists every variable the image's code reads, one name per alias group.

The core runs it with the contract of its pinned image:

    python scripts/check_env_contract.py --contract env-contract.json \\
        --compose src/infra/me/docker-compose.yml --env-example src/infra/me/.env.example

Without arguments it checks this repository. Needs only Python and PyYAML.
Exit 0: in agreement; 1: a difference (one line each); 2: unreadable input.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "src" / "app" / "env-contract.json"
COMPOSE = (
    ROOT / "docker" / "me" / "compose.yaml",
    ROOT / "docker" / "me" / "compose.direct-port.yaml",
)
ENV_EXAMPLE = ROOT / ".env.example"
FORMAT = "papaia.env-contract/1"
MAX_BYTES = 1024 * 1024
_INTERPOLATION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")
_EXAMPLE_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")


def _read(path: Path) -> str:
    data = path.read_bytes()
    if len(data) > MAX_BYTES:
        raise ValueError(f"{path}: larger than {MAX_BYTES} bytes")
    return data.decode("utf-8")


def load_contract(path: Path) -> dict[str, list[dict[str, Any]]]:
    doc = json.loads(_read(path))
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError(f"{path}: not a {FORMAT} document")
    services = doc.get("services")
    if not isinstance(services, dict) or not all(isinstance(v, list) for v in services.values()):
        raise ValueError(f"{path}: services must map names to lists")
    return services


def _names(var: dict[str, Any]) -> list[str]:
    return [str(var["name"]), *(str(a) for a in var.get("aliases", []))]


def _environment(service: dict[str, Any]) -> list[str]:
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return [str(k) for k in env]
    if isinstance(env, list):
        return [str(item).split("=", 1)[0] for item in env]
    raise ValueError("environment must be a mapping or a list")


def compose_level(texts: Iterable[str], docs: Iterable[dict[str, Any]]) -> set[str]:
    """Names a compose file reads itself: `${NAME}` and secrets taken from the environment."""
    names = {m.group(1) for text in texts for m in _INTERPOLATION.finditer(text)}
    for doc in docs:
        for secret in (doc.get("secrets") or {}).values():
            if isinstance(secret, dict) and isinstance(secret.get("environment"), str):
                names.add(secret["environment"])
    return names


def example_names(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        match = _EXAMPLE_LINE.match(line.strip())
        if match and not line.lstrip().startswith("#"):
            out.append(match.group(1))
    return out


def check(
    contract: dict[str, list[dict[str, Any]]],
    composes: list[tuple[str, dict[str, Any]]],
    example: tuple[str, str] | None,
    *,
    complete: bool,
) -> list[str]:
    problems: list[str] = []
    services: dict[str, set[str]] = {}
    for _name, doc in composes:
        for service, spec in (doc.get("services") or {}).items():
            if service in contract and isinstance(spec, dict):
                services.setdefault(service, set()).update(_environment(spec))
    for service, given in sorted(services.items()):
        known = {n for var in contract[service] for n in _names(var)}
        problems += [f"{service}: {n} is not read by the image" for n in sorted(given - known)]
        for var in contract[service]:
            if var.get("required") is True and not given & set(_names(var)):
                problems.append(f"{service}: {var['name']} is required but not set")
    if example is not None:
        label, text = example
        listed = example_names(text)
        read = {n for variables in contract.values() for var in variables for n in _names(var)}
        own = compose_level((t for t, _ in composes), (d for _, d in composes))
        problems += [
            f"{label}: {n} is neither read by the image nor used by the compose file"
            for n in sorted(set(listed) - read - own)
        ]
        if complete:
            for variables in contract.values():
                for var in variables:
                    if var.get("runtime") is True or set(_names(var)) & set(listed):
                        continue
                    problems.append(f"{label}: {var['name']} is read by the image but not listed")
    return sorted(set(problems), key=problems.index)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contract", type=Path, default=CONTRACT)
    parser.add_argument("--compose", type=Path, action="append", help="compose file (repeatable)")
    parser.add_argument("--env-example", type=Path)
    parser.add_argument("--complete", action="store_true", help="every variable is listed")
    args = parser.parse_args(argv)
    own = args.compose is None and args.env_example is None
    compose_files = list(COMPOSE) if args.compose is None else args.compose
    example_file = ENV_EXAMPLE if own else args.env_example
    try:
        contract = load_contract(args.contract)
        composes = []
        for path in compose_files:
            text = _read(path)
            doc = yaml.safe_load(text)
            if not isinstance(doc, dict):
                raise ValueError(f"{path}: not a compose file")
            # Interpolations count from the text, so a comment's example is no use.
            body = "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith("#")
            )
            composes.append((body, doc))
        example = (example_file.name, _read(example_file)) if example_file is not None else None
        problems = check(contract, composes, example, complete=own or args.complete)
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} difference(s) between the files and {args.contract.name}")
        return 1
    print("environment variables agree with the image's contract")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
