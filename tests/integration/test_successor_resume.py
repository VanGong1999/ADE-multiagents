"""A page retry has one dispatch allowance per target, even across worker loss."""

from collections import Counter

import pytest
from sqlalchemy import select, update
from tests.integration.test_invocation_ledger import _Crash, _restart_after_crash
from tests.integration.test_successor_plans import _all, _drain

from omniocr.data_factory.synth import generate
from omniocr.domain.states import NodeStatus
from omniocr.engines.base import EngineError, EngineErrorCode
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import LateResult, _ledger, now
from omniocr.storage.models import (
    CandidateRow,
    Invocation,
    Job,
    PlanRevisionRow,
    RevisionRow,
    ToolCall,
    WorkItem,
)

pytestmark = pytest.mark.integration


class Interrupted:
    remote = True

    def __init__(self, inner, lost=3):
        self.inner = inner
        self.calls = Counter()
        self.lost = lost

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def recognize(self, page, timeout_s):
        i = page.page_index
        self.calls[i] += 1
        if i in {1, 3, 4}:
            if self.calls[i] == 1:
                raise EngineError(EngineErrorCode.UNAVAILABLE, "synthetic unavailable")
            if i == self.lost:
                raise _Crash()
        return self.inner.recognize(page, timeout_s)


def interrupt(app):
    ctx = app.ctx
    provider = Interrupted(ctx.providers["FIXTURE"])
    ctx.providers["FIXTURE"] = provider
    jid = app.submit(
        generate(5187, pages=5), "multi-resume", options={"native_text": "off", "repair": "off"}
    ).job_id
    runner = ctx.runner("lost")
    assert runner.run_until_idle(3) == 3
    with ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.job_id == jid, WorkItem.status == "ready")
            .values(available_at=now())
        )
    lease = runner.q.claim()
    assert lease and lease.node_id.startswith("recognize#")
    with pytest.raises(_Crash):
        runner.execute(lease)
    assert provider.calls == {0: 1, 1: 2, 2: 1, 3: 2, 4: 1}
    _restart_after_crash(app)
    return jid, provider, lease, runner


def test_recover_stored_page_skip_unknown_and_finish_untouched(app):
    jid, provider, lease, old = interrupt(app)
    job = _drain(app.ctx, app, jid)
    assert provider.calls == {0: 1, 1: 2, 2: 1, 3: 2, 4: 2}
    assert job.status == "partial"
    with pytest.raises(LateResult):
        old.q.complete(lease, NodeStatus.SUCCEEDED, {})
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert list(s.scalars(select(RevisionRow.revision).where(RevisionRow.job_id == jid))) == [1]
        assert set(s.scalars(select(CandidateRow.page_index).where(CandidateRow.job_id == jid))) == {
            0,
            1,
            2,
            4,
        }
        assert all("settle" in v or "release" in v for v in _ledger(s, jid).values())
        trace = build_trace(s, s.get(Job, jid), "summary")
    assert len(_all(app.ctx, app, PlanRevisionRow, jid)) == 2
    calls = [c for c in _all(app.ctx, app, Invocation, jid) if c.node_id == lease.node_id]
    assert Counter(c.state for c in calls) == {
        "succeeded": 2,
        "unknown_delivery": 1,
        "reused": 1,
        "blocked": 1,
    }
    assert sum(c.billable_units for c in calls) == 3
    attempts = [n for n in trace["nodes"] if n["node_id"] == lease.node_id]
    assert [n["attempt"] for n in attempts] == [1, 2]
    assert [n["retry"]["dispatches"] for n in attempts] == [2, 1]
    assert [t["outcome"] for t in attempts[-1]["retry"]["targets"]] == [
        "recovered",
        "unresolved",
        "recovered",
    ]


