#!/usr/bin/env bash
# Phase-3 evidence: run each requirement's tests and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-3
mkdir -p "$OUT"
: > "$OUT/exit-codes.tsv"

run() {
  local id="$1"; shift
  local log="$OUT/${id}.txt"
  {
    echo "# id: $id"
    echo "# date: $(date -Iseconds)"
    echo "# commit: $(git rev-parse --short HEAD)$(git diff --quiet || echo +uncommitted)"
    echo "# pg: ${OMNIOCR_PG_DSN:+configured}"
    echo "# scope: mock (synthetic fixtures, fixture provider, fake egress transport; no live provider)"
    echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"
  } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  printf '%s\t%s\t%s\n' "$id" "$rc" "$(grep -Eo '[0-9]+ passed[^=]*' "$log" | tail -1)" >> "$OUT/exit-codes.tsv"
}

C=tests/contract
I=tests/integration
A=tests/agent
run FR-01.1 "$C/test_provider_contract.py" "$C/test_providers.py" "$C/test_missing_geometry_score.py"
run FR-01.2 "$C/test_breaker.py"
run FR-01.3 "$C/test_lineage_dedupe.py" "$I/test_kill_switch.py"
run FR-01.4 "$C/test_cold_disabled.py"
run FR-04 "$I/test_layout.py"
run FR-05 "$I/test_routing_budget.py"
run FR-06 "$I/test_fusion.py"
run FR-07 "$I/test_validation_rules.py"
run FR-15 "$I/test_repair.py" tests/unit/test_repair_policy.py
run FR-21.2 "$A/test_reservation_race.py" "$A/test_reservation_seeds.py" "$A/test_crash_matrix.py" \
  "$I/test_lease_fencing.py" "$I/test_idempotency.py"
run FR-21.3-A "$A/test_crash_matrix.py" "$I/test_fault_matrix.py" -k "crash or disconnect or baseline"
run FR-22.3 "$I/test_quotas_watchdog.py" -k "cap or admission or concurrent"
run FR-24.2 tests/unit/test_score_semantics.py
run FR-24.3 tests/evaluation/test_upper_bound.py
run FR-25.2 "$I/test_kill_switch.py"
run FR-27.2 "$A/test_joins_and_plans.py" -k "default_plan or legacy_plan or successor or test_validation"
run FR-27.4 "$I/test_quotas_watchdog.py" "$I/test_lease_fencing.py" -k "watchdog or stall or deadline or expired or round_robin"
run FR-27.5 "$A/test_joins_and_plans.py" -k "wave or width or parallel"
run FR-28.3 "$I/test_invocation_ledger.py"
run FR-31.1 "$I/test_trace_replay.py" -k "trace_views"
run FR-31.2 "$I/test_trace_replay.py" "$I/test_fault_matrix.py" -k "replay or rerun or recorded"
run FR-33.4 tests/security/test_deepseek_ocr.py -k "box or classification or extra_pages or multipart or contract"
run FR-33.5 tests/security/test_deepseek_ocr.py tests/security/test_egress.py \
  -k "gateway or fall or resent or route or quota or private or secret or timeout"
run FR-35.3 "$I/test_fault_matrix.py" "$A/test_crash_matrix.py" "$I/test_page_outcomes.py" \
  "$C/test_breaker.py" "$I/test_cancel_and_late_result.py"
run FR-36.2 "$I/test_routing_budget.py"
run FR-36.3 "$I/test_coverage_ownership.py"
run FR-36.4 tests/cv/test_compound_rollback.py
run FR-37 "$A/test_context_assembly.py"
run FR-38.1 "$A/test_joins_and_plans.py" -k "default_plan or test_validation or spec_rejects"
run FR-38.2 "$A/test_joins_and_plans.py" "$I/test_invocation_ledger.py" -k "successor or delta or stale or handoff or crash"
run FR-38.3 "$A/test_joins_and_plans.py" -k "late_optional or all_required or invalid_branch or independent_evidence or structural_and_optional or join_report or page_join"
run FR-38.4 "$I/test_invocation_ledger.py" "$I/test_cancel_and_late_result.py" "$I/test_lease_fencing.py"
run FR-38.6 "$I/test_quotas_watchdog.py" "$I/test_repair.py" -k "stop or deadline or cap or budget or stall"
