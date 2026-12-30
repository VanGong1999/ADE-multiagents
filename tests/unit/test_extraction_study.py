"""Check complete field denominators, conflicts and strict historical-run projection."""

import json

import pytest
from tools.build_extraction_study import REPORTS, compute, text_comparison
from tools.deepseek_extract_eval import _score

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("conflict,model,match", [(False, True, 1), (True, True, 0), (False, False, 0)])
def test_rules_alone_and_conflict_do_not_credit_a_model_match(conflict, model, match):
    field = {
        "name": "contract_no",
        "normalized": "fixture",
        "disposition": "needs_review",
        "sources": ["rules", "DS-CHAT"] if model else ["rules"],
        "evidence": [{"page_index": 0, "atom_id": "p0-l0"}],
        "reasons": ["FIELD_CONFLICT"] if conflict else [],
    }
    by_field = {}
    scores = _score([field], {"contract_no": "fixture"}, by_field)
    assert scores["expected"] == 6 and scores["missing"] == 5
    assert scores["correct"] == scores["grounded_matches"] == scores["rules_supported"] == 1
    assert scores["model_supported"] == int(model)
    assert scores["model_supported_matches"] == match
    assert scores["source_conflicts"] == int(conflict)
    assert "fixture" not in json.dumps(by_field)
    no_evidence = _score([field | {"evidence": []}], {"contract_no": "fixture"}, {})
    assert no_evidence["model_supported_matches"] == no_evidence["grounded_matches"] == 0


@pytest.mark.parametrize("invalid", ["missing_call", "usage", "samples", "injected", "failure", "fields"])
def test_inconsistent_history_cannot_be_published(tmp_path, invalid):
    data = json.loads((REPORTS / "live/deepseek-extract-eval.json").read_text())
    model = data["modes"]["DS-CHAT"]
    if invalid == "missing_call":
        model["outcomes"]["remote_succeeded"] -= 1
    elif invalid == "usage":
        model["usage"]["total_tokens"] -= 1
    elif invalid == "samples":
        data["inputs"]["seeds"][0] -= 1
    elif invalid == "injected":
        model["outcomes"]["injected:correct"] -= 1
    elif invalid == "failure":
        model["outcomes"]["remote_failed"] = 1
    else:
        model["per_field"]["contract_no"]["correct"] -= 1
    path = tmp_path / "inconsistent.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        text_comparison(path, 33000, 20, standalone=True)


def test_study_exposes_only_numeric_model_results_and_public_labels():
    study = compute()
    assert [r["method"] for r in study["modes"]] == ["rules", "rules+DS-CHAT"]
    model = study["standalone"]["modes"][1]
    assert model["method"] == "DS-CHAT" and model["tokens"] == 20987
    assert model["requests"] == model["succeeded"] == 20
    assert model["correct"] == 120 and model["injected_matches"] == 36
    assert all(
        k not in json.dumps(study) for k in ["seeds", "approval", "sha256", "usage_after", "credential"]
    )


@pytest.mark.parametrize("invalid", ["source", "version", "attempts", "budget", "missing", "summary"])
def test_retry_projection_rejects_changed_inputs_and_totals(tmp_path, invalid):
    from tools.build_extraction_study import retry_comparison

    data = json.loads((REPORTS / "phase-48/paired.json").read_text())
    row = data["pairs"][2]["scoped_retry"]
    if invalid in {"source", "version"}:
        row[invalid] = "other"
    elif invalid == "attempts":
        row[invalid] = [1, 2]
    elif invalid == "budget":
        row[invalid]["limit_units"] += 1
    elif invalid == "missing":
        row["fields"].pop("amount")
    else:
        data["summary"]["control"]["received"] += 1
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        retry_comparison(path)


