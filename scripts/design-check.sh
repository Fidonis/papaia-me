#!/usr/bin/env bash
# Design check of Mein Bereich with the kit's browser tool (PLT-83, oberfl 3.8).
#
# Serves the area with the stand-ins of the tests on 127.0.0.1 (tests/design_serve.py),
# runs `pk-conform --design` of the vendored kit on the pages of check_design.DESIGN_PAGES
# (overview, settings, entry lists) in both themes, and lets scripts/check_design.py decide with
# ui/design-known.yaml. Known accessibility findings come from ui/a11y-known.yaml. Then
# scripts/design/memory-walk.mjs goes through the memory pages with the keyboard.
# pk-conform comes from .pk/ (scripts/design-tools.sh), the contract files it reads
# (--kit-dir) from the installed kit wheel (papaia_kit/_data).
#
# Usage (from the repository root): scripts/design-check.sh PORT REPORT
#   PORT     free port on 127.0.0.1 for the area
#   REPORT   where the JSON report of pk-conform is written
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "usage: scripts/design-check.sh PORT REPORT" >&2
  exit 2
fi
port=$1
report=$2
conform=.pk/package/bin/pk-conform.ts
if [[ ! -f "${conform}" ]]; then
  echo "design-check: ${conform} is missing, run scripts/design-tools.sh first" >&2
  exit 2
fi
if ! [[ "${port}" =~ ^[0-9]{4,5}$ ]] || ((port < 1024 || port > 65535)); then
  echo "design-check: port must be between 1024 and 65535" >&2
  exit 2
fi
kit_dir=$(uv run --locked python -c 'from importlib.resources import files; print(files("papaia_kit") / "_data")')
if [[ ! -f "${kit_dir}/contract/specimen-expected.light.json" ]]; then
  echo "design-check: the installed kit carries no contract files" >&2
  exit 2
fi

work=$(mktemp -d)
state="${work}/storage-state.json"
server=""
cleanup() {
  if [[ -n "${server}" ]]; then kill "${server}" 2>/dev/null || true; fi
  rm -rf "${work}"
}
trap cleanup EXIT

PYTHONPATH=src:tests uv run --locked python tests/design_serve.py \
  --port "${port}" --storage-state "${state}" &
server=$!
for _ in $(seq 1 100); do
  [[ -s "${state}" ]] && break
  kill -0 "${server}" 2>/dev/null || { echo "design-check: the area did not start" >&2; exit 2; }
  sleep 0.3
done
[[ -s "${state}" ]] || { echo "design-check: no signed-in session" >&2; exit 2; }

pages=()
while IFS= read -r page; do pages+=(--page "${page}"); done < <(
  PYTHONPATH=scripts uv run --locked python -c 'import check_design; print("\n".join(check_design.DESIGN_PAGES))'
)

# Exit 1 of pk-conform means findings; the gate below decides on them. 2 and 3 are errors.
status=0
node "${conform}" --design \
  --base-url "http://127.0.0.1:${port}" "${pages[@]}" \
  --themes light,dark --lang de --storage-state "${state}" \
  --known ui/a11y-known.yaml --kit-dir "${kit_dir}" --report "${report}" || status=$?
if ((status > 1)); then
  echo "design-check: pk-conform failed with exit ${status}" >&2
  exit "${status}"
fi
uv run --locked python scripts/check_design.py --report "${report}" --known ui/design-known.yaml
# The memory pages with the keyboard, without script and in the states only an answer brings.
node scripts/design/memory-walk.mjs "http://127.0.0.1:${port}" "${state}"
