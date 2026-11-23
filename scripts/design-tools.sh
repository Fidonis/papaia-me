#!/usr/bin/env bash
# Installs the browser tool of the design check into .pk/ (PLT-83, oberfl 3.8).
#
# pk-conform comes from the vendored npm package of the kit, listed with its
# SHA-256 in kit.lock next to the wheel; no checkout of the kit repository and
# no credential is needed. The kit's TypeScript sources run with Node type
# stripping, which Node refuses below node_modules, so the package is unpacked
# to .pk/package and its peers playwright-core and axe-core (the versions of the
# kit's contract/specimen.yaml, locked in scripts/design/package-lock.json) go
# to .pk/node_modules, where Node finds them from .pk/package. Finally the
# Chromium build of that playwright-core is installed (skipped when present).
#
# Usage: scripts/design-tools.sh
set -euo pipefail

if [[ $# -ne 0 ]]; then
  echo "usage: scripts/design-tools.sh" >&2
  exit 2
fi
cd "$(dirname "$0")/.."

# Path of the npm package in kit.lock, after its digest was checked.
tarball=$(uv run --locked python - <<'PY'
import hashlib
import sys
import tomllib
from pathlib import Path

lock = tomllib.loads(Path("kit.lock").read_text(encoding="utf-8"))
(entry,) = [f for f in lock["files"] if f["path"].endswith(".tgz")]
digest = hashlib.sha256(Path(entry["path"]).read_bytes()).hexdigest()
if digest != entry["sha256"]:
    sys.exit(f"design-tools: {entry['path']} does not match its sha256 in kit.lock")
print(entry["path"])
PY
)

rm -rf .pk
mkdir -p .pk
tar -xzf "${tarball}" -C .pk
cp scripts/design/package.json scripts/design/package-lock.json .pk/
npm ci --prefix .pk --ignore-scripts --no-audit --no-fund
node .pk/node_modules/playwright-core/cli.js install chromium
