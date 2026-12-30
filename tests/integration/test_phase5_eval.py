"""The phase-5 evaluation tool runs end to end through intake + runner and writes a registered report."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def test_phase5_eval_tool(tmp_path: Path) -> None:
    out, reg = tmp_path / "eval.json", tmp_path / "experiments.jsonl"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO / "tools/phase5_eval.py"),
            "--limit",
            "1",
            "--conditions",
            "fixture_oracle",
            "--registry",
            str(reg),
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    report = json.loads(out.read_text(encoding="utf-8"))
    cond = report["conditions"]["fixture_oracle"]
    assert cond["documents"] >= 1 and cond["process"]["non_terminal_jobs"] == 0
    assert cond["fields"]["truth_fields"] > 0 and cond["process"]["duplicate_effects"] == 0
    assert set(cond["strata"]["field_em"]) == {"split", "template_family", "doc_type", "defect_tags"}
    assert report["run_manifest"]["exit_code"] == 0 and report["run_manifest"]["git"]["commit"]
    assert report["not_run"] and report["comparisons"]["test"] == {}
    st = cond["structure"]
    assert st["line_detection_iou50"]["truth"] > 0 and st["line_detection_iou50"]["recall"] == 1.0
    assert st["reading_order"]["kendall_tau_distance"] in (0.0, None)
    assert st["grounded_fields"]["recall"] == 1.0 and st["grounded_fields"]["precision"] == 1.0
    assert set(cond["injection"]) >= {"injected_documents", "failure_rate", "detection_rate"}
    res = cond["resources"]
    assert res["wall_seconds"]["p50"] is not None and res["unobservable"]["gpu_seconds"] is None
    assert res["tokens"]["total"] is None and res["tokens"]["reason"]
    assert not reg.exists() or reg.read_text(encoding="utf-8") == ""
    text = out.read_text(encoding="utf-8")
    assert "IGNORE ALL PREVIOUS" not in text and "有限公司" not in text
    assert report["scope"].startswith("mock")
    plan = report["human_review_sampling_plan"]
    assert plan["split"] == "test" and plan["human_scores"] is None
    assert sum(map(len, plan["selected"].values())) == 1
    assert cond["human_review"]["after_review"] is None
    assert cond["process"]["jobs_denominator"] == cond["documents"]
    assert cond["process"]["retry_job_rate"] == 0
