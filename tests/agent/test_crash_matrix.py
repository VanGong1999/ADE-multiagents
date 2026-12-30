"""FR-21.2#A / FR-21.3#A: crash-injection matrix around every stage's commit.

For each stage the worker "dies" (a BaseException nothing in the runner handles) at one of three points:
before the stage handler runs, inside the completion transaction after the stage's durable writes but
before commit, and right after the commit. After restart (lease expiry, watchdog, fresh caches) the job
must reach the same terminal outcome and canonical result as an uncrashed run, with exactly one committed
revision, no dangling budget reservation and no invocation left open.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, update
from tests.conftest import _make_app

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.observability.replay import projection
from omniocr.pipeline.queue import WorkQueue, _ledger, now
from omniocr.pipeline.runner import Runner
from omniocr.storage.cache import ScopedCache
from omniocr.storage.models import Invocation, Job, JobEvent, RevisionRow, WorkItem

pytestmark = pytest.mark.integration

STAGES = ("inspect", "render", "recognize", "reconcile", "ground", "extract", "verify", "repair", "finalize")
POINTS = ("before_handler", "before_commit", "after_commit")
TERMINAL_EVENTS = ("job.succeeded", "job.partial", "job.failed", "job.cancelled")


class _Crash(BaseException):
    pass


def _restart(app) -> None:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.status == "running")
            .values(lease_expires_at=now() - timedelta(seconds=1))
        )
    WorkQueue(app.ctx.db, "dog").watchdog()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(WorkItem).where(WorkItem.status == "ready").values(available_at=now()))
    app.ctx.ocr_cache = ScopedCache()


def _outcome(app, job_id: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        revs = s.execute(select(RevisionRow).where(RevisionRow.job_id == job_id)).scalars().all()
        dangling = [
            ref
            for ref, kinds in _ledger(s, job_id).items()
            if "settle" not in kinds and "release" not in kinds
        ]
        open_inv = (
            s.execute(
                select(Invocation).where(
                    Invocation.job_id == job_id, Invocation.state.in_(("intent", "sent"))
                )
            )
            .scalars()
            .all()
        )
        commits = (
            s.execute(select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.kind.in_(TERMINAL_EVENTS)))
            .scalars()
            .all()
        )
        return {
            "status": job.status,
            "revisions": len(revs),
            "projection": projection(revs[0].ir) if revs else None,
            "dangling": dangling,
            "open_invocations": len(open_inv),
            "terminal_events": len(commits),
        }


def _run(tmp: Path, stage: str | None, point: str | None, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    app = _make_app(build_context(tmp))
    doc = generate(7, pages=2)
    res = app.submit(doc, "crash")
    fired = {"n": 0}
    if stage is not None and point == "before_handler":
        original = getattr(Runner, f"stage_{stage}")

        def crash_first(self, lease):  # type: ignore[no-untyped-def]
            if fired["n"] == 0:
                fired["n"] += 1
                raise _Crash(stage)
            return original(self, lease)

        monkeypatch.setattr(Runner, f"stage_{stage}", crash_first)
    elif stage is not None:
        orig_complete = WorkQueue.complete

        def complete(self, lease, status, result=None, error_code=None, session_hook=None):  # type: ignore[no-untyped-def]
            if lease.stage != stage or fired["n"]:
                return orig_complete(self, lease, status, result, error_code, session_hook)
            fired["n"] += 1
            if point == "before_commit":

                def hook(s, job):  # type: ignore[no-untyped-def]
                    if session_hook is not None:
                        session_hook(s, job)
                    raise _Crash(stage)

                return orig_complete(self, lease, status, result, error_code, hook)
            orig_complete(self, lease, status, result, error_code, session_hook)
            raise _Crash(stage)

        monkeypatch.setattr(WorkQueue, "complete", complete)
    if stage is not None:
        with pytest.raises(_Crash):
            app.ctx.runner().run_until_idle(max_steps=400)
        assert fired["n"] == 1
        _restart(app)
    app.ctx.runner().run_until_idle(max_steps=400)
    out = _outcome(app, res.job_id)
    app.ctx.db.dispose()
    monkeypatch.undo()
    return out


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    mp = pytest.MonkeyPatch()
    try:
        return _run(tmp_path_factory.mktemp("base"), None, None, mp)
    finally:
        mp.undo()


def test_baseline_is_clean(baseline) -> None:  # type: ignore[no-untyped-def]
    assert baseline["status"] in ("succeeded", "partial")
    assert baseline["revisions"] == 1 and baseline["projection"]["atoms"]
    assert baseline["dangling"] == [] and baseline["open_invocations"] == 0


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("stage", STAGES)
def test_crash_point_recovers_to_the_same_result(stage, point, baseline, tmp_path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    out = _run(tmp_path / "v", stage, point, monkeypatch)
    assert out["status"] == baseline["status"]
    assert out["revisions"] == 1
    assert out["terminal_events"] == baseline["terminal_events"] == 1
    assert out["projection"] == baseline["projection"]
    assert out["dangling"] == []
    assert out["open_invocations"] == 0