@pytest.mark.parametrize("change", ["epoch", "roles", "disabled"])
def test_revoked_before_takeover_loads_no_checkpoint(app, monkeypatch, change):
    from omniocr.pipeline.runner import Runner
    from omniocr.storage.models import Principal

    jid, provider, lease, _ = interrupt(app)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, jid)
        who = s.get(Principal, job.created_by)
        if change == "epoch":
            job.authorization_epoch += 1
        elif change == "roles":
            who.roles = ["viewer"]
        else:
            who.disabled = True

    def no_restore(*args):
        pytest.fail("revoked work must not materialize prior evidence")

    monkeypatch.setattr(Runner, "_resolve_entry", no_restore)
    job = _drain(app.ctx, app, jid)
    assert job.status == "failed" and job.error_code == "POLICY_DENIED"
    assert not _all(app.ctx, app, RevisionRow, jid)
    assert provider.calls[4] == 1
    assert not [
        c for c in _all(app.ctx, app, Invocation, jid) if c.node_id == lease.node_id and c.attempt == 2
    ]


def test_revoked_between_pages_stops_further_dispatch(app, monkeypatch):
    from omniocr.pipeline.runner import Runner

    jid, provider, lease, _ = interrupt(app)
    finish = Runner._ocr_finish

    def after(self, attempt, p, *args):
        entry = finish(self, attempt, p, *args)
        if attempt.node_id == lease.node_id and p["index"] == 1:
            assert entry.get("reused_invocation")
            with app.ctx.db.tenant_session(app.a.scope) as s:
                s.get(Job, jid).authorization_epoch += 1
        return entry

    monkeypatch.setattr(Runner, "_ocr_finish", after)
    job = _drain(app.ctx, app, jid)
    assert job.status == "failed" and job.error_code == "POLICY_DENIED" and provider.calls[4] == 1
    assert not _all(app.ctx, app, RevisionRow, jid)
    calls = [c for c in _all(app.ctx, app, ToolCall, jid) if c.node_id == lease.node_id and c.attempt == 2]
    assert {(c.decision, c.reason) for c in calls} == {
        ("allow", "receipt_only"),
        ("deny", "authorization_epoch_stale"),
    }


def test_second_interruption_falls_back_to_partial_without_loop(app):
    jid, provider, lease, _ = interrupt(app)
    provider.lost = 4
    with pytest.raises(_Crash):
        app.ctx.runner("takeover").run_once()
    _restart_after_crash(app)
    job = _drain(app.ctx, app, jid)
    assert job.status == "partial"
    assert len([w for w in _all(app.ctx, app, WorkItem, jid) if w.node_id == lease.node_id]) == 2
    assert provider.calls == {0: 1, 1: 2, 2: 1, 3: 2, 4: 2}
    assert len(_all(app.ctx, app, RevisionRow, jid)) == 1
    assert not {c.state for c in _all(app.ctx, app, Invocation, jid)} & {"sent", "intent"}


def test_changed_engine_cannot_resend_or_inherit_old_response(app):
    jid, provider, lease, old = interrupt(app)
    provider.inner.version = lambda: "fixture-changed"
    with pytest.raises(LateResult):
        old.q.complete(lease, NodeStatus.SUCCEEDED, {})
    old.q.record_late(lease, "synthetic late response")
    job = _drain(app.ctx, app, jid)
    assert job.status == "partial" and provider.calls == {0: 1, 1: 2, 2: 1, 3: 2, 4: 2}
    assert set(c.page_index for c in _all(app.ctx, app, CandidateRow, jid)) == {0, 2, 4}
    with app.ctx.db.tenant_session(app.a.scope) as s:
        trace = build_trace(s, s.get(Job, jid), "summary")
    [resumed] = [n for n in trace["nodes"] if n.get("takeover")]
    assert resumed["takeover"] == dict(
        from_attempt=1,
        late_ignored=1,
        sent=1,
        reused=0,
        blocked=2,
        pages=[
            dict(page_index=1, engine="FIXTURE", action="unavailable"),
            dict(page_index=3, engine="FIXTURE", action="uncertain"),
            dict(page_index=4, engine="FIXTURE", action="sent"),
        ],
    )
    assert resumed["retry"]["reserved_units"] == 5
    assert "invocations" not in trace and "synthetic late response" not in str(trace)


