"""FR-22.3 hierarchical quotas, FR-38.6 nested budgets and stop reasons, FR-27.4 watchdog."""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from omniocr.agent_runtime.stops import STOP_REASONS, stop_reason
from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.states import NodeStatus
from omniocr.intake.service import QuotaExceeded
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import NON_RETRYABLE, Caps, LateResult, WorkQueue, now
from omniocr.repair.state import EXIT_REASONS
from omniocr.storage.models import Job, WorkItem, Workspace

pytestmark = pytest.mark.integration


def _job(app, job_id: str, scope=None) -> Job:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(scope or app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        s.expunge(job)
        return job


def _second_workspace(app) -> TenantScope:  # type: ignore[no-untyped-def]
    a = app.a.scope
    ws = new_id("ws")
    with app.ctx.db.tenant_session(a) as s:
        s.add(Workspace(id=ws, tenant_id=a.tenant_id, name="second"))
    return TenantScope(a.tenant_id, ws, a.principal_id, a.roles)


def test_tenant_cap_defers_and_other_tenant_still_runs(app_any) -> None:  # type: ignore[no-untyped-def]
    app = app_any
    app.submit(generate(1), "a1")
    app.submit(generate(2), "a2")
    app.submit(generate(3), "b1", tenant=app.b)
    q = WorkQueue(app.ctx.db, "w", caps=Caps(1, 1))
    first = q.claim()
    second = q.claim()
    assert first is not None and second is not None
    assert {first.scope.tenant_id, second.scope.tenant_id} == {app.a.scope.tenant_id, app.b.scope.tenant_id}
    assert q.claim() is None
    assert q.deferred["tenant"] == 1  # only tenant a still has ready work


def test_workspace_cap_is_the_smallest_limit(app) -> None:  # type: ignore[no-untyped-def]
    ws2 = _second_workspace(app)
    app.submit(generate(4), "w1")
    app.submit(generate(5), "w2")
    app.submit(generate(6), "w3", tenant=type(app.a)(ws2, app.a.api_key))
    q = WorkQueue(app.ctx.db, "w", caps=Caps(2, 1))
    leases = [q.claim(), q.claim(), q.claim()]
    got = [lease for lease in leases if lease is not None]
    assert len(got) == 2 and q.deferred["workspace"] >= 1
    assert {lease.scope.workspace_id for lease in got} == {app.a.scope.workspace_id, ws2.workspace_id}


def test_concurrent_claimers_never_exceed_the_tenant_cap(app_any) -> None:  # type: ignore[no-untyped-def]
    app = app_any
    for i in range(4):
        app.submit(generate(10 + i), f"c{i}")
    barrier = threading.Barrier(6)
    won: list[object] = []

    def worker(i: int) -> None:
        q = WorkQueue(app.ctx.db, f"w{i}", caps=Caps(2, 2))
        barrier.wait()
        lease = q.claim()
        if lease is not None:
            won.append(lease)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        running = (
            s.execute(select(WorkItem).where(WorkItem.status == NodeStatus.RUNNING.value)).scalars().all()
        )
    assert len(won) == len(running) == 2


def test_admission_quota_is_atomic_and_reports_retry(app, tmp_path) -> None:  # type: ignore[no-untyped-def]
    conc = app.ctx.profile.concurrency.model_copy(update={"max_active_jobs_per_tenant": 2})
    app.ctx.intake.profile = app.ctx.profile.model_copy(update={"concurrency": conc})
    app.submit(generate(20), "q1")
    app.submit(generate(21), "q2")
    staging = app.ctx.var_dir / "artifacts"
    before = sorted(p.name for p in staging.rglob("*") if p.is_file())
    with pytest.raises(QuotaExceeded) as exc:
        app.submit(generate(22), "q3")
    assert exc.value.code == "TENANT_QUOTA_EXCEEDED" and exc.value.retry_after_s > 0
    assert sorted(p.name for p in staging.rglob("*") if p.is_file()) == before
    app.submit(generate(23), "other", tenant=app.b)
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        doc = generate(24)
        app.register(doc)
        r = c.post(
            "/api/v1/jobs",
            headers={"Authorization": f"Bearer {app.a.api_key}"},
            files={"file": ("a.pdf", doc.pdf, "application/pdf")},
        )
    assert r.status_code == 429 and r.headers["retry-after"] == "30"
    assert r.json()["code"] == "TENANT_QUOTA_EXCEEDED" and r.json()["retryable"] is True
    app.ctx.runner().run_until_idle(max_steps=400)
    app.submit(generate(22), "q3")


def test_deadline_stops_job_and_fences_running_attempt(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(30), "d1")
    q = WorkQueue(app.ctx.db, "w")
    lease = q.claim()
    assert lease is not None
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(select(Job).where(Job.id == res.job_id)).scalar_one().deadline_at = now() - timedelta(
            seconds=1
        )
    assert q.sweep() == [(res.job_id, "JOB_DEADLINE_EXCEEDED")]
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.error_code == "JOB_DEADLINE_EXCEEDED"
    with pytest.raises(LateResult):
        q.complete(lease, NodeStatus.SUCCEEDED, {})
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert build_trace(s, job, "summary")["job"]["stop_reason"] == "deadline"


def test_deadline_is_enforced_at_claim(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(31), "d2")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(select(Job).where(Job.id == res.job_id)).scalar_one().deadline_at = now() - timedelta(
            seconds=1
        )
    assert WorkQueue(app.ctx.db, "w").claim() is None
    assert _job(app, res.job_id).error_code == "JOB_DEADLINE_EXCEEDED"


def test_submitted_jobs_carry_the_profile_deadline(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(32), "d3")
    job = _job(app, res.job_id)
    wall = app.ctx.profile.budgets.default_job_wall_seconds
    assert job.deadline_at is not None
    left = (job.deadline_at.replace(tzinfo=now().tzinfo) - now()).total_seconds()
    assert wall - 30 < left <= wall


def test_watchdog_stops_stalled_jobs_only(app_any) -> None:  # type: ignore[no-untyped-def]
    app = app_any
    stalled = app.submit(generate(40), "s1")
    healthy = app.submit(generate(41), "s2")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        for it in s.execute(select(WorkItem).where(WorkItem.job_id == stalled.job_id)).scalars():
            it.status = NodeStatus.PENDING.value
            it.depends_on = ["never"]
    q = WorkQueue(app.ctx.db, "dog")
    assert q.sweep() == []  # within the grace period nothing is stopped
    assert q.sweep(stall_after=timedelta(0)) == [(stalled.job_id, "NO_PROGRESS")]
    assert _job(app, stalled.job_id).status == "failed"
    assert _job(app, healthy.job_id).status == "queued"
    assert stop_reason("NO_PROGRESS") == "no_progress"


def test_stop_reasons_are_closed_and_distinct() -> None:
    required = {
        "loop": "REPLAN_LIMIT",
        "duplicate": "DUPLICATE_DELTA",
        "no_improvement": "no_improvement",
        "budget": "BUDGET_EXHAUSTED",
        "unknown_delivery": "UNKNOWN_DELIVERY:inv_1",
        "lease": "LEASE_EXPIRED",
        "authorization": "POLICY_DENIED",
        "recovery_mismatch": "AGENT_SPEC_DRIFT",
        "deadline": "JOB_DEADLINE_EXCEEDED",
        "no_progress": "NO_PROGRESS",
    }
    for reason, code in required.items():
        assert stop_reason(code) == reason
    assert len(set(required.values())) == len(required)
    for code in ("deadline", "no_improvement", "budget_exhausted"):
        assert code in EXIT_REASONS and stop_reason(code) in STOP_REASONS
    for code in ("PDF_CORRUPT", "UNSUPPORTED_MEDIA", None, ""):
        assert stop_reason(code) is None
    for code in NON_RETRYABLE:
        assert stop_reason(code) in (*STOP_REASONS, None)
