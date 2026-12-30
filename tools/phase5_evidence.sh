#!/usr/bin/env bash
# Phase-5 evidence: run each requirement's tests and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
# Web rows need node/npm and the Playwright Chromium on PATH (PLAYWRIGHT_BROWSERS_PATH).
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-5
mkdir -p "$OUT"
: > "$OUT/exit-codes.tsv"

header() {
  echo "# id: $1"
  echo "# date: $(date -Iseconds)"
  echo "# commit: $(git rev-parse --short HEAD)$(git diff --quiet || echo +uncommitted)"
  echo "# pg: ${OMNIOCR_PG_DSN:+configured}"
  echo "# scope: mock/offline (synthetic data, fixture or offline E09 engines, fake IdP/egress; no live provider)"
}

record() {
  printf '%s\t%s\t%s\n' "$1" "$2" "$(grep -Eo '[0-9]+ passed[^=]* in [0-9.]+s' "$3" | tail -1)" >> "$OUT/exit-codes.tsv"
}

run() {
  local id="$1"; shift
  local log="$OUT/${id}.txt"
  { header "$id"; echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"; } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  record "$id" "$rc" "$log"
}

WEB_RC=""
web() {
  # One web run (vitest + build + Playwright) shared by every web requirement row.
  local log="$OUT/web.txt"
  if [ -z "$WEB_RC" ]; then
    { header web; echo "# command: npm --prefix web run test && npm --prefix web run build && npm --prefix web run e2e"; } > "$log"
    (npm --prefix web run test && npm --prefix web run build && npm --prefix web run e2e) >> "$log" 2>&1
    WEB_RC=$?
    echo "# exit_code: $WEB_RC" >> "$log"
  fi
  local id="$1"; shift
  local plog="$OUT/${id}.txt"
  { header "$id"; echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $* ; web: see web.txt"; } > "$plog"
  local rc=0
  if [ $# -gt 0 ]; then
    uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$plog" 2>&1
    rc=$?
  fi
  grep -E "passed|failed" "$log" | tail -3 >> "$plog"
  [ "$WEB_RC" -ne 0 ] && rc=$WEB_RC
  echo "# exit_code: $rc" >> "$plog"
  record "$id" "$rc" "$plog"
}

U=tests/unit
I=tests/integration
C=tests/contract
S=tests/security
OPS="$C/test_operations.py"

run FR-09.1 "$OPS" -k "inspect"
run FR-09.2 "$OPS" -k "parse_creates or compare"
run FR-09.3 "$OPS" -k "verify"
run FR-09.4 "$OPS" -k "extract"
run FR-09.5 "$OPS" "$U/test_classify_split.py" -k "classify or split or section"
run FR-09.6 "$OPS" "$I/test_relation_graph.py" -k "graph"
run FR-09.7 "$OPS" -k "evaluate or compare"
run FR-09.8 "$I/test_schema_registry.py" "$U/test_schema_compiler.py"
run FR-09 "$OPS" "$C/test_api.py"
run FR-11 "$U/test_export_formats.py" "$U/test_cli.py" "$U/test_sdk_transport.py" tests/e2e/test_fresh_client.py \
  "$OPS" -k "export or cli or sdk or fresh or formats or Export or transport or retry or page"
run FR-19.1 "$U/test_dataset_factory.py" "$U/test_synth.py"
run FR-19.2 "$U/test_synth.py" "$U/test_dataset_factory.py" -k "text_layer or fonts or inside or contradictory or build"
run FR-19.3 "$U/test_dataset_factory.py" tests/cv/test_cv_geometry.py -k "raster or degrade or geometry"
run FR-19.4 "$U/test_dataset_factory.py" -k "geometry_and_labels or raster or contradictory"
run FR-19.5 "$U/test_dataset_factory.py" -k "frozen or reproducible or tampering or cli"
run FR-19.6 "$U/test_dataset_factory.py" -k "build_is_frozen or cli"
run FR-19.7 "$I/test_feedback_pool.py" "$I/test_review_handoff.py" -k "corrections or two_person or claims"
run FR-12 "$U/test_dataset_factory.py" "$U/test_eval_framework.py" tests/evaluation/test_cer.py
run FR-20.1 tests/evaluation/test_cer.py "$U/test_eval_framework.py" -k "cer or normalization or denominator"
run FR-20.2 "$U/test_eval_metrics.py" "$I/test_phase5_eval.py" -k "teds or cell or box or reading or grounded or phase5"
run FR-20.3 "$U/test_eval_metrics.py" "$U/test_eval_framework.py" -k "injection or field_outcomes or alignment"
run FR-20.4 "$U/test_eval_metrics.py" -k "judge"
run FR-20.5 "$U/test_eval_metrics.py" -k "kappa"
run FR-20.6 "$U/test_eval_metrics.py" "$U/test_eval_framework.py" "$I/test_phase5_eval.py" -k "resource or percentiles or phase5"
run FR-20.7 "$U/test_eval_framework.py" "$I/test_phase5_eval.py" -k "registry or phase5"
run FR-20.8 "$U/test_eval_framework.py" -k "bootstrap or holm or strata"
web FR-20.9 "$I/test_benchmark_arena.py"
run FR-21.4 "$U/test_classify_split.py" "$OPS" -k "classify or split or section"
run FR-22.4 "$I/test_lifecycle.py"
run FR-22.5 "$I/test_review_handoff.py"
run FR-22.6 "$S/test_oidc_sso.py"
web FR-23.1 "$I/test_page_outcomes.py" "$I/test_web_app.py"
web FR-23.2 "$I/test_table_grid_pipeline.py"
web FR-23.3 "$OPS" -k "compare"
web FR-23.4 "$I/test_web_app.py"
web FR-34.1 "$I/test_web_app.py"
web FR-34.2
web FR-34.3 "$I/test_web_app.py"
web FR-34.4 "$I/test_web_app.py"
run FR-24.4 "$U/test_dataset_factory.py" "$U/test_eval_framework.py" -k "group or frozen or registry or strata"
run FR-28.4 "$OPS" "$C/test_api.py" -k "capabilities or cursor or envelope or error or bounded"
run FR-29.2 "$I/test_memory_governance.py" -k "write_path or alias"
run FR-29.3 "$I/test_memory_governance.py" -k "alias or revocation"
run FR-29.4 "$I/test_memory_governance.py" -k "revocation or delete"
run FR-29.5 "$I/test_memory_eval.py"
run FR-30.3 "$I/test_skill_governance.py"
run FR-30.4 "$I/test_cases.py"
run FR-30.5 "$I/test_skill_governance.py" "$I/test_memory_governance.py" "$I/test_cases.py" "$I/test_web_app.py"
run FR-31.3 "$I/test_memory_eval.py" "$I/test_phase5_eval.py"
run FR-32.4 "$OPS" -k "usage"
run FR-32.5 tests/e2e/test_fresh_client.py
run FR-32.6 "$U/test_suites.py"
run FR-33.6 "$S/test_deepseek_contract_suite.py"
run FR-36.5 "$U/test_eval_framework.py" "$I/test_phase5_eval.py"
run FR-37.6 "$I/test_context_eval.py" tests/agent/test_context_assembly.py
run FR-38.7 "$I/test_phase5_eval.py" tests/agent/test_crash_matrix.py "$I/test_fault_matrix.py"

# Carry-over rows from earlier phases closed during Phase 5.
run FR-02.2 "$I/test_native_text_layer.py"
run FR-14.7 "$I/test_native_text_layer.py" -k "hybrid or native_page"
run FR-27.5 "$I/test_wave_dispatch.py"
run FR-28.1 tests/agent/test_tool_results.py
run FR-37.2 "$I/test_schema_extraction_pipeline.py" -k "assembled_context or over_budget"
run FR-37.5 "$I/test_schema_extraction_pipeline.py" -k "assembled_context or over_budget"
run NFR-06 "$I/test_observability.py"
run FR-03 tests/cv/test_cv_geometry.py
web FR-16.4 "$I/test_schema_registry.py"
web FR-18.8 "$I/test_relation_graph.py"
run P4-F5 "$U/test_table_word_split.py" "$I/test_table_grid_pipeline.py"
run P4-F6 "$U/test_extraction.py" "$I/test_row_truncation_repair.py" "$U/test_repair_policy.py"
