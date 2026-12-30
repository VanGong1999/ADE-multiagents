#!/usr/bin/env bash
# Send only public package names and versions. Both audits run, and either can fail the gate.
set -euo pipefail
cd "$(dirname "$0")/.."
out=var/supply-chain
mkdir -p "$out"
export UV_TOOL_DIR="$PWD/var/uv-tools" UV_TOOL_BIN_DIR="$PWD/var/uv-tools/bin" XDG_CACHE_HOME="$PWD/var/cache"

uv export --frozen --no-dev --all-extras --format requirements-txt --no-emit-project > "$out/requirements-runtime.txt"
report="$out/pip-audit.json"
# Do not print a stale report if the advisory service or installer fails.
: > "$report"
status=0
if uvx --from pip-audit==2.9.0 pip-audit --strict --require-hashes --disable-pip \
  --cache-dir var/cache/pip-audit -r "$out/requirements-runtime.txt" --format json -o "$report"; then
  echo "pip-audit: runtime python tree clean"
else
  status=1
  if [[ -s "$report" ]]; then
    uv run --no-sync python - "$report" <<'PY' || echo "Could not read pip-audit report" >&2
import json
import sys
from pathlib import Path

for dep in json.loads(Path(sys.argv[1]).read_text())["dependencies"]:
    for finding in dep.get("vulns", []):
        fixes = ", ".join(finding.get("fix_versions", [])) or "none listed"
        print(f"pip-audit: {dep['name']} {dep['version']} | {finding['id']} | fixes: {fixes}")
PY
  fi
fi

if npm --prefix web audit --registry=https://registry.npmjs.org --audit-level=low; then
  echo "npm audit: web tree (runtime and dev) clean"
else
  status=1
fi
exit "$status"
