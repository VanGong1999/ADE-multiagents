#!/usr/bin/env bash
# Phase-1 evidence: run each requirement's tests and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-1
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
    echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"
  } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  printf '%s\t%s\t%s\n' "$id" "$rc" "$(grep -Eo '[0-9]+ passed[^=]*' "$log" | tail -1)" >> "$OUT/exit-codes.tsv"
}

A=tests/agent/test_agent_contracts.py
run FR-08-S tests/unit/test_ir.py tests/property/test_geometry.py tests/integration/test_migrations.py
run FR-21.1 "$A::test_port_schemas_are_closed" "$A::test_invalid_produced_handoff_fails_without_retry" \
  "$A::test_tampered_upstream_handoff_is_rejected_on_consume" "$A::test_page_class_is_measured_per_page" \
  tests/agent/test_prompt_injection_denial.py
run FR-21.2-S tests/agent/test_reservation_race.py tests/integration/test_lease_fencing.py tests/integration/test_idempotency.py
run FR-21.3-S tests/integration/test_cancel_and_late_result.py "tests/contract/test_api.py::test_sse_with_short_lived_token_and_resume" \
  "tests/contract/test_api.py::test_sse_cursor_bounds"
run FR-22.1 tests/security/test_api_keys.py "tests/security/test_tenant_isolation.py::test_api_key_lifecycle" \
  "tests/security/test_tenant_isolation.py::test_plaintext_key_not_stored" \
  "tests/security/test_tenant_isolation.py::test_key_from_other_tenant_cannot_be_replayed_with_swapped_tenant" \
  "tests/contract/test_api.py::test_revoked_key_loses_downloads_and_event_replay" \
  "tests/contract/test_api.py::test_stream_token_dies_when_roles_shrink"
run FR-22.2 tests/security/test_tenant_isolation.py "tests/contract/test_api.py::test_cross_tenant_reads_are_indistinguishable_404" \
  "tests/security/test_visibility_and_cache.py::test_cache_is_scoped_by_tenant" \
  "tests/integration/test_migrations.py::test_every_table_has_tenant_column_and_rls_list_is_complete" \
  "tests/integration/test_migrations.py::test_app_role_cannot_touch_system_tables"
run FR-27.1 "$A::test_single_committer_and_fingerprints" "$A::test_agent_spec_drift_after_pinning_fails_closed" \
  "tests/agent/test_agent_vertical_slice.py::test_normal_run_follows_pinned_plan"
run FR-27.3 "$A::test_work_envelope_is_pinned" "$A::test_recipient_does_not_inherit_sender_tools" \
  "$A::test_persisted_manifests_carry_fr37_fields" "tests/agent/test_agent_vertical_slice.py::test_critical_fields_pause_for_review"
run FR-28.1 "$A::test_tool_arg_schema_is_closed" "$A::test_broker_denies_schema_violation_and_records_it" \
  "$A::test_tool_outcomes_are_recorded" "tests/agent/test_prompt_injection_denial.py::test_plan_cannot_grant_unregistered_tools"
run FR-28.2 "$A::test_broker_rechecks_scope_and_target" "$A::test_submitter_revoked_mid_run_stops_further_effects" \
  tests/agent/test_prompt_injection_denial.py "tests/integration/test_retry_policy.py::test_retry_attempt_is_reauthorized_and_succeeds"
run FR-29.1 "$A::test_working_memory_keeps_pinned_and_required" "$A::test_persisted_manifests_carry_fr37_fields"
run FR-33.1 "tests/security/test_egress.py::test_secret_isolation_scan" "tests/security/test_egress.py::test_secret_never_renders" \
  "tests/security/test_egress.py::test_registry_rejects_unsafe_entries" \
  "tests/security/test_egress.py::test_registry_file_with_secret_value_is_rejected" \
  "tests/unit/test_cli.py::test_doctor_reports_without_secrets"
run FR-33.2 tests/security/test_egress.py "tests/security/test_visibility_and_cache.py::test_derivatives_inherit_stricter_class_and_lineage"
run FR-35.1 tests/security/test_trust_boundaries.py "tests/unit/test_adr_compat.py::test_deployment_units_reference_existing_code"
run FR-35.2 tests/security/test_visibility_and_cache.py tests/security/test_tombstone.py \
  "tests/contract/test_api.py::test_hidden_artifacts_not_downloadable_before_commit"
run FR-37.1 "$A::test_document_content_cannot_enter_privileged_layers" "$A::test_persisted_manifests_carry_fr37_fields" \
  "tests/agent/test_prompt_injection_denial.py::test_context_manifest_blocks_unauthorized_materialization"
run FR-01.1-S tests/contract/test_providers.py tests/contract/test_missing_geometry_score.py
run FR-02.1-S tests/security/test_sandbox_limits.py "tests/integration/test_page_outcomes.py::test_bad_pdf_fails_without_retry" \
  "tests/unit/test_cli.py::test_inspect_classifies_corrupt"
run FR-02.4-S "tests/integration/test_page_outcomes.py::test_failed_page_makes_job_partial_with_review" \
  "tests/security/test_sandbox_limits.py::test_oversize_upload_rejected_and_staging_cleaned" \
  "tests/unit/test_config.py::test_disk_admission_budget"
run FR-09-S tests/contract/test_api.py tests/e2e/test_vertical_slice.py::test_http_vertical_slice
run FR-11-S tests/unit/test_cli.py "tests/agent/test_agent_vertical_slice.py::test_export_is_pinned_to_one_revision" \
  "tests/contract/test_api.py::test_export_tamper_and_injection_guards"
run FR-13-S tests/unit/test_tooling.py tests/unit/test_adr_compat.py
run FR-14.1-S tests/contract/test_missing_geometry_score.py "tests/unit/test_ir.py::test_missing_geometry_must_be_unavailable"
run FR-14.5-S "tests/unit/test_ir.py::test_evidence_resolution_failures"
run FR-17.8-S "tests/agent/test_agent_vertical_slice.py::test_malicious_document_is_vetoed_without_changing_the_plan" \
  tests/agent/test_prompt_injection_denial.py
run FR-19-S tests/unit/test_synth.py
run FR-20.1-S tests/evaluation/test_cer.py
run FR-22.5-S "tests/agent/test_agent_vertical_slice.py::test_critical_fields_pause_for_review"
run FR-24.2-S tests/contract/test_missing_geometry_score.py "tests/unit/test_ir.py::test_probability_requires_calibration"
run FR-38.3-S tests/integration/test_page_outcomes.py
run FR-38.4-S tests/integration/test_lease_fencing.py tests/integration/test_cancel_and_late_result.py
run NFR-01-S tests/security/test_sandbox_limits.py "tests/contract/test_providers.py::test_tesseract_rejects_language_injection"
run NFR-02-S "tests/contract/test_api.py::test_auth_required" "tests/contract/test_api.py::test_viewer_cannot_create" \
  "tests/security/test_tombstone.py::test_viewer_cannot_delete"
run NFR-05-S "tests/unit/test_config.py::test_disk_admission_budget" "tests/security/test_sandbox_limits.py"
run OFFLINE-REAL "tests/contract/test_providers.py::test_tesseract_offline_real_on_synthetic_page" \
  "tests/e2e/test_vertical_slice.py::test_cli_vertical_slice"
cat "$OUT/exit-codes.tsv"
