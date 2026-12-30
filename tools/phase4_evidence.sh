#!/usr/bin/env bash
# Phase-4 evidence: run each requirement's tests and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-4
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
    echo "# scope: mock (synthetic fixtures, fixture/scripted providers, fake egress transport; no live provider)"
    echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"
  } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  printf '%s\t%s\t%s\n' "$id" "$rc" "$(grep -Eo '[0-9]+ passed[^=]*' "$log" | tail -1)" >> "$OUT/exit-codes.tsv"
}

U=tests/unit
I=tests/integration
A=tests/agent
R=tests/relations/test_relations.py
run FR-16.1 "$U/test_schema_compiler.py" -k "templates or digest or rejections or depth or ref_fan or patterns or pydantic"
run FR-16.2 "$I/test_schema_registry.py" -k "lifecycle or frozen or pin"
run FR-16.3 "$U/test_schema_compiler.py" -k "cross_field or semantic"
run FR-16.5 "$I/test_schema_registry.py" -k "drafts"
run FR-16.6 "$U/test_schema_compiler.py" "$I/test_schema_extraction_pipeline.py" -k "templates or rules_extraction"
run FR-17.1 "$I/test_schema_extraction_pipeline.py" "$U/test_extraction.py" -k "rules or remote or unconfigured"
run FR-17.2 "$U/test_extraction.py" -k "context or chunks or short_citation or long_table"
run FR-17.3 "$U/test_extraction.py" -k "normalizers or parser or normalized_value"
run FR-17.4 "$U/test_extraction.py" "$U/test_address_regression.py" "$U/test_party_roles.py" \
  tests/security/test_evidence_forgery.py \
  -k "grounding or stacked or address or subfields or omissions or fabricate or forg or party or cue or role or context"
run FR-17.5 "$U/test_extraction.py" -k "provenance or derivation or normalized_value"
run FR-17.6 "$U/test_extraction.py" "$I/test_schema_extraction_pipeline.py" -k "conflict or fabricat"
run FR-17.7 "$U/test_extraction.py" "$U/test_long_arrays.py" -k "merge or long_table or cross_row or rows or logical or broken or failed_chunks"
run FR-17.8 "$U/test_extraction.py" "$A/test_prompt_injection_denial.py" "$I/test_schema_extraction_pipeline.py" \
  -k "fake_citations or fabricate or injection or deny or plan_grant or parser"
run FR-18.1 "$R" "$I/test_relation_graph.py" -k "dangling or containment or round_trip or invoice_graph or permissions"
run FR-18.2 "$R" -k "hungarian or kv_"
run FR-18.3 "$R" tests/cv/test_ruled_tables.py -k "header or numeric_first or grid or tables or merge"
run FR-18.4 "$R" "$I/test_relation_graph.py" -k "continuation or long_invoice"
run FR-18.5 "$R" -k "xref or page_reference"
run FR-18.6 "$R" -k "entities"
run FR-18.7 "$R" "$I/test_relation_graph.py" -k "consistency or invalidate or reviewed_edits"
run FR-30.1 "$A/test_skill_manifest.py" -k "builtin or publication or symlinked"
run FR-30.2 "$A/test_skill_manifest.py" "$I/test_skill_pipeline.py" \
  -k "selection or pins or tool_intersection or loading or line_item_skill or narrows or tampered or options or json_safe"
run FR-32.2 "$U/test_long_arrays.py" "$U/test_extraction.py" "$I/test_relation_graph.py" \
  -k "row or long or merge or duplicates"
run FR-32.3 "$U/test_schema_compiler.py" "$I/test_schema_registry.py" -k "semantic_diff or drafts or lifecycle"
run FR-33.3 tests/security/test_egress.py "$I/test_schema_extraction_pipeline.py" \
  -k "chat or remote or approved_synthetic or relabeled"
run FR-37.3 "$A/test_retrieve.py" "$I/test_review_handoff.py" -k "lookups or scope or adjacency or truncation or outranks or shape or evidence_reads"
run FR-38.5 "$I/test_review_handoff.py" "$U/test_replay_options.py"
