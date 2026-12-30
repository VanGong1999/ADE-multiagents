"""Real worker exit after durable responses but before publishing a page retry."""

import multiprocessing
import os
from pathlib import Path

import pytest
from sqlalchemy import update
from tests.conftest import _make_app
from tests.integration.test_invocation_ledger import _restart_after_crash
from tests.integration.test_successor_plans import _all, _drain
from tests.integration.test_successor_resume import Interrupted

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import _ledger, now
from omniocr.storage.models import CandidateRow, Invocation, Job, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def context(root: Path):
    return build_context(root, profile="mock", dsn=f"sqlite:///{root / 'resume.db'}")


def worker(root: Path, point: str):
    ctx = context(root)
    runner = ctx.runner("interrupted-child")
    lease = runner.q.claim()
    assert lease and lease.node_id.startswith("recognize#") and lease.attempt == 1
    if point == "before_dispatch":
        os._exit(71)

    def stop_before_commit(claimed, status, result, **kwargs):
        assert claimed == lease and status.value == "succeeded"
        assert set(result["engines"]) == {"1", "3", "4"}
        os._exit(72)

    runner.q.complete = stop_before_commit
    runner.execute(lease)
    raise AssertionError("no publication boundary reached")


@pytest.mark.parametrize("point", ["before_dispatch", "before_commit"])
def test_worker_loss_in_separate_process(tmp_path, point):
    root = tmp_path / "takeover"
    app = _make_app(context(root))
    first = Interrupted(app.ctx.providers["FIXTURE"])
    app.ctx.providers["FIXTURE"] = first
    job_id = app.submit(
        generate(99182, pages=5),
        "child-recovery",
        options={"native_text": "off", "repair": "off", "schema": {"template": "purchase_contract"}},
    ).job_id
    assert app.ctx.runner().run_until_idle(3) == 3
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.job_id == job_id, WorkItem.status == "ready")
            .values(available_at=now())
        )
    app.ctx.db.dispose()

    proc = multiprocessing.get_context("spawn").Process(target=worker, args=(root, point))
    proc.start()
    proc.join(40)
    if proc.is_alive():
        proc.terminate()
        proc.join(10)
        pytest.fail("child did not reach crash point")
    after = point == "before_commit"
    assert proc.exitcode == (72 if after else 71)
    proc.close()

    app.ctx = context(root)
    try:
        assert not _all(app.ctx, app, RevisionRow, job_id)
        assert {c.page_index for c in _all(app.ctx, app, CandidateRow, job_id)} == {0, 2}
        _restart_after_crash(app)
        if after:

            def prohibit(*args, **kwargs):
                pytest.fail("completed page was dispatched again")

            app.ctx.providers["FIXTURE"].recognize = prohibit
        job = _drain(app.ctx, app, job_id)
        assert job.status == "succeeded", job.error_code
        with app.ctx.db.tenant_session(app.a.scope) as s:
            report = build_trace(s, s.get(Job, job_id), "summary")
            budget = _ledger(s, job_id)
        [revision] = _all(app.ctx, app, RevisionRow, job_id)
        assert revision.revision == 1 and len(revision.ir["document"]["pages"]) == 5
        assert {c.page_index for c in _all(app.ctx, app, CandidateRow, job_id)} == set(range(5))
        [node] = [n for n in report["nodes"] if n.get("takeover")]
        assert node["status"] == "succeeded" and node["takeover"] == dict(
            from_attempt=1,
            late_ignored=0,
            reused=3 if after else 0,
            sent=0 if after else 3,
            blocked=0,
            pages=[
                dict(page_index=i, engine="FIXTURE", action="reused" if after else "sent") for i in [1, 3, 4]
            ],
        )
        assert sum(n["retry"]["reserved_units"] for n in report["nodes"] if n.get("retry")) == 15
        assert sum(n["retry"]["dispatches"] for n in report["nodes"] if n.get("retry")) == 3
        assert all("settle" in b or "release" in b for b in budget.values())
        calls = [i for i in _all(app.ctx, app, Invocation, job_id) if i.node_id == node["node_id"]]
        assert sum(i.billable_units for i in calls) == 3
        assert sum(bool(i.wire_digest) for i in calls) == 3
    finally:
        app.ctx.db.dispose()
