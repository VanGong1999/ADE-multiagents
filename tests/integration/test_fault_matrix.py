"""FR-35.3 fault rows not covered elsewhere: DB connection lost around commit, storage pressure with
work in flight, dead letters and authorized reruns. The full matrix is in docs/operations/fault-matrix.md.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.intake.retention import delete_document
from omniocr.pipeline.queue import WorkQueue, now
from omniocr.storage.models import Job, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


def _disconnect() -> OperationalError:
    return OperationalError("COMMIT", {}, ConnectionError("server closed the connection unexpectedly"))


def _recover(app) -> None:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.status == "running")
            .values(lease_expires_at=now() - timedelta(seconds=1))
        )
    WorkQueue(app.ctx.db, "dog").watchdog()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(WorkItem).where(WorkItem.status == "ready").values(available_at=now()))


def _status(app, job_id: str, scope=None) -> tuple[str, int]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(scope or app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        revs = s.execute(select(RevisionRow).where(RevisionRow.job_id == job_id)).scalars().all()
        return job.status, len(revs)


@pytest.mark.parametrize("when", ["before_commit", "after_commit"])
@pytest.mark.parametrize("stage", ["recognize", "finalize"])
def test_db_disconnect_at_commit_recovers_once(app_any, monkeypatch, stage, when) -> None:  # type: ignore[no-untyped-def]
    app = app_any
    res = app.submit(generate(8, pages=2), f"db-{stage}-{when}")
    orig = WorkQueue.complete
    fired = {"n": 0}

    def complete(self, lease, status, result=None, error_code=None, session_hook=None):  # type: ignore[no-untyped-def]
        if lease.stage != stage or fired["n"]:
            return orig(self, lease, status, result, error_code, session_hook)
        fired["n"] += 1
        if when == "after_commit":
            orig(self, lease, status, result, error_code, session_hook)
        raise _disconnect()

    monkeypatch.setattr(WorkQueue, "complete", complete)
    with pytest.raises(OperationalError):
        app.ctx.runner().run_until_idle(max_steps=400)
    monkeypatch.undo()
    _recover(app)
    app.ctx.runner().run_until_idle(max_steps=400)
    status, revisions = _status(app, res.job_id)
    assert status in ("succeeded", "partial") and revisions == 1


def test_storage_pressure_refuses_new_work_but_finishes_admitted(app) -> None:  # type: ignore[no-untyped-def]
    admitted = app.submit(generate(9), "before-pressure")
    storage = app.ctx.profile.storage.model_copy(update={"refuse_when_fs_used_ratio": 0.0})
    app.ctx.intake.profile = app.ctx.profile.model_copy(update={"storage": storage})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        doc = generate(10)
        r = c.post(
            "/api/v1/jobs",
            headers={"Authorization": f"Bearer {app.a.api_key}"},
            files={"file": ("a.pdf", doc.pdf, "application/pdf")},
        )
    assert r.status_code == 503 and r.json()["code"] == "STORAGE_PRESSURE" and r.json()["retryable"]
    app.ctx.runner().run_until_idle(max_steps=400)
    assert _status(app, admitted.job_id)[0] in ("succeeded", "partial")


def test_sqlite_writer_lock_is_waited_out_not_lost(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(11), "db-lock")
    path = app.ctx.db.engine.url.database
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        con = sqlite3.connect(path, timeout=0, isolation_level=None)
        con.execute("BEGIN IMMEDIATE")
        held.set()
        release.wait(10)
        time.sleep(1.0)
        con.execute("ROLLBACK")
        con.close()

    t = threading.Thread(target=hold)
    t.start()
    assert held.wait(5)
    release.set()
    t0 = time.monotonic()
    app.ctx.runner().run_until_idle(max_steps=400)
    waited = time.monotonic() - t0
    t.join()
    assert waited >= 0.9
    assert _status(app, res.job_id) == ("succeeded", 1)


def _operator_and_viewer(app):  # type: ignore[no-untyped-def]
    ids = IdentityService(app.ctx.db)
    boot = ids.bootstrap("tenant-dl")
    admin = ids.authenticate(boot.api_key)
    out = {}
    for role in ("operator", "viewer"):
        key = ids.create_api_key(admin, ids.create_principal(admin, f"dl-{role}", {role}))
        out[role] = (ids.authenticate(key), key)
    return out


def test_dead_letters_are_coded_and_rerun_is_a_new_authorized_run(app, synth) -> None:  # type: ignore[no-untyped-def]
    t = _operator_and_viewer(app)
    op_scope, op_key = t["operator"]
    failed = app.submit(synth, "dl-1", tenant=type(app.a)(op_scope, op_key))
    with app.ctx.db.tenant_session(op_scope) as s:
        s.execute(select(Job).where(Job.id == failed.job_id)).scalar_one().deadline_at = now() - timedelta(1)
    app.ctx.runner().run_until_idle(max_steps=400)
    assert _status(app, failed.job_id, op_scope)[0] == "failed"

    op = {"Authorization": f"Bearer {op_key}"}
    viewer = {"Authorization": f"Bearer {t['viewer'][1]}"}
    other = {"Authorization": f"Bearer {app.b.api_key}"}
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        assert c.get("/api/v1/dead-letters", headers=viewer).status_code == 403
        dl = c.get("/api/v1/dead-letters", headers=op)
        assert dl.status_code == 200
        entry = next(d for d in dl.json()["dead_letters"] if d["job_id"] == failed.job_id)
        assert entry["error_code"] == "JOB_DEADLINE_EXCEEDED" and entry["stop_reason"] == "deadline"
        dump = json.dumps(dl.json(), ensure_ascii=False)
        assert all(line["text"] not in dump for p in synth.ground_truth["pages"] for line in p["lines"])
        assert c.get("/api/v1/dead-letters", headers=other).json()["dead_letters"] == []

        listed = c.get("/api/v1/jobs", params={"job_id": failed.job_id}, headers=op).json()["jobs"]
        assert listed[0]["stop_reason"] == "deadline"
        assert c.get(f"/api/v1/jobs/{failed.job_id}", headers=op).json()["stop_reason"] == "deadline"
        url = f"/api/v1/jobs/{failed.job_id}/rerun"
        assert c.post(url, headers=viewer).status_code == 403
        assert c.post(url, headers=other).status_code == 404
        r = c.post(url, headers={**op, "Idempotency-Key": "rr-1"})
        assert r.status_code == 202, r.text
        new_id = r.json()["job_id"]
        assert new_id != failed.job_id and r.json()["rerun_of"] == failed.job_id
        again = c.post(url, headers={**op, "Idempotency-Key": "rr-1"})
        assert again.status_code == 200 and again.json()["job_id"] == new_id
        from omniocr.storage.models import JobEvent

        with app.ctx.db.tenant_session(op_scope) as s:
            events = s.scalars(
                select(JobEvent).where(JobEvent.job_id == failed.job_id, JobEvent.kind == "job.rerun")
            ).all()
            assert [event.payload for event in events] == [{"code": new_id}]
        assert c.post(f"/api/v1/jobs/{new_id}/rerun", headers=op).json()["code"] == "JOB_NOT_TERMINAL"
        app.ctx.runner().run_until_idle(max_steps=400)
        assert _status(app, new_id, op_scope)[0] in ("succeeded", "partial")
        collision = c.post(f"/api/v1/jobs/{new_id}/rerun", headers={**op, "Idempotency-Key": "rr-1"})
        assert collision.status_code == 409
        assert _status(app, failed.job_id, op_scope)[0] == "failed"  # history is not rewritten

        with app.ctx.db.tenant_session(op_scope) as s:
            doc_id = s.execute(select(Job.document_id).where(Job.id == failed.job_id)).scalar_one()
        delete_document(app.ctx.db, op_scope, doc_id)
        assert c.post(url, headers=op).status_code == 404
