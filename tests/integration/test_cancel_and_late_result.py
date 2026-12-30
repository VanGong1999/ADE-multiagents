from __future__ import annotations

import pytest
from sqlalchemy import select

from omniocr.domain.states import JobStatus, NodeStatus
from omniocr.pipeline.queue import LateResult, WorkQueue, budget_outstanding, cancel_job
from omniocr.storage.models import Artifact, Job, JobEvent, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def _status(app, job_id) -> str:
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(select(Job.status).where(Job.id == job_id)).scalar_one()


def test_cancel_queued_job_runs_nothing(app, synth) -> None:
    res = app.submit(synth, "k")
    assert cancel_job(app.ctx.db, app.a.scope, res.job_id) == JobStatus.CANCELLED
    assert app.ctx.runner().run_until_idle() == 0
    assert _status(app, res.job_id) == "cancelled"


def test_cancel_while_running_fences_late_result(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "k")
    runner = app.ctx.runner()
    runner.run_once()  # inspect
    q = WorkQueue(app.ctx.db, "w2")
    lease = q.claim()  # render
    assert lease is not None and lease.node_id == "render"
    cancel_job(app.ctx.db, app.a.scope, res.job_id)
    with pytest.raises(LateResult):
        q.complete(lease, NodeStatus.SUCCEEDED, {"pages": []})
    runner.execute(lease)  # a worker that keeps going after cancel must not change anything
    assert _status(app, res.job_id) == "cancelled"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(RevisionRow)).scalars().all() == []
        assert budget_outstanding(s, res.job_id) == 0
        events = (
            s.execute(select(JobEvent).where(JobEvent.job_id == res.job_id).order_by(JobEvent.seq))
            .scalars()
            .all()
        )
        kinds = [e.kind for e in events]
        late = [e.payload for e in events if e.kind == "node.late_result_ignored"]
        assert late and all(p["code"] == "STALE_LEASE" for p in late)
        assert "job.cancelling" in kinds and "job.cancelled" in kinds
        assert all(
            not a.visible for a in s.execute(select(Artifact).where(Artifact.kind == "render")).scalars()
        )
        statuses = {
            w.node_id: w.status
            for w in s.execute(select(WorkItem).where(WorkItem.job_id == res.job_id)).scalars()
        }
        assert statuses["finalize"] == "cancelled"


def test_cancel_after_terminal_is_noop(app, synth) -> None:
    res = app.submit(synth, "k")
    app.ctx.runner().run_until_idle()
    assert cancel_job(app.ctx.db, app.a.scope, res.job_id) == JobStatus.SUCCEEDED


def test_cancel_other_tenant_job_is_not_found(app, synth) -> None:
    res = app.submit(synth, "k")
    with pytest.raises(LookupError):
        cancel_job(app.ctx.db, app.b.scope, res.job_id)
    assert _status(app, res.job_id) == "queued"
