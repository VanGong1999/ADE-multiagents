"""A provider interruption cannot discard a completed peer from the same OCR wave."""

import hashlib
import io
from collections import Counter
from threading import Barrier

import pytest
from PIL import Image
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_dual_ocr import reply
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_invocation_ledger import _Crash, _restart_after_crash, _rows
from tests.integration.test_mineru import response

from omniocr.app_context import build_context
from omniocr.data_factory.synth import SynthDoc
from omniocr.domain.states import NodeStatus
from omniocr.engines.glm import GLMProvider
from omniocr.engines.mineru import MinerUProvider
from omniocr.intake.sandbox import run_worker
from omniocr.pipeline.queue import LateResult, _ledger
from omniocr.storage.models import CandidateRow, Job, JobEvent, RevisionRow

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("lost", ["E01", "E02"])
def test_parallel_provider_interruption_only_resumes_completed_receipt(tmp_path, lost):
    buf = io.BytesIO()
    Image.new("RGB", (768, 1086), "white").save(buf, format="PNG")
    source = tmp_path / "input.png"
    source.write_bytes(buf.getvalue())
    doc = SynthDoc(buf.getvalue(), {})
    out = tmp_path / "render.png"
    run_worker(["render", str(source), "image/png", "0", "200", "25000000", str(out)])
    allowed = {doc.sha256: hashlib.sha256(out.read_bytes()).hexdigest()}
    entered = Barrier(2, timeout=5)
    calls = []
    peer = "E01" if lost == "E02" else "E02"

    def transport(engine):
        def run(body, timeout):
            calls.append(engine)
            entered.wait()
            if engine == lost:
                raise _Crash()
            return response(page_size=[276, 390]) if engine == "E01" else reply()

        return run

    ctx = build_context(
        tmp_path / "var",
        mineru=MinerUProvider(transport("E01"), allowed, lambda: True),
        glm=GLMProvider(transport("E02"), allowed, lambda: True),
    )
    # Only the isolated in-memory test context runs two stub transports.
    limits = ctx.profile.concurrency.model_copy(update={"global_": 2})
    ctx.profile = ctx.profile.model_copy(update={"concurrency": limits})
    app = _make_app(ctx)
    try:
        job_id = app.submit(
            doc,
            "page",
            filename="dual.png",
            options={
                "engines": ["E01", "E02"],
                "native_text": "off",
                "repair": "off",
                "mode": "accurate",
                "dpi": 200,
            },
        ).job_id
        old = ctx.runner("old")
        assert old.run_until_idle(2) == 2
        lease = old.q.claim()
        assert lease and lease.stage == "recognize"
        with pytest.raises(_Crash):
            old.execute(lease)
        assert sorted(calls) == ["E01", "E02"]
        prior = {r.provider: r for r in _rows(app, job_id)}
        assert prior[peer].state == "succeeded" and prior[peer].result_artifact_id
        assert prior[lost].state == "sent"
        with ctx.db.tenant_session(app.a.scope) as s:
            assert not s.scalar(select(CandidateRow.id).where(CandidateRow.job_id == job_id))
        _restart_after_crash(app)
        ctx.runner("new").run_until_idle()
        with pytest.raises(LateResult):
            old.q.complete(lease, NodeStatus.SUCCEEDED, {})
        assert Counter(calls) == {"E01": 1, "E02": 1}
        records = {(r.provider, r.attempt): r for r in _rows(app, job_id) if r.tool == "ocr.recognize"}
        assert len(records) == 4
        assert records[peer, 2].state == "reused"
        assert records[peer, 2].result_artifact_id == prior[peer].result_artifact_id
        assert records[lost, 1].state == "unknown_delivery" and records[lost, 2].state == "blocked"
        assert sum(r.billable_units for r in records.values()) == 2
        joins = {r["join_kind"]: r for r in _result(app, job_id, "reconcile")["joins"]}
        assert joins["all_required"]["accepted"] == ["physical_page:0"]
        independent = joins["independent_evidence"]
        assert not independent["accepted"] and independent["uncertain"] == [
            {"target": "page_text:0", "reason": "single_lineage"}
        ]
        with ctx.db.tenant_session(app.a.scope) as s:
            assert s.get(Job, job_id).status in {"succeeded", "partial"}
            assert list(s.scalars(select(RevisionRow.revision).where(RevisionRow.job_id == job_id))) == [1]
            assert set(s.scalars(select(CandidateRow.engine_id).where(CandidateRow.job_id == job_id))) == {
                peer
            }
            events = list(s.scalars(select(JobEvent.kind).where(JobEvent.job_id == job_id)))
            assert events.count("node.retry_scheduled") == 1 and "plan.successor_appended" not in events
            assert all("settle" in t or "release" in t for t in _ledger(s, job_id).values())
    finally:
        ctx.db.dispose()