def test_cancel_during_takeover_keeps_both_unknown_calls_fenced(app, monkeypatch):
    from omniocr.domain.states import JobStatus
    from omniocr.pipeline.queue import budget_outstanding, cancel_job

    jid, provider, lease, _ = interrupt(app)
    original = provider.recognize

    def stop_on_last(page, timeout):
        assert page.page_index == 4
        value = original(page, timeout)
        assert cancel_job(app.ctx.db, app.a.scope, jid) == JobStatus.CANCELLED
        return value

    monkeypatch.setattr(provider, "recognize", stop_on_last)
    job = _drain(app.ctx, app, jid)
    assert job.status == "cancelled"
    assert not _all(app.ctx, app, RevisionRow, jid)
    assert {r.page_index for r in _all(app.ctx, app, CandidateRow, jid)} == {0, 2}
    calls = [c for c in _all(app.ctx, app, Invocation, jid) if c.node_id == lease.node_id]
    assert Counter(c.state for c in calls) == {
        "succeeded": 1,
        "unknown_delivery": 2,
        "reused": 1,
        "blocked": 1,
    }
    assert sum(c.billable_units for c in calls) == 3
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert budget_outstanding(s, jid) == 0
        trace = build_trace(s, s.get(Job, jid), "summary")
    [current] = [n for n in trace["nodes"] if n.get("takeover")]
    assert current["status"] == "cancelled" and current["takeover"]["pages"] == []
    assert any(e["kind"] == "node.late_result_ignored" and e["attempt"] == 2 for e in trace["events"])


def test_recovery_preserves_page_caps_and_variant_identity(app):
    jid, provider, lease, _ = interrupt(app)
    ctx = app.ctx
    resumer = ctx.runner("usage")
    assert resumer.run_once()
    tables = [w for w in _all(ctx, app, WorkItem, jid) if w.node_id == "render"]
    pages = {p["index"]: p for p in tables[0].result["pages"]}
    recovered = resumer.q.claim()
    assert recovered and recovered.stage == "reconcile"
    # Isolate the accounting input. A preprocessed page keys the request by its
    # actual OCR raster, not the hash of the original on the viewer.
    pages[1] = {
        **pages[1],
        "sha256": "f" * 64,
        "grid_artifact_id": "test",
        "deskew": {"ocr_sha256": pages[1]["sha256"]},
    }
    counts, pending = resumer._retry_usage(recovered, pages)
    assert counts == {1: 1, 3: 1, 4: 1} and pending == {(3, "FIXTURE")}
    resumer.execute(recovered)
    assert _drain(ctx, app, jid).status == "partial"
    assert provider.calls[3] == 2
    assert (
        len(
            [c for c in _all(ctx, app, ToolCall, jid) if c.node_id == lease.node_id and c.reason == "granted"]
        )
        == 3
    )


def test_tampering_with_takeover_target_does_not_add_page(app):
    jid, provider, lease, _ = interrupt(app)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        attempt = s.scalar(
            select(WorkItem).where(
                WorkItem.job_id == jid, WorkItem.node_id == lease.node_id, WorkItem.attempt == 2
            )
        )
        attempt.payload = {**attempt.payload, "target_pages": [0, 1, 3, 4]}
    assert _drain(app.ctx, app, jid).status == "partial"
    assert provider.calls == {0: 1, 1: 2, 2: 1, 3: 2, 4: 1}
    assert not [c for c in _all(app.ctx, app, ToolCall, jid) if c.node_id == lease.node_id and c.attempt == 2]
    assert {r.page_index for r in _all(app.ctx, app, CandidateRow, jid)} == {0, 2}


def test_takeover_deadline_reports_both_late_attempts_no_extra_dispatch(app):
    from datetime import timedelta

    jid, provider, first, old = interrupt(app)
    runner = app.ctx.runner("deadline")
    second = runner.q.claim()
    assert second and second.node_id == first.node_id and second.attempt == 2
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.get(Job, jid).deadline_at = now() - timedelta(seconds=1)
    assert runner.q.sweep()
    old.execute(first)
    runner.execute(second)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, jid)
        assert job.status == "failed" and job.error_code == "JOB_DEADLINE_EXCEEDED"
        trace = build_trace(s, job, "summary")
    [node] = [n for n in trace["nodes"] if n.get("takeover")]
    assert node["takeover"] == dict(from_attempt=1, late_ignored=2, sent=0, reused=0, blocked=0, pages=[])
    assert provider.calls[4] == 1
    assert not _all(app.ctx, app, RevisionRow, jid)
