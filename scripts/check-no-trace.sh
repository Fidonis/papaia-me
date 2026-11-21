#!/usr/bin/env bash
# Vendor-neutral wording check.
#
# Documentation and code refer to "LLM", "model" or "chat completions
# compatible" backends instead of naming vendors, products or tooling. The
# check fails when a denied term appears in a tracked or new (not ignored) file.
#
# The pattern is stored base64-encoded so that this file does not match itself.
# Decode it with: base64 -d <<< "$PATTERN_B64"
#
# A few fixed identifiers of the platform contain a denied word. They are
# listed below and blanked before the second match; a free use of the word
# still fails.
#
# Usage: scripts/check-no-trace.sh [file ...]   (defaults to all tracked and new files)
set -euo pipefail

readonly PATTERN_B64='XGIoY2xhdWRlfGFudGhyb3BpY3xvcGVuYWl8Y2hhdGdwdHxncHR8Y29waWxvdHxjdXJzb3J8YWlkZXJ8YWdlbnRzP3xhZ2VudGljfHZpYmVjb2RbYS16XSopXGJ8XGJBSVxi'

pattern="$(printf '%s' "$PATTERN_B64" | base64 -d 2>/dev/null || printf '%s' "$PATTERN_B64" | base64 -D)"

# Fixed identifiers: the platform name, the directory `ai/` of the core
# repository and the method of the Python database interface (PEP 249) that
# opens a statement handle.
readonly -a ALLOWED=(
  "Fidonis AI Plattform"
  "Fidonis AI Platform"
  "src/ai/"
  "conn.cursor()"
)

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

if [[ $# -eq 0 ]]; then
  # Only what git would version: ignored and excluded paths are out of scope.
  # Vendored and generated assets (unmodified, sums in src/app/static/SHA256SUMS)
  # are third-party text, not our wording.
  mapfile -t files < <(git ls-files -co --exclude-standard -- . ':!:uv.lock' ':!:**/uv.lock' \
    ':!:*.png' ':!:*.jpg' ':!:*.ico' ':!:*.woff2' ':!:*.mo' ':!:scripts/check-no-trace.sh' \
    ':!:src/app/static/*.js' ':!:src/app/static/app.css')
  set -- "${files[@]}"
fi
[[ $# -eq 0 ]] && { echo "check-no-trace: nothing to scan."; exit 0; }

existing=()
for f in "$@"; do [[ -f "$f" ]] && existing+=("$f"); done
[[ ${#existing[@]} -eq 0 ]] && { echo "check-no-trace: nothing to scan."; exit 0; }

hits=""
if raw="$(grep -HnIiE -- "$pattern" "${existing[@]}")"; then
  while IFS= read -r line; do
    blanked="$line"
    for allowed in "${ALLOWED[@]}"; do
      blanked="${blanked//"$allowed"/}"
    done
    if grep -qIiE -- "$pattern" <<<"$blanked"; then
      hits+="$line"$'\n'
    fi
  done <<<"$raw"
fi
if [[ -n "$hits" ]]; then
  printf 'Denied terminology found (use vendor-neutral wording):\n%s' "$hits" >&2
  exit 1
fi
echo "check-no-trace: no denied terminology found."
