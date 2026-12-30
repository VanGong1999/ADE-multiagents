from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import select

from omniocr.data_factory.synth import generate
from omniocr.domain.states import JobStatus, NodeStatus
from omniocr.pipeline.queue import LateResult, WorkQueue, add_effect, budget_outstanding
from omniocr.storage.models import BudgetEntry, Job, JobEvent, Outbox, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def _job(app, job_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(select(Job).where(Job.id == job_id)).scalar_one()


def test_concurrent_claims_have_single_winner(app_any, synth) -> None:
    app = app_any
    app.submit(synth, "k")
    winners = []
    barrier = threading.Barrier(4)

    def worker(i: int) -> None:
        q = WorkQueue(app.ctx.db, f"w{i}")
        barrier.wait()
        lease = q.claim()
        if lease is not None:
            winners.append(lease)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(winners) == 1
    assert winners[0].node_id == "inspect" and winners[0].epoch == 1


def test_expired_lease_is_fenced_and_retried(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "k")
    slow = WorkQueue(app.ctx.db, "slow", lease_seconds=0.05)
    lease = slow.claim()
    assert lease is not None
    time.sleep(0.1)
    assert WorkQueue(app.ctx.db, "dog").watchdog() == 1
    with pytest.raises(LateResult):
        slow.complete(lease, NodeStatus.SUCCEEDED, {"page_count": 1})
    time.sleep(0.2)
    runner = app.ctx.runner("fresh")
    runner.run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == JobStatus.SUCCEEDED.value
    with app.ctx.db.tenant_session(app.a.scope) as s:
        attempts = (
            s.execute(select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "inspect"))
            .scalars()
            .all()
        )
        assert sorted((w.attempt, w.status) for w in attempts) == [(1, "failed"), (2, "succeeded")]
        assert len(s.execute(select(RevisionRow)).scalars().all()) == 1
        kinds = [e.kind for e in s.execute(select(JobEvent).where(JobEvent.job_id == res.job_id)).scalars()]
        assert "node.lease_expired" in kinds and "node.retry_scheduled" in kinds


def test_duplicate_completion_is_rejected(app, synth) -> None:
    app.submit(synth, "k")
    q = WorkQueue(app.ctx.db, "w")
    lease = q.claim()
    assert lease is not None
    q.complete(lease, NodeStatus.SUCCEEDED, {"page_count": 2, "pages": []})
    with pytest.raises(LateResult):
        q.complete(lease, NodeStatus.SUCCEEDED, {"page_count": 99, "pages": []})


def test_crash_before_commit_leaves_no_partial_state(app, synth) -> None:
    res = app.submit(synth, "k")
    q = WorkQueue(app.ctx.db, "w")
    lease = q.claim()
    assert lease is not None

    def exploding_hook(s, job):
        raise RuntimeError("crash inside commit")

    with pytest.raises(RuntimeError):
        q.complete(lease, NodeStatus.SUCCEEDED, {"x": 1}, session_hook=exploding_hook)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        item = s.execute(select(WorkItem).where(WorkItem.id == lease.item_id)).scalar_one()
        assert item.status == NodeStatus.RUNNING.value and item.result is None
    q.complete(lease, NodeStatus.SUCCEEDED, {"page_count": 2, "pages": []})
    assert _job(app, res.job_id).status == JobStatus.RUNNING.value


def test_budget_exhaustion_fails_job_without_overspend(app, synth) -> None:
    res = app.submit(synth, "k")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(select(Job).where(Job.id == res.job_id)).scalar_one().budget_units = 4
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == JobStatus.FAILED.value and job.error_code == "BUDGET_EXHAUSTED"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert budget_outstanding(s, res.job_id) <= 4
        reserved = sum(
            e.units
            for e in s.execute(
                select(BudgetEntry).where(
                    BudgetEntry.job_id == res.job_id, BudgetEntry.entry_kind == "reserve"
                )
            ).scalars()
        )
        assert reserved <= 4


def test_outbox_effect_is_registered_once(app, synth) -> None:
    res = app.submit(synth, "k")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert add_effect(s, app.a.scope.tenant_id, res.job_id, "notify:1", "webhook", {})
        assert not add_effect(s, app.a.scope.tenant_id, res.job_id, "notify:1", "webhook", {})
        assert len(s.execute(select(Outbox)).scalars().all()) == 1


def test_tenant_round_robin_dispatch(app) -> None:
    for i in range(3):
        app.submit(generate(100 + i), f"a{i}")
    app.submit(generate(200), "b0", tenant=app.b)
    q = WorkQueue(app.ctx.db, "w")
    first_two = {q.claim().scope.tenant_id for _ in range(2)}  # type: ignore[union-attr]
    assert first_two == {app.a.scope.tenant_id, app.b.scope.tenant_id}


def test_long_stage_renews_until_completion(app_any, synth, monkeypatch) -> None:
    app = app_any
    app.submit(synth, "long")
    runner = app.ctx.runner("long", lease_seconds=0.3)
    inspect = runner.stage_inspect
    observations = []

    def slow(lease):
        time.sleep(0.7)
        observations.append(WorkQueue(app.ctx.db, "watch").watchdog())
        return inspect(lease)

    monkeypatch.setattr(runner, "stage_inspect", slow)
    assert runner.run_once()
    assert observations == [0]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.scalar(select(WorkItem.status).where(WorkItem.node_id == "inspect")) == "succeeded"


@pytest.mark.parametrize("reason", ["cancel", "expired", "deadline"])
def test_invalid_attempt_cannot_renew_or_commit(app, synth, reason) -> None:
    from datetime import UTC, datetime, timedelta

    from omniocr.pipeline.queue import cancel_job

    res = app.submit(synth, "fence")
    owner = WorkQueue(app.ctx.db, "owner")
    lease = owner.claim()
    assert lease is not None
    other = WorkQueue(app.ctx.db, "other")
    assert not other.heartbeat(lease)
    assert owner.heartbeat(lease)
    if reason == "cancel":
        cancel_job(app.ctx.db, app.a.scope, res.job_id)
    else:
        past = datetime.now(UTC) - timedelta(seconds=1)
        with app.ctx.db.tenant_session(app.a.scope) as s:
            if reason == "deadline":
                s.execute(select(Job).where(Job.id == res.job_id)).scalar_one().deadline_at = past
            else:
                s.execute(
                    select(WorkItem).where(WorkItem.id == lease.item_id)
                ).scalar_one().lease_expires_at = past
    assert owner.is_cancelled(lease)
    assert not owner.heartbeat(lease)
    with pytest.raises(LateResult):
        owner.complete(lease, NodeStatus.SUCCEEDED)
