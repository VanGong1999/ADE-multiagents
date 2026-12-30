"""Content-free projection of stored local repair records for the job workbench."""

from typing import Any


def summary(record: dict[str, Any], *, show_geometry: bool) -> dict[str, Any]:
    diagnoses = []
    for d in record["diagnoses"]:
        row = {key: d.get(key) for key in ("diagnosis_id", "kind", "page_index", "severity")}
        row["region"] = d.get("region") if show_geometry else None
        if show_geometry and d["kind"] == "party_line":
            row["observed_chars"] = d["evidence"]["observed_chars"]
        diagnoses.append(row)
    attempts = []
    for a in record["attempts"]:
        row = {
            key: a.get(key)
            for key in ("attempt_id", "diagnosis_id", "action", "status", "reason", "engine", "elapsed_ms")
        }
        row["roi"] = a.get("roi") if show_geometry else None
        row["input_revision_sha"] = a.get("input_revision_sha")
        row["candidate_count"] = len(a["candidate_ids"]) if "candidate_ids" in a else None
        row["page_calls_left"] = (a.get("budget_after") or {}).get("page_calls_left")
        delta = a.get("evidence_change") or {}
        row["evidence_change"] = {
            k: delta[k]
            for k in ("covered_before", "covered_after", "filled_before", "filled_after", "row_coverage")
            if k in delta
        }
        if show_geometry and (raster := a.get("raster")):
            row["raster"] = {k: raster[k] for k in ("state", "variant", "width", "height", "bytes")}
        mapping = a.get("coordinate_mapping") or {}
        if show_geometry and mapping.get("version") == "pdf-roi-v1":
            row["render"] = {k: mapping[k] for k in ("base_dpi", "dpi", "domain", "roi_to_base")}
        if show_geometry and mapping.get("version") == "contract-line-v1":
            row["contract_line"] = {
                "width": mapping["domain"][2],
                "height": mapping["domain"][3],
                "scale": 0.8,
                "characters": delta.get("reread_chars"),
                "role": delta.get("role"),
            }
        if scope := a.get("table_scope"):
            row["table_scope"] = {key: scope[key] for key in ("inside_lines", "excluded_lines")}
        attempts.append(row)
    return {
        "policy_version": record["policy_version"],
        "diagnoses": diagnoses,
        "attempts": attempts,
        "skipped_steps": record["skipped_steps"],
    }
