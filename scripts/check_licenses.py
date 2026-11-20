"""License allowlist check (dependency policy of papaia Flow).

Reads ``license-allowlist.toml`` and checks every distribution installed in the
Python environment that runs this script (``uv run`` puts the locked
environment first) or, with ``--records``, a JSON list of
``{"name": ..., "license": ...}`` records. A missing allowlist, an empty or
unknown license, or a license that is not allowed fails the check.

Usage:
    uv run python scripts/check_licenses.py --project . [--allowlist FILE]
    uv run python scripts/check_licenses.py --records FILE   (fixtures, tests)

Without --project every installed distribution counts as runtime (strictest).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Free-text license names and trove classifiers seen in package metadata,
# mapped to SPDX identifiers. Anything not listed here and not already a
# known SPDX identifier is "unknown" and fails.
_ALIASES: dict[str, str] = {
    "mit": "MIT",
    "mit license": "MIT",
    "the mit license": "MIT",
    "mit-0": "MIT-0",
    "bsd": "BSD",
    "bsd license": "BSD",
    "new bsd license": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "bsd 2-clause": "BSD-2-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "isc": "ISC",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "apache": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache software license 2.0": "Apache-2.0",
    "psf": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "postgresql": "PostgreSQL",
    "postgresql license": "PostgreSQL",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "mpl-2.0": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "eclipse public license 2.0 (epl-2.0)": "EPL-2.0",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu general public license v2 (gplv2)": "GPL-2.0-only",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license (gpl)": "GPL-2.0-or-later",
    "gnu affero general public license v3": "AGPL-3.0-only",
    "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.1-or-later",
    "gpl": "GPL-2.0-or-later",
    "gplv3": "GPL-3.0-only",
    "agpl": "AGPL-3.0-only",
    "the unlicense (unlicense)": "Unlicense",
    "unlicense": "Unlicense",
    "zlib/libpng license": "Zlib",
    "cc0 1.0 universal (cc0 1.0) public domain dedication": "CC0-1.0",
}

# Longer "License" fields are pasted license texts, not names.
_MAX_LICENSE_NAME = 80
_SPDX_TOKEN = re.compile(r"^[A-Za-z0-9.+-]+$")


@dataclass(frozen=True)
class Record:
    name: str
    license: str
    scope: str = "runtime"  # "runtime" or "dev" (build and test only)


@dataclass(frozen=True)
class Policy:
    allowed: frozenset[str]
    conditional: frozenset[str]
    denied: frozenset[str]
    exceptions: dict[str, str]
    verified: dict[str, str]
    standalone_tools: frozenset[str] = frozenset()

    @property
    def known(self) -> frozenset[str]:
        return self.allowed | self.conditional | self.denied


def load_policy(path: Path) -> Policy:
    if not path.is_file():
        raise SystemExit(f"license allowlist missing: {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return Policy(
        allowed=frozenset(data["allowed"]["spdx"]),
        conditional=frozenset(data.get("conditional", {}).get("spdx", [])),
        denied=frozenset(data.get("denied", {}).get("spdx", [])),
        exceptions={_norm_name(k): v["license"] for k, v in data.get("exceptions", {}).items()},
        verified={_norm_name(k): v["license"] for k, v in data.get("verified", {}).items()},
        standalone_tools=frozenset(
            _norm_name(n) for n in data.get("dev", {}).get("standalone_tools", [])
        ),
    )


def _norm_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _strip_parens(text: str) -> str:
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text


def _normalise_atom(atom: str, policy: Policy) -> str | None:
    atom = _strip_parens(atom)
    if not atom:
        return None
    if atom in policy.known:
        return atom
    alias = _ALIASES.get(atom.lower())
    if alias:
        return alias
    if _SPDX_TOKEN.match(atom) and atom.upper() in {k.upper() for k in policy.known}:
        return next(k for k in policy.known if k.upper() == atom.upper())
    return None


def evaluate(record: Record, policy: Policy) -> str | None:
    """Return None when the record passes, else a reason."""
    name = _norm_name(record.name)
    text = (policy.verified.get(name) or record.license or "").strip()
    if not text:
        return "no license information"
    # One "A; B" string from several trove classifiers means "any of them".
    alternatives = [a for a in re.split(r"\s+OR\s+|;", text) if a.strip()]
    reasons: list[str] = []
    for alt in alternatives:
        parts = re.split(r"\s+AND\s+", alt.strip())
        verdicts = [_atom_verdict(p, name, policy, record.scope) for p in parts]
        failed = [v for v in verdicts if v is not None]
        if not failed:
            return None
        reasons.extend(failed)
    return "; ".join(dict.fromkeys(reasons))


def _atom_verdict(  # noqa: PLR0911 - one return per policy rule reads best
    part: str, name: str, policy: Policy, scope: str
) -> str | None:
    if " WITH " in part:
        expr = _strip_parens(part)
        return None if expr in policy.allowed else f"not allowed: {expr}"
    spdx = _normalise_atom(part, policy)
    if spdx is None:
        return f"unknown license: {part.strip()!r}"
    if spdx in policy.allowed:
        return None
    if spdx in policy.conditional:
        # Build and test tools may use weak copyleft freely (table 4.7).
        if scope == "dev" or policy.exceptions.get(name) == spdx:
            return None
        return f"{spdx} needs an ADR exception"
    # GPL/AGPL only as a standalone tool that never enters an artefact.
    if scope == "dev" and name in policy.standalone_tools and "GPL" in spdx:
        return None
    return f"not allowed: {spdx} ({scope})"


def runtime_names(project: Path) -> set[str]:
    """Names of the locked runtime dependencies of a uv project (no dev groups)."""
    out = subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-hashes",
            "--no-emit-project",
            "--no-header",
            "--no-annotate",
            "--format",
            "requirements-txt",
        ],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    names = set()
    for raw in out.splitlines():
        line = raw.strip()
        if line and not line.startswith(("#", "-")):
            names.add(_norm_name(re.split(r"[=<>;\[ @]", line, maxsplit=1)[0]))
    return names


def installed_records(runtime: set[str] | None = None) -> list[Record]:
    records: dict[str, Record] = {}
    for dist in metadata.distributions():
        meta = dist.metadata
        name = meta["Name"]
        if not name:
            continue
        expression = meta.get("License-Expression")
        if expression:
            lic = expression
        else:
            classifiers = [
                c.split("::")[-1].strip()
                for c in meta.get_all("Classifier") or []
                if c.startswith("License ::") and "OSI Approved" in c
            ]
            classifiers = [c for c in classifiers if c != "OSI Approved"]
            raw = (meta.get("License") or "").strip()
            # Some packages paste the whole license text into the field.
            if "\n" in raw or len(raw) > _MAX_LICENSE_NAME:
                raw = ""
            lic = "; ".join(classifiers) if classifiers else raw
        scope = "runtime" if runtime is None or _norm_name(name) in runtime else "dev"
        records[_norm_name(name)] = Record(name=name, license=lic, scope=scope)
    return sorted(records.values(), key=lambda r: r.name.lower())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--allowlist", type=Path, default=REPO_ROOT / "license-allowlist.toml")
    parser.add_argument("--records", type=Path, help="JSON list of {name, license} records")
    parser.add_argument("--ignore", action="append", default=[], help="project's own package")
    parser.add_argument("--markdown", action="store_true", help="print a table and exit")
    parser.add_argument(
        "--project", type=Path, help="uv project whose non-dev dependencies are runtime scope"
    )
    args = parser.parse_args(argv)

    policy = load_policy(args.allowlist)
    if args.records:
        raw = json.loads(args.records.read_text(encoding="utf-8"))
        records = [
            Record(name=r["name"], license=r.get("license") or "", scope=r.get("scope", "runtime"))
            for r in raw
        ]
    else:
        records = installed_records(runtime_names(args.project) if args.project else None)
    ignore = {_norm_name(n) for n in args.ignore}
    if args.markdown:
        print("| Package | Version | License (metadata) | Scope |")
        print("|---|---|---|---|")
        for rec in records:
            if _norm_name(rec.name) not in ignore:
                version = metadata.version(rec.name) if not args.records else ""
                print(f"| {rec.name} | {version} | {rec.license} | {rec.scope} |")
        return 0

    failures = []
    for rec in records:
        if _norm_name(rec.name) in ignore:
            continue
        reason = evaluate(rec, policy)
        if reason:
            failures.append(f"  {rec.name}: {reason} (metadata: {rec.license!r})")
    if failures:
        print("License allowlist check failed:", file=sys.stderr)
        print("\n".join(failures), file=sys.stderr)
        return 1
    print(f"check-licenses: {len(records)} distributions on the allowlist.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