@pytest.mark.parametrize("fault", ["repeated", "combined", "summary", "location", "advisory", "workflow"])
def test_invalid_engine_comparison_cannot_be_published(tmp_path, fault):
    from tools.build_extraction_study import engine_comparison

    for filename in ("engines", "confirmation", "development", "dual"):
        doc = json.loads((REPORTS / f"phase-49/{filename}.json").read_text())
        if filename == "engines":
            rows = doc["rows"]
            if fault == "repeated":
                rows[0]["source"] = rows[1]["source"]
            if fault == "combined":
                rows[0]["dual"]["words"] = "missing"
                doc["counts"]["dual"]["words"] = {"exact": 35, "missing": 1}
            if fault == "summary":
                doc["counts"]["E09"]["words"]["exact"] += 1
            if fault == "location":
                rows[0]["E02"]["located_lines"] = 1
        if filename == "dual" and fault == "workflow":
            doc["after"][0]["located"] = False
        if filename == "confirmation" and fault == "advisory":
            doc["rows"][0]["first"] = "correct"
        (tmp_path / f"{filename}.json").write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        engine_comparison(tmp_path)


@pytest.mark.parametrize("defect", ["duplicate", "route", "grades", "totals", "source"])
def test_language_study_validates_pairing_and_counts(tmp_path, defect):
    from tools.build_extraction_study import language_comparison

    root = REPORTS / "phase-50"
    dev = json.loads((root / "development.json").read_text())
    run = json.loads((root / "confirmation.json").read_text())
    row = run["rows"][1]
    if defect == "duplicate":
        row["source"] = dev["rows"][1]["source"]
    elif defect == "route":
        row["auto"]["language"] = "chi_sim"
    elif defect == "grades":
        row["auto"]["fields"]["tax_rate"] = "absent"
    elif defect == "totals":
        run["totals"]["auto"]["exact"] += 1
    else:
        row["source"] = "forbidden"
    for report in (dev, run):
        (tmp_path / (report["series"] + ".json")).write_text(json.dumps(report))
    with pytest.raises(ValueError):
        language_comparison(tmp_path)


@pytest.mark.parametrize("defect", ["render", "source", "angle", "field", "totals", "upright"])
def test_deskew_rejects_unpaired_results_and_score_drift(tmp_path, defect):
    from tools.build_extraction_study import deskew_comparison

    for path in (REPORTS / "phase-51").glob("confirmation-*.json"):
        report = json.loads(path.read_bytes())
        row = report["rows"][0]
        if report["mode"] == "deskew" and report["upright"] == (defect == "upright"):
            if defect == "render":
                row["original"] = row["render"]
            elif defect == "source":
                row["source"] = report["rows"][1]["source"]
            elif defect == "angle":
                row["skew"] = 40
            elif defect == "field":
                row["fields"]["amount"] = "verified"
            elif defect == "upright":
                row.update(correction=5.0, reason="corrected", render="1" * 64)
                report["totals"]["corrected"] += 1
            else:
                report["totals"]["exact"] += 1
        (tmp_path / path.name).write_text(json.dumps(report))
    with pytest.raises(ValueError):
        deskew_comparison(tmp_path)


@pytest.mark.parametrize("case", ["score", "pair", "hidden", "lost", "artifact", "version"])
def test_recovery_requires_frozen_inputs_and_harm_counts(tmp_path, case):
    from tools.build_extraction_study import recovery_comparison

    for group in ("development", "confirmation"):
        data = json.loads((REPORTS / f"phase-54/{group}.json").read_bytes())
        rows = data["rows"]
        if group == "development":
            if case == "score":
                data["totals"]["gained"] += 1
            if case == "pair":
                rows[1] = rows[0]
            if case == "hidden":
                next(r for r in rows if r["variant"] == "occlusion")["after"]["amount"] = "exact"
            if case == "lost":
                rows[0]["before"]["amount"] = "held"
            if case == "artifact":
                next(r for r in rows if r["variant"] == "motion_blur")["input_sha256"] = None
            if case == "version":
                data["method"] = "other"
        (tmp_path / f"{group}.json").write_text(json.dumps(data))
    with pytest.raises(ValueError):
        recovery_comparison(tmp_path)
