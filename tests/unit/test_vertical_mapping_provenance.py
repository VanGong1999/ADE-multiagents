"""Projected strip boxes carry their real localization provenance after a vertical ROI repair."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from omniocr.app_context import build_context
from omniocr.domain.ir import Candidate
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.pipeline.runner import Runner, reconcile


def test_restacked_boxes_are_aligned_source_envelopes_not_native_detections(tmp_path: Path) -> None:
    runner = build_context(tmp_path / "var").runner()
    result = EngineResult(
        "E09",
        "synthetic-tsv",
        [RawObservation("line", "合成文字", [(10, 5), (30, 5), (30, 15), (10, 15)])],
        b"synthetic raw response",
        "text/plain",
        "mock",
        lineage="synthetic",
    )
    projected = runner._roi_candidates(
        None,  # type: ignore[arg-type]  # this pure projection does not read a lease
        {"index": 0},
        result,
        "raw-synthetic",
        1.0,
        100,
        200,
        [[10, 30, 2, 4, 22, 14]],
    )
    [candidate] = projected["cands"]
    assert candidate["data"]["polygon"] == [[102.0, 204.0], [122.0, 204.0], [122.0, 214.0], [102.0, 214.0]]
    assert candidate["data"]["localization"] == "aligned"
    assert candidate["data"]["granularity"] == "line"
    assert candidate["data"]["raw_artifact_id"] == "raw-synthetic"


def test_vertical_repair_keeps_independent_conflicting_evidence_active() -> None:
    polygon = [(10.0, 10.0), (20.0, 10.0), (20.0, 80.0), (10.0, 80.0)]

    def candidate(cid: str, engine: str, text: str, attempt: str = "old") -> dict:
        return Candidate(
            candidate_id=cid,
            engine_id=engine,
            engine_version="synthetic",
            attempt_id=attempt,
            page_index=0,
            granularity="line",
            text=text,
            polygon=polygon,
            localization="native",
            raw_artifact_id="raw-synthetic",
        ).model_dump(mode="json")

    base = [candidate("old-local", "E09", "购方信息"), candidate("independent", "E01", "销售方信息")]
    new = candidate("repair", "E09", "购买方信息", "new-attempt")
    new["repair_attempt_id"] = "repair-attempt"
    render = {
        "source_sha256": "0" * 64,
        "pages": [
            {
                "index": 0,
                "width_px": 100,
                "height_px": 100,
                "dpi": 200,
                "artifact_id": "art",
                "sha256": "1" * 64,
            }
        ],
    }
    recog = {
        "engines": {
            "0": {
                "E09": {"engine": "E09", "status": "ok", "lineage": "local"},
                "E01": {"engine": "E01", "status": "ok", "lineage": "independent"},
            }
        }
    }
    initial = reconcile("doc", render, recog, base, ["E09", "E01"])
    # Only persistence reads are doubled; reconciliation and arbitration remain the real code.
    session = MagicMock()
    session.execute.return_value.scalars.return_value.all.return_value = [
        SimpleNamespace(
            id=c["candidate_id"],
            engine_id=c["engine_id"],
            page_index=c["page_index"],
            attempt_id=c["attempt_id"],
            purged_at=None,
            data=c,
        )
        for c in base
    ]
    db = MagicMock()
    db.tenant_session.return_value.__enter__.return_value = session
    receiver = SimpleNamespace(d=SimpleNamespace(db=db), _prev=lambda *_: {})
    receiver._original_candidates = Runner._original_candidates
    receiver._attach_tables = Runner._attach_tables.__get__(receiver)
    receiver._native_groups = Runner._native_groups.__get__(receiver)
    updated = Runner._re_reconcile(
        receiver,  # type: ignore[arg-type]
        SimpleNamespace(scope=None, job_id="job"),  # type: ignore[arg-type]
        initial,
        render,
        recog,
        [
            {
                "page_index": 0,
                "engine_id": "E09",
                "attempt_id": "new-attempt",
                "parent": None,
                "lineage": "local",
                "data": new,
            }
        ],
        {"engines": ["E09", "E01"]},
        [(0, "E09", (0, 0, 30, 100), "new-attempt")],
    )
    [line] = [a for a in updated.pages[0].atoms if a.kind == "line"]
    assert line.disposition.value == "needs_review"
    assert "independent" in line.candidate_ids
    assert "old-local" not in line.candidate_ids
