"""FR-25.3 operations drills on the normal entry points (API, queue, watchdog, metrics). Migration and
restore drills live in test_migration_skew.py and test_lifecycle.py (ledger replay before ready).

Drill: a worker dies holding a lease while work queues behind it. Operators must see it (queue
watermark alert, running item), the watchdog must recover it without a duplicate result, and the alert
must clear once the backlog drains."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.observability.metrics import AlertPolicy, tenant_metrics
from omniocr.pipeline.queue import LateResult, NodeStatus, WorkQueue, now
from omniocr.storage.models import Job, JobEvent, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def _alerts(app) -> set[str]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        m = tenant_metrics(s, app.a.scope.tenant_id, 2, {}, AlertPolicy(min_samples=1, queue_watermark=0.5))
    return {a["alert"] for a in m["alerts"]}


def test_dead_worker_is_visible_recovered_once_and_alert_clears(app) -> None:  # type: ignore[no-untyped-def]
    jobs = [app.submit(generate(30 + i), f"drill-{i}").job_id for i in range(3)]
    dead = WorkQueue(app.ctx.db, "worker-dead", 60.0).claim()
    assert dead is not None
    assert "queue_watermark" in _alerts(app)
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        m = c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {app.a.api_key}"})
        assert m.status_code == 200 and m.json()["queue"]["running"] >= 1

    app.ctx.runner(owner="worker-live").run_until_idle(max_steps=400)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        stuck = s.execute(select(Job.status).where(Job.id == dead.job_id)).scalar_one()
    assert stuck == "running"

    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.id == dead.item_id)
            .values(lease_expires_at=now() - timedelta(seconds=1))
        )
    assert WorkQueue(app.ctx.db, "watchdog").watchdog() >= 1
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(WorkItem).where(WorkItem.status == "ready").values(available_at=now()))
    app.ctx.runner(owner="worker-live").run_until_idle(max_steps=400)

    with app.ctx.db.tenant_session(app.a.scope) as s:
        status = dict(s.execute(select(Job.id, Job.status).where(Job.id.in_(jobs))).all())
        revisions = s.execute(select(RevisionRow.job_id).where(RevisionRow.job_id.in_(jobs))).scalars().all()
        events = s.execute(select(JobEvent.kind).where(JobEvent.job_id == dead.job_id)).scalars().all()
    assert set(status.values()) <= {"succeeded", "partial"}
    assert sorted(revisions) == sorted(jobs)
    assert "node.lease_expired" in events
    assert "queue_watermark" not in _alerts(app)
    with pytest.raises(LateResult):
        WorkQueue(app.ctx.db, "worker-dead").complete(dead, NodeStatus.SUCCEEDED, {"late": True})
