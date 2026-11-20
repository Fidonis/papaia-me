#!/usr/bin/env bash
# Build the front end assets into src/app/static/ (docker/assets/Dockerfile)
# and write the SHA-256 sums of every vendored file to src/app/static/SHA256SUMS.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

out="src/app/static"
DOCKER_BUILDKIT=1 docker build -f docker/assets/Dockerfile --output "type=local,dest=${out}" .
sums="$(cd "$out" && find . -type f ! -name SHA256SUMS ! -name theme.js | LC_ALL=C sort \
  | xargs shasum -a 256)"
printf '%s\n' "$sums" > "${out}/SHA256SUMS"
echo "assets in ${out}:"
cat "${out}/SHA256SUMS"
