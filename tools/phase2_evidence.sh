#!/usr/bin/env bash
# Phase-2 evidence: run each requirement's tests and record the real exit code.
# Requires OMNIOCR_PG_DSN for the PostgreSQL parameters; without it the pg params are reported skipped.
set -u
cd "$(dirname "$0")/.."
OUT=docs/audit/evidence/phase-2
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
    echo "# scope: mock (synthetic fixtures, fixture provider, sandbox worker on local CPU)"
    echo "# command: uv run pytest -q -p no:cacheprovider -m 'not live' $*"
  } > "$log"
  uv run pytest -q -p no:cacheprovider -m "not live" "$@" >> "$log" 2>&1
  local rc=$?
  echo "# exit_code: $rc" >> "$log"
  printf '%s\t%s\t%s\n' "$id" "$rc" "$(grep -Eo '[0-9]+ passed[^=]*' "$log" | tail -1)" >> "$OUT/exit-codes.tsv"
}

F=tests/integration/test_fr02_inputs.py
C=tests/cv/test_cv_contract.py
run FR-02.1 "$F" tests/integration/test_page_outcomes.py \
  -k "formats or multipage or spoofed or encrypted or damaged or bad_pdf or failed_page or all_engines"
run FR-02.2 "$F" -k "classif or vector"
run FR-02.3 "$F" tests/cv/test_input_boundaries.py -k "page_to_px or identity or roi or pixel_budget or exif"
run FR-02.4 "$F" tests/integration/test_parse_projection.py tests/security/test_sandbox_limits.py \
  -k "checkpoint or blank or four_page or limit or budget"
run FR-02.5 "$F" -k "searchable or signed"
run FR-03 "$C" tests/cv/test_cv_geometry.py tests/cv/test_cv_photometric.py tests/cv/test_cv_structure.py
for i in 01 02 03 04 05 06 07 08 09 10 11 12 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 35 36 37 38 39 41 42; do
  extra=()
  case "$i" in
    23) extra=("tests/cv/test_absolute_anchors.py::test_tile_offsets_map_every_anchor_once_to_page" "$C::test_long_canvas_tiles_respect_halo_and_order") ;;
    37) extra=("$C::test_invalid_roi_is_a_defined_skip") ;;
  esac
  run "CV$i" tests/cv -k "cv$i" "${extra[@]}"
done
run CV13 "$C::test_experimental_operators_refuse" "$C::test_register_complete_and_safe_defaults"
run CV32 "$C::test_experimental_operators_refuse" "$C::test_register_complete_and_safe_defaults"
run CV33 tests/cv/test_input_boundaries.py -k "cv33 or unknown_encoding or source_bytes"
run CV34 tests/cv/test_input_boundaries.py -k "cv34"
run CV40 "$C::test_bounds_refuse_oversized_canvas" "$C::test_long_canvas_tiles_respect_halo_and_order" \
  "tests/cv/test_absolute_anchors.py::test_tile_offsets_map_every_anchor_once_to_page"
run FR-14.1 tests/grounding/test_granularity.py
run FR-14.2 tests/cv/test_absolute_anchors.py tests/property tests/unit/test_ir.py
run FR-14.3 tests/grounding/test_backproject.py
run FR-14.4 tests/grounding/test_text_align.py
run FR-14.5 tests/security/test_evidence_forgery.py tests/unit/test_ir.py -k "evidence or forg or tenant or revision or Evidence"
run FR-14.6-S tests/integration/test_parse_projection.py::test_bidirectional_lookup \
  tests/integration/test_parse_projection.py::test_viewer_gets_redacted_result_and_page
run FR-14.7 tests/grounding/test_overlap_dedupe.py
run FR-14.8 tests/grounding/test_visual_elements.py
run FR-24.1 tests/cv/test_absolute_anchors.py "$F" -k "anchor or page_to_px or roi or backmap or mesh or tile or chain or degenerate" \
  tests/cv/test_cv_geometry.py
run FR-36.1 tests/cv/test_input_boundaries.py "$C"
run FR-32.1 tests/integration/test_parse_projection.py
run TRUST tests/security/test_trust_boundaries.py
