#!/usr/bin/env bash
# Phase-6 evidence: run each requirement's tests or release command and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
# Web rows need node/npm and the Playwright Chromium on PATH (PLAYWRIGHT_BROWSERS_PATH); NFR-08 needs the
# package registries for pip-audit and npm audit. Measurements (perf, coverage) record their exit code
# here; whether a target is met is read from their JSON, never from the exit code.
# ONLY=<id> reruns one row and replaces only that row in exit-codes.tsv.
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-6
mkdir -p "$OUT"
ONLY="${ONLY:-}"
[ -z "$ONLY" ] && : > "$OUT/exit-codes.tsv"

header() {
  echo "# id: $1"
  echo "# date: $(date -Iseconds)"
  echo "# commit: $(git rev-parse --short HEAD)$(git diff --quiet || echo +uncommitted)"
  echo "# pg: ${OMNIOCR_PG_DSN:+configured}"
  echo "# scope: mock/offline (synthetic data, fixture or offline E09 engines; no live provider)"
}

skip() {
  [ -n "$ONLY" ] && [ "$ONLY" != "$1" ]
}

record() {
  if [ -n "$ONLY" ]; then
    grep -v -P "^\Q$1\E\t" "$OUT/exit-codes.tsv" > "$OUT/exit-codes.tsv.tmp" || true
    mv "$OUT/exit-codes.tsv.tmp" "$OUT/exit-codes.tsv"
  fi
  printf '%s\t%s\t%s\n' "$1" "$2" "$(grep -Eo '[0-9]+ passed[^=]* in [0-9.]+s' "$3" | tail -1)" >> "$OUT/exit-codes.tsv"
}

run() {
  local id="$1"; shift
  skip "$id" && return 0
  local log="$OUT/${id}.txt"
  { header "$id"; echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"; } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  record "$id" "$rc" "$log"
}

cmd() {
  local id="$1"; shift
  skip "$id" && return 0
  local log="$OUT/${id}.txt"
  { header "$id"; echo "# command: $*"; } > "$log"
  bash -c "$*" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  record "$id" "$rc" "$log"
}

U=tests/unit
I=tests/integration
C=tests/contract
S=tests/security
A=tests/agent

run NFR-01 "$S/test_malicious_inputs.py" "$S/test_sandbox_limits.py" "$S/test_sandbox_sidecar.py" \
  "$C/test_providers.py::test_tesseract_rejects_language_injection"
run NFR-02 "$S/test_rbac_matrix.py" "$S/test_api_keys.py" "$S/test_oidc_sso.py" "$C/test_api.py"
run NFR-03 "$S/test_egress_ssrf.py" "$S/test_egress.py" "$S/test_egress_usage.py"
run NFR-04 "$S/test_storage_policy.py" "$S/test_tombstone.py" "$S/test_tenant_isolation.py" "$I/test_lifecycle.py" \
  "$I/test_migrations.py::test_app_role_cannot_touch_system_tables"
run NFR-05 "$I/test_resource_limits.py" "$S/test_sandbox_limits.py" "$U/test_config.py"
run NFR-07 "$I/test_fault_matrix.py" "$A/test_crash_matrix.py" "$I/test_cancel_and_late_result.py" \
  "$I/test_idempotency.py" "$I/test_lease_fencing.py" "$I/test_ops_drills.py" "$I/test_migration_skew.py" \
  "$I/test_page_outcomes.py" "$C/test_breaker.py" "$C/test_provider_contract.py" "$I/test_quotas_watchdog.py"
cmd NFR-08 "make supply-chain && uv run pytest -q -p no:cacheprovider $U/test_secret_scan.py"
cmd NFR-09 "uv run python tools/perf_bench.py --out $OUT/perf.json && cat $OUT/perf.json"

run FR-08 "$U/test_ir.py" tests/property/test_geometry.py "$I/test_migrations.py" tests/grounding/test_granularity.py
cmd FR-13 "make lint type trace coverage"
run FR-25.3 "$I/test_migration_skew.py" "$I/test_ops_drills.py" "$I/test_fault_matrix.py"
run FR-31.4 "$A/test_rollout_controls.py" tests/evaluation/test_upper_bound.py
run FR-35.4 "$I/test_migration_skew.py" "$I/test_ops_drills.py"
run FR-35.5 "$I/test_observability.py" "$I/test_page_outcomes.py" "$I/test_drift_fallback.py"
run FR-36.6 "$I/test_drift_fallback.py"
cmd FR-26.1 "tools/first_run.sh"
cmd FR-26.2 "for f in README.md CONTRIBUTING.md SECURITY.md CODE_OF_CONDUCT.md CHANGELOG.md CITATION.cff \
  .github/pull_request_template.md .github/ISSUE_TEMPLATE/bug_report.yml .github/ISSUE_TEMPLATE/feature_request.yml \
  .github/workflows/ci.yml docs/licenses/README.md docs/licenses/sbom.cdx.json; do test -s \$f || { echo missing \$f; exit 1; }; echo ok \$f; done \
  && uv run python tools/sbom.py --check >/dev/null && uv run python tools/secret_scan.py \
  && uv run pytest -q -p no:cacheprovider $U/test_adr_compat.py $U/test_tooling.py"
run G9 "$I/test_repair.py" "$U/test_repair_policy.py" "$I/test_phase5_eval.py"
run FR-26.3 "$U/test_suites.py" "$U/test_eval_framework.py" "$I/test_benchmark_arena.py"
cmd FR-34.5 "npm --prefix web ci && npm --prefix web run test && npm --prefix web run build && npm --prefix web run e2e \
  && uv run pytest -q -p no:cacheprovider $I/test_web_app.py"
