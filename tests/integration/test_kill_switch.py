"""FR-25.2: config snapshots pin new jobs; durable kill switches stop dispatch, engine calls and publish
immediately (no restart), are tenant-scopable, reversible and leave history."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from tests.integration.test_fr02_inputs import _result

from omniocr.data_factory.synth import generate
from omniocr.pipeline.kill_switch import KillSwitches
from omniocr.storage.models import Job, WorkItem

pytestmark = pytest.mark.integration


def _job(app, job_id: str, tenant=None) -> Job:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session((tenant or app.a).scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        s.expunge(job)
        return job


class Counting:
    def __init__(self, inner) -> None:  # type: ignore[no-untyped-def]
        self.inner, self.calls = inner, 0
        self.engine_id = inner.engine_id

    def version(self) -> str:
        return str(self.inner.version())

    def capabilities(self):  # type: ignore[no-untyped-def]
        return self.inner.capabilities()

    def health(self):  # type: ignore[no-untyped-def]
        return self.inner.health()

    def recognize(self, page, timeout_s):  # type: ignore[no-untyped-def]
        self.calls += 1
        return self.inner.recognize(page, timeout_s)


def test_engine_switch_blocks_calls_until_released(app) -> None:  # type: ignore[no-untyped-def]
    counting = Counting(app.ctx.providers["FIXTURE"])
    app.ctx.providers["FIXTURE"] = counting
    ks = KillSwitches(app.ctx.db)
    sid = ks.engage("engine", "FIXTURE", "vendor incident", "ops")
    res = app.submit(generate(4), "k1")
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.error_code == "ALL_ENGINES_REJECTED"
    assert counting.calls == 0
    assert f"KILL_SWITCH:{sid}" in _job_recognize_attempts(app, res.job_id)
    ks.release(sid, "ops")
    res2 = app.submit(generate(5), "k2")
    app.ctx.runner().run_until_idle()
    assert _job(app, res2.job_id).status in ("succeeded", "partial") and counting.calls > 0


def _job_recognize_attempts(app, job_id: str) -> str:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        item = s.execute(
            select(WorkItem).where(WorkItem.job_id == job_id, WorkItem.node_id == "recognize")
        ).scalar_one()
        return str(item.result["error"])


def test_tenant_scoped_switch_leaves_other_tenants_running(app) -> None:  # type: ignore[no-untyped-def]
    ks = KillSwitches(app.ctx.db)
    ks.engage("engine", "*", "tenant a suspended", "ops", tenant_id=app.a.scope.tenant_id)
    ra = app.submit(generate(6), "ka")
    rb = app.submit(generate(6), "kb", tenant=app.b)
    app.ctx.runner().run_until_idle()
    assert _job(app, ra.job_id).status == "failed"
    assert _job(app, rb.job_id, app.b).status in ("succeeded", "partial")


def test_dispatch_switch_stops_new_claims_immediately(app) -> None:  # type: ignore[no-untyped-def]
    ks = KillSwitches(app.ctx.db)
    sid = ks.engage("dispatch", "*", "maintenance", "ops")
    res = app.submit(generate(7), "k")
    runner = app.ctx.runner()
    assert runner.run_until_idle() == 0
    assert _job(app, res.job_id).status == "queued"
    ks.release(sid, "ops")
    assert runner.run_until_idle() > 0
    assert _job(app, res.job_id).status in ("succeeded", "partial")


def test_publish_switch_blocks_commit(app) -> None:  # type: ignore[no-untyped-def]
    KillSwitches(app.ctx.db).engage("publish", "*", "bad release", "ops")
    res = app.submit(generate(8), "k")
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.error_code == "PUBLISH_BLOCKED"
    assert job.result_revision is None


def test_config_snapshot_pins_running_jobs(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(9, pages=3), "pinned")
    prof = app.ctx.profile
    app.ctx.profile = prof.model_copy(update={"limits": prof.limits.model_copy(update={"max_pages": 1})})
    app.ctx.runner().run_until_idle()  # worker sees the new profile, the job keeps its snapshot
    assert _job(app, res.job_id).status in ("succeeded", "partial")
    snap = _result_payload(app, res.job_id)
    assert snap["limits"]["max_pages"] == prof.limits.max_pages and len(snap["digest"]) == 64
    app.ctx.intake.profile = app.ctx.profile
    res2 = app.submit(generate(10, pages=3), "new")
    app.ctx.runner().run_until_idle()
    assert _job(app, res2.job_id).error_code == "TOO_MANY_PAGES"
    assert _result_payload(app, res2.job_id)["digest"] != snap["digest"]
    assert _result(app, res.job_id, "render")["pages"]


def _result_payload(app, job_id: str) -> dict:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        item = s.execute(
            select(WorkItem).where(WorkItem.job_id == job_id, WorkItem.node_id == "inspect")
        ).scalar_one()
        return dict(item.payload["config_snapshot"])


def test_switch_validation_and_history(app) -> None:  # type: ignore[no-untyped-def]
    ks = KillSwitches(app.ctx.db)
    with pytest.raises(ValueError):
        ks.engage("everything", "*", "x", "ops")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ks.engage("engine", "E01", "  ", "ops")
    sid = ks.engage("engine", "E01", "drill", "ops")
    assert ks.engaged("engine", "E01") == sid and ks.engaged("engine", "E02") is None
    ks.release(sid, "ops2")
    assert ks.engaged("engine", "E01") is None
    assert ks.history() == [
        {
            "id": sid,
            "kind": "engine",
            "target": "E01",
            "tenant_id": None,
            "reason": "drill",
            "engaged_by": "ops",
            "released": True,
        }
    ]
