"""FR-15: diagnose -> allowlisted ROI repair -> evidence-based acceptance, with an auditable record and
both old and new candidates kept."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import CONTRACT_FIELDS, _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.fixture import FixtureFaults
from omniocr.intake.service import OptionsRejected
from omniocr.storage.models import Artifact, CandidateRow, ReviewItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration
ACCURATE = {"fields": CONTRACT_FIELDS, "mode": "accurate"}


def _reasons(app) -> list[str]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return [r for item in s.execute(select(ReviewItem)).scalars() for r in item.reason_codes]


def _record(app, job_id: str) -> dict:  # type: ignore[no-untyped-def,type-arg]
    rep = _result(app, job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        _, blob = app.ctx.store.read(Repo(s, app.a.scope), rep["record_artifact_id"], include_hidden=True)
    return json.loads(blob)  # type: ignore[no-any-return]


def _get(app, path: str):  # type: ignore[no-untyped-def]
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        return c.get(path, headers={"Authorization": f"Bearer {app.a.api_key}"})


@pytest.fixture
def truncated(tmp_path: Path):  # type: ignore[no-untyped-def]
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(truncate_lines=2))
    return _make_app(ctx)


def test_missing_region_is_repaired_on_the_roi_and_gap_clears(truncated) -> None:  # type: ignore[no-untyped-def]
    app = truncated
    res = app.submit(generate(11, pages=1), "k", options=ACCURATE)
    app.ctx.runner().run_until_idle()
    ver = _result(app, res.job_id, "verify")
    assert ver["coverage"]["0"]["status"] == "gaps"
    rep = _result(app, res.job_id, "repair")
    assert rep["diagnoses"] >= 1 and rep["accepted"] >= 1
    assert rep["exit_reason"] == "evidence_sufficient", rep
    assert rep["verification"]["coverage"]["0"]["status"] == "complete"
    assert not [r for r in _reasons(app) if r.startswith("COVERAGE_GAP")]

    record = _record(app, res.job_id)
    acc = [a for a in record["attempts"] if a["status"] == "accepted"]
    assert acc and all(a["policy_version"] == "repair-rules-v16" and a["actor"] == "machine" for a in acc)
    a0 = acc[0]
    for key in (
        "diagnosis_id",
        "action",
        "roi",
        "engine",
        "fingerprint",
        "input_revision_sha",
        "budget_after",
    ):
        assert a0.get(key) is not None, key
    assert a0["evidence_change"]["covered_after"] >= 0.5
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = s.execute(select(CandidateRow).where(CandidateRow.job_id == res.job_id)).scalars().all()
        repaired = [r for r in rows if "repair_attempt_id" in r.data]
        assert repaired and len(rows) > len(repaired)  # old candidates are kept beside the new ones
        assert {r.data["repair_attempt_id"] for r in repaired} >= {a0["attempt_id"]}

    out = _get(app, f"/api/v1/jobs/{res.job_id}/repairs")
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["machine"]["exit_reason"] == "evidence_sufficient"
    assert body["machine"]["repaired_revision_used"] is True
    endpoint = f"/api/v1/jobs/{res.job_id}/repairs"
    summary = _get(app, endpoint + "?detail=summary&attempt=1").json()["machine"]
    found = next(a for a in summary["attempts"] if a["status"] == "accepted")
    assert found["roi"] == a0["roi"] and found["evidence_change"]["covered_after"] >= 0.5
    assert all("evidence" not in d for d in summary["diagnoses"])
    assert all("raw_artifact_id" not in a for a in summary["attempts"])
    assert _get(app, endpoint + "?detail=summary&attempt=2").json()["machine"] is None
    from tests.integration.test_parse_projection import _viewer_key

    with TestClient(create_app(app.ctx)) as client:
        response = client.get(endpoint, headers={"Authorization": f"Bearer {_viewer_key(app)}"})
    assert response.status_code == 200
    restricted = response.json()["machine"]
    assert all("evidence" not in d and d["region"] is None for d in restricted["diagnoses"])
    assert all("raw_artifact_id" not in a and a["roi"] is None for a in restricted["attempts"])

    assert any(a["status"] == "accepted" for a in body["machine"]["attempts"])
    queue = [c for r in body["human_review_queue"] for c in r["reason_codes"]]
    assert not [c for c in queue if c.startswith("COVERAGE_GAP")]
    other = _make_app(app.ctx)
    assert _get(other, f"/api/v1/jobs/{res.job_id}/repairs").status_code == 404


def test_repaired_text_reaches_the_committed_revision(truncated) -> None:  # type: ignore[no-untyped-def]
    app = truncated
    doc = generate(11, pages=1)
    res = app.submit(doc, "k", options=ACCURATE)
    app.ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        draft = s.get(Artifact, rep["repaired_ir_artifact_id"])
        assert draft is not None and draft.kind == "draft_ir"
    out = _get(app, f"/api/v1/jobs/{res.job_id}/result")
    assert out.status_code == 200, out.text
    text = json.dumps(out.json(), ensure_ascii=False)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        repaired = [
            r.data["text"]
            for r in s.execute(select(CandidateRow).where(CandidateRow.job_id == res.job_id)).scalars()
            if r.data.get("repair_accepted") and r.data["granularity"] == "line"
        ]
    assert repaired and all(t in text for t in repaired)


def test_clean_document_needs_no_repair(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(11, pages=1), "k")
    app.ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    assert rep["exit_reason"] == "no_diagnoses" and rep["attempts"] == 0
    assert rep["repaired_ir_artifact_id"] is None


def test_balanced_budget_hands_the_rest_to_a_human(truncated) -> None:  # type: ignore[no-untyped-def]
    app = truncated
    res = app.submit(generate(11, pages=1), "k")
    app.ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    record = _record(app, res.job_id)
    sent = [a for a in record["attempts"] if a["status"] not in ("skipped", "handed_to_human")]
    assert len(sent) == 6 - 1  # balanced: 6 calls per page, recognition used 1
    assert rep["accepted"] == len(sent) and rep["exit_reason"] == "human_review"
    assert any(a["reason"] == "page_budget_exhausted" for a in record["attempts"])
    assert sum(r.startswith("COVERAGE_GAP") for r in _reasons(app)) == 1


def test_repair_off_hands_every_diagnosis_to_a_human_without_calls(truncated) -> None:  # type: ignore[no-untyped-def]
    app = truncated
    res = app.submit(generate(11, pages=1), "k", options={**ACCURATE, "repair": "off"})
    app.ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    record = _record(app, res.job_id)
    assert rep["diagnoses"] >= 1 and rep["attempts"] == 0 and rep["accepted"] == 0
    assert rep["exit_reason"] == "human_review" and rep["repaired_ir_artifact_id"] is None
    assert {a["reason"] for a in record["attempts"]} == {"repair_off"}
    assert any(r.startswith("COVERAGE_GAP") for r in _reasons(app))
    with pytest.raises(OptionsRejected, match="repair must be auto or off"):
        app.submit(generate(12, pages=1), "k2", options={"repair": "sometimes"})


def test_fast_mode_budget_stops_repair(tmp_path: Path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(truncate_lines=2))
    app = _make_app(ctx)
    res = app.submit(generate(11, pages=1), "k", options={"fields": CONTRACT_FIELDS, "mode": "fast"})
    ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    record = _record(app, res.job_id)
    assert rep["attempts"] == 2 - 1  # fast: 2 calls per page, recognition used 1
    assert any(a["reason"] == "page_budget_exhausted" for a in record["attempts"])
    assert any(r.startswith("COVERAGE_GAP") for r in _reasons(app))


def test_table_padding_and_outside_child_cannot_vote_for_cell_coverage() -> None:
    from omniocr.pipeline.runner import _table_candidates

    def candidate(cid: str, top: int, parent: str | None = None) -> dict:  # type: ignore[type-arg]
        return {
            "parent": parent,
            "data": {
                "candidate_id": cid,
                "granularity": "word" if parent else "line",
                "polygon": [(10, top), (90, top), (90, top + 10), (10, top + 10)],
            },
        }

    good = candidate("good", 30)
    word = candidate("word", 30, "good")
    raw = [
        candidate("margin", 80),
        candidate("edge", 58),
        candidate("broken", 30),
        candidate("outside", 80, "broken"),
        candidate("orphan", 30, "margin"),
        good,
        word,
        {"parent": None, "data": {"granularity": "line", "candidate_id": "unknown", "polygon": None}},
    ]
    assert _table_candidates(raw, (10, 20, 100, 60)) == [good, word]
    assert len(raw) == 8


def test_roi_receipt_is_the_actual_private_crop_and_detects_a_swapped_page(truncated, tmp_path):
    import hashlib

    from omniocr.observability.replay import deterministic_replay, trace_replay
    from omniocr.storage.models import ContextManifestRow, Invocation

    app = truncated
    jid = app.submit(generate(11, pages=1), "bound-input", options=ACCURATE).job_id
    app.ctx.runner().run_until_idle()
    scope = app.a.scope
    accepted = next(a for a in _record(app, jid)["attempts"] if a["status"] == "accepted")
    with app.ctx.db.tenant_session(scope) as s:
        repo = Repo(s, scope)
        calls = list(
            s.scalars(
                repo.select(Invocation).where(
                    Invocation.job_id == jid,
                    Invocation.tool == "ocr.recognize_roi",
                    Invocation.state == "succeeded",
                )
            )
        )
        assert calls
        for inv in calls:
            _, raw = app.ctx.store.read(repo, inv.result_artifact_id, include_hidden=True)
            result = json.loads(raw)
            [aid] = inv.materialized
            stored, data = app.ctx.store.read(repo, aid, include_hidden=True)
            x0, y0, x1, y1 = result["roi"]
            assert not stored.visible and stored.job_id == jid
            assert (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")) == (
                x1 - x0,
                y1 - y0,
            )
            assert result["raster"]["sha256"] == hashlib.sha256(data).hexdigest()
            assert result["coordinate_mapping"]["input_artifact_id"] == aid
            assert result["coordinate_mapping"]["source_artifact_id"] == stored.parent_artifact_id
            assert any(
                aid in [r["ref_id"] for r in m.manifest["materialized"]]
                for m in s.scalars(
                    repo.select(ContextManifestRow).where(
                        ContextManifestRow.job_id == jid, ContextManifestRow.node_id == "repair"
                    )
                )
            )
        inv_id = next(i.id for i in calls if i.id == accepted["invocation_id"])
    assert _get(app, "/api/v1/artifacts/" + aid).status_code == 404
    summary = _get(app, f"/api/v1/jobs/{jid}/repairs?detail=summary").json()["machine"]
    row = next(a for a in summary["attempts"] if a["attempt_id"] == accepted["attempt_id"])
    assert row["raster"]["bytes"] > 0 and row["raster"]["variant"] == "none"
    assert aid not in json.dumps(summary)
    report = trace_replay(app.ctx, scope, jid)
    assert report["rasters_verified"] >= 2 and not report["raster_mismatch"]
    assert deterministic_replay(app.ctx, scope, jid, tmp_path / "valid").equal
    with app.ctx.db.tenant_session(scope) as s:
        inv = s.get(Invocation, inv_id)
        inv.materialized = [accepted["coordinate_mapping"]["source_artifact_id"]]
    report = trace_replay(app.ctx, scope, jid)
    assert report["raster_mismatch"] == [{"invocation_id": inv_id, "node_id": "repair"}]
    with pytest.raises(ValueError, match="RASTER_RECEIPT_MISMATCH"):
        deterministic_replay(app.ctx, scope, jid, tmp_path / "invalid")
    # Even a self-consistent manifest from another attempt cannot supply the receipt.
    with app.ctx.db.tenant_session(scope) as s:
        inv = s.get(Invocation, inv_id)
        _, data = app.ctx.store.read(Repo(s, scope), inv.result_artifact_id, include_hidden=True)
        original = json.loads(data)
        inv.materialized = [original["input_artifact_id"]]
        context = s.get(ContextManifestRow, original["input_manifest_id"])
        context.manifest = {**context.manifest, "attempt_id": inv.attempt + 1}
        context.digest = hashlib.sha256(json.dumps(context.manifest, sort_keys=True).encode()).hexdigest()
    report = trace_replay(app.ctx, scope, jid)
    assert report["raster_mismatch"] == [{"invocation_id": inv_id, "node_id": "repair"}]
    with pytest.raises(ValueError, match="RASTER_RECEIPT_MISMATCH"):
        deterministic_replay(app.ctx, scope, jid, tmp_path / "wrong-attempt")


def test_roi_input_over_the_shared_image_budget_stops_before_dispatch(truncated, monkeypatch):
    from dataclasses import replace

    from omniocr.pipeline.runner import Runner
    from omniocr.storage.models import Invocation

    app = truncated
    default = Runner._stage_budget

    def only_one_image(self, lease):
        budget = default(self, lease)
        return replace(budget, max_images=1) if lease.stage == "repair" else budget

    monkeypatch.setattr(Runner, "_stage_budget", only_one_image)
    jid = app.submit(generate(11, pages=1), "image-budget", options=ACCURATE).job_id
    app.ctx.runner().run_until_idle()
    record = _record(app, jid)
    assert any(
        a["status"] == "skipped" and a["reason"] == "CONTEXT_BUDGET_EXHAUSTED" for a in record["attempts"]
    )
    assert any(a["status"] == "handed_to_human" for a in record["attempts"])
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert not s.scalar(
            select(Invocation).where(Invocation.job_id == jid, Invocation.tool == "ocr.recognize_roi")
        )


def test_repaired_schema_keeps_unchanged_chunks_separate(truncated, monkeypatch):
    from omniocr.extraction import engine
    from omniocr.storage.models import Invocation

    # Keep each line in a separate chunk so the repair leaves earlier chunks identical.
    def by_line(units, max_chars):
        return [engine.Chunk(i, [u]) for i, u in enumerate(units)]

    monkeypatch.setattr(engine, "chunk", by_line)
    app = truncated
    res = app.submit(
        generate(11, pages=1),
        "chunks",
        options={
            "schema": {"template": "purchase_contract"},
            "mode": "accurate",
        },
    )
    app.ctx.runner().run_until_idle()
    rep = _result(app, res.job_id, "repair")
    assert rep["repaired_ir_artifact_id"]
    assert _get(app, f"/api/v1/jobs/{res.job_id}/result").status_code == 200
    with app.ctx.db.tenant_session(app.a.scope) as s:
        calls = list(
            s.scalars(
                select(Invocation).where(
                    Invocation.job_id == res.job_id,
                    Invocation.tool == "extract.fields",
                )
            )
        )
        initial = {c.wire_digest: c for c in calls if c.node_id == "extract"}
        repeated = [c for c in calls if c.node_id == "repair" and c.wire_digest in initial]
        assert repeated
        for call in repeated:
            assert call.work_key != initial[call.wire_digest].work_key
            reply = s.get(Artifact, call.result_artifact_id)
            assert reply.parent_artifact_id == rep["repaired_ir_artifact_id"]
