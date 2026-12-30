"""Cross the job deadline at effect boundaries, independently of queue sweep timing."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update
from tests.integration.test_invocation_ledger import _rows, _Wrapped

from omniocr.domain.states import NodeStatus
from omniocr.observability.trace import build_trace
from omniocr.pipeline import runner
from omniocr.pipeline.invocations import InvocationLedger
from omniocr.pipeline.queue import LateResult, WorkQueue, budget_outstanding, now
from omniocr.storage.models import CandidateRow, Job, JobEvent, RevisionRow, ToolCall, WorkItem

pytestmark = pytest.mark.integration
DEADLINE = "JOB_DEADLINE_EXCEEDED"


def expire(app, job_id, *, worker=False):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        past = now() - timedelta(seconds=1)
        s.execute(update(Job).where(Job.id == job_id).values(deadline_at=past))
        if worker:
            s.execute(
                update(WorkItem)
                .where(WorkItem.job_id == job_id, WorkItem.status == "running")
                .values(lease_expires_at=past)
            )


@pytest.mark.parametrize("point", ["before_send", "after_send", "before_return"])
def test_deadline_in_ocr_wave(app, synth, monkeypatch, point):
    wrapped = _Wrapped(app.ctx.providers["FIXTURE"], remote=True)
    app.ctx.providers["FIXTURE"] = wrapped
    job_id = app.submit(synth, "deadline-wave").job_id
    worker = app.ctx.runner("wave")
    dispatch = runner._dispatch_wave

    def interrupt(calls, timeout):
        assert len(calls) == 1
        if point == "before_send":
            expire(app, job_id)
        dispatch(calls, timeout)
        if point != "before_send":
            expire(app, job_id)
            if point == "after_send":
                assert worker.q.sweep() == [(job_id, DEADLINE)]

    monkeypatch.setattr(runner, "_dispatch_wave", interrupt)
    worker.run_until_idle()
    if point != "after_send":
        assert worker.q.sweep() == [(job_id, DEADLINE)]
    assert worker.q.sweep() == [] and worker.q.watchdog() == 0
    assert wrapped.calls == ([] if point == "before_send" else [0])
    (row,) = _rows(app, job_id)
    assert (row.state, row.reason, row.billable_units, row.result_artifact_id) == (
        "abandoned" if point == "before_send" else "unknown_delivery",
        DEADLINE,
        int(point != "before_send"),
        None,
    )
    assert bool(row.wire_digest) == (point != "before_send")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, job_id)
        assert job.status == "failed" and job.error_code == DEADLINE
        assert budget_outstanding(s, job_id) == 0
        assert not s.scalar(select(CandidateRow.id).where(CandidateRow.job_id == job_id))
        assert not s.scalar(select(RevisionRow).where(RevisionRow.job_id == job_id))
        assert "invocations" not in build_trace(s, job, "summary")
        (receipt,) = build_trace(s, job, "operator")["invocations"]
        assert receipt["state"] == row.state and receipt["reason"] == DEADLINE
        events = list(s.scalars(select(JobEvent.kind).where(JobEvent.job_id == job_id)))
        assert events.count("node.late_result_ignored") == 1 and events.count("job.stopped") == 1
        assert "node.retry_scheduled" not in events


def test_simultaneous_expiry_preserves_completed_calls_without_retry(app, synth):
    job_id = app.submit(synth, "interrupt-before-watchdog").job_id
    queue = WorkQueue(app.ctx.db, "interrupt")
    lease = queue.claim()
    assert lease and lease.job_id == job_id
    ledger = InvocationLedger(app.ctx.db)
    for key in ("done", "local", "sending", "waiting"):
        inv = ledger.begin(
            lease,
            key=key,
            request_fp="fp",
            tool="ocr.recognize",
            provider="FIXTURE",
            delivery="local" if key == "local" else "remote",
        )
        if key != "waiting":
            ledger.sent(lease, inv.invocation_id, "c" * 64, ["page"])
        if key == "done":
            ledger.succeeded(lease, inv.invocation_id, "first-page-result", 1)
    expire(app, job_id, worker=True)
    assert queue.watchdog() == 1
    assert queue.watchdog() == 0 and queue.sweep() == []
    assert queue.claim() is None
    with pytest.raises(LateResult):
        queue.complete(lease, NodeStatus.SUCCEEDED, {})
    calls = {r.work_key: r for r in _rows(app, job_id)}
    assert {k: (r.state, r.billable_units) for k, r in calls.items()} == {
        "done": ("succeeded", 1),
        "local": ("abandoned", 0),
        "sending": ("unknown_delivery", 1),
        "waiting": ("abandoned", 0),
    }
    assert calls["done"].result_artifact_id == "first-page-result"
    for key in ("sending", "local", "waiting"):
        assert calls[key].reason == DEADLINE
        with pytest.raises(LateResult):
            ledger.succeeded(lease, calls[key].id, "stale", 1)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.get(Job, job_id).error_code == DEADLINE
        assert not s.scalar(select(WorkItem.id).where(WorkItem.job_id == job_id, WorkItem.attempt > 1))


@pytest.mark.parametrize("action", ["permit", "checkpoint", "artifact", "cache", "send", "reply"])
def test_no_effect_while_sweep_is_pending(app, synth, action):
    job_id = app.submit(synth, "expire").job_id
    worker = app.ctx.runner("pending")
    lease = worker.q.claim()
    assert lease and lease.job_id == job_id
    ledger = InvocationLedger(app.ctx.db)
    inv = ledger.begin(
        lease, key="ocr", request_fp="fp", tool="ocr.recognize", provider="FIXTURE", delivery="remote"
    )
    if action == "reply":
        ledger.sent(lease, inv.invocation_id, "c" * 64, ["raster"])
    expire(app, job_id)
    assert ledger.fenced(lease)
    with pytest.raises(LateResult):
        if action == "permit":
            worker._authorize(lease, "page.inspect", "too-late", {})
        elif action == "checkpoint":
            worker._checkpoint(lease, {"index": 0}, "hash")
        elif action == "artifact":
            worker._put(lease, b"late", "raw_response", "application/json", "page")
        elif action == "cache":
            ledger.cached(lease, inv.invocation_id, "late", ["raster"])
        elif action == "reply":
            ledger.succeeded(lease, inv.invocation_id, "late", 1)
        else:
            ledger.sent(lease, inv.invocation_id, "a" * 64, ["raster"])
    assert worker.q.sweep() == [(job_id, DEADLINE)]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert not s.scalar(select(ToolCall.id).where(ToolCall.job_id == job_id))
    (row,) = _rows(app, job_id)
    assert row.state == ("unknown_delivery" if action == "reply" else "abandoned")
    assert row.result_artifact_id is None
