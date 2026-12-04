#!/usr/bin/env bash
# Run CI's checks in a fresh clone of the current commit, without any gitignored local data (Synthea pool,
# index *.jsonl, built bundles, .env), so a test that only passes thanks to local data is caught before
# pushing. Usage: scripts/ci_check.sh [python]   (default: .venv python, else python)
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
py="${1:-}"
if [ -z "$py" ]; then
  if [ -x "$repo/.venv/Scripts/python" ]; then py="$repo/.venv/Scripts/python"
  elif [ -x "$repo/.venv/bin/python" ]; then py="$repo/.venv/bin/python"
  else py=python; fi
fi
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
# Clone the committed state, then overlay uncommitted tracked changes, as CI would see them once pushed.
git clone -q --no-hardlinks "$repo" "$tmp/clone"
(cd "$repo" && git diff HEAD --binary) | (cd "$tmp/clone" && git apply --allow-empty --whitespace=nowarn)
for f in $(cd "$repo" && git ls-files --others --exclude-standard); do
  mkdir -p "$tmp/clone/$(dirname "$f")" && cp "$repo/$f" "$tmp/clone/$f"
done
cd "$tmp/clone"
"$py" -m ruff check .
"$py" scripts/validate_schemas.py
"$py" -m pytest -q
# The service tests (mock payer, Submission MCP, nurse API) skip themselves without these packages.
# That is fine for a spec author, but it means this run did not check them: say so.
if ! "$py" -c "import fastapi, httpx, mcp" 2>/dev/null; then
  echo "NOTE: fastapi / httpx / mcp are not installed for $py, so the mock payer, Submission MCP" >&2
  echo "      and nurse API tests were SKIPPED above (CI runs them). To run them here:" >&2
  echo "      $py -m pip install -e '.[services]'" >&2
fi
