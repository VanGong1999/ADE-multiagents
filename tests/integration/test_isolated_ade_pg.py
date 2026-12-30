"""Real PostgreSQL transaction loss. Only run via check_isolated_postgres.py --suite recovery."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from tests.conftest import _make_app
from tests.integration.test_invocation_ledger import _Crash, _restart_after_crash
from tests.integration.test_review_handoff import Api, _item, _principal, _run
from tests.integration.test_successor_plans import _all, _drain
from tests.integration.test_successor_resume import Interrupted
from tools.check_isolated_postgres import isolated_cluster

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.synth import generate
from omniocr.domain.states import NodeStatus
from omniocr.observability.deadletter import rerun
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import LateResult, _ledger, now
from omniocr.storage.models import Invocation, Job, ReviewDecisionRow, ReviewItem, RevisionRow, WorkItem

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("OMNIOCR_PG_DRILL") != "1", reason="requires a new disposable PostgreSQL cluster"
    ),
]


@pytest.fixture
def private_pg(tmp_path):
    with isolated_cluster() as (dsn, restart):
        ctx = build_context(tmp_path / "var", dsn=dsn, app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            with ctx.db.tenant_session(app.a.scope) as s:
                assert s.scalar(text("show listen_addresses")) == ""
                assert s.scalar(text("show fsync")) == "on"
                assert s.scalar(text("select current_user")) == "omniocr_app"
                assert not s.scalar(
                    text("select rolsuper or rolbypassrls from pg_roles where rolname=current_user")
                )
            yield app, restart
        finally:
            ctx.db.dispose()


def before_finalize(ctx):
    runner = ctx.runner("publishing")
    for _ in range(20):
        lease = runner.q.claim()
        assert lease
        if lease.stage == "finalize":
            return runner, lease
        runner.execute(lease)
    pytest.fail("never reached version commit")


def intercept_commit(runner, intercept):
    finalize = runner.stage_finalize

    def prepare(lease):
        out = finalize(lease)
        hook = out.hook

        def pending(s, job):
            hook(s, job)
            s.flush()
            assert s.scalar(select(RevisionRow.id).where(RevisionRow.job_id == job.id))
            assert s.scalar(select(ReviewItem.id).where(ReviewItem.job_id == job.id))
            intercept(s)

        out.hook = pending
        return out

    runner.stage_finalize = prepare


def test_postgres_publication_transaction_lost(private_pg):
    app, restart = private_pg
    ctx = app.ctx
    jid = app.submit(
        generate_invoice(710771, rows=41),
        "uncommitted-invoice",
        options={"schema": {"template": "vat_invoice"}},
    ).job_id
    runner, lease = before_finalize(ctx)
    crashed = []

    def stop(s):
        restart()
        crashed.append(True)
        s.execute(text("select 1"))

    intercept_commit(runner, stop)
    with pytest.raises(DBAPIError):
        runner.execute(lease)
    assert crashed == [True]
    assert not _all(ctx, app, RevisionRow, jid) and not _all(ctx, app, ReviewItem, jid)
    _restart_after_crash(app)
    job = _drain(ctx, app, jid)
    assert job.status == "succeeded", job.error_code
    [rev] = _all(ctx, app, RevisionRow, jid)
    assert rev.revision == 1 and len(rev.ir["document"]["pages"]) == 2
    assert _item(app, jid, "field:total")
    with pytest.raises(LateResult):
        runner.q.complete(lease, NodeStatus.SUCCEEDED, {})
    with ctx.db.tenant_session(app.a.scope) as s:
        assert all("settle" in v or "release" in v for v in _ledger(s, jid).values())
    with ctx.db.tenant_session(app.b.scope) as s:
        assert not s.scalar(select(ReviewItem.id).where(ReviewItem.job_id == jid))
        assert not s.scalar(select(RevisionRow.id).where(RevisionRow.job_id == jid))


def test_postgres_takeover_after_lost_delivery(private_pg):
    app, restart = private_pg
    ctx = app.ctx
    engine = Interrupted(ctx.providers["FIXTURE"])
    ctx.providers["FIXTURE"] = engine
    jid = app.submit(
        generate(710772, pages=5), "pg-uncertain", options={"native_text": "off", "repair": "off"}
    ).job_id
    worker = ctx.runner("first")
    assert worker.run_until_idle(3) == 3
    with ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(WorkItem).where(WorkItem.status == "ready").values(available_at=now()))
    lease = worker.q.claim()
    assert lease and lease.node_id.startswith("recognize#")
    with pytest.raises(_Crash):
        worker.execute(lease)
    restart()
    _restart_after_crash(app)
    job = _drain(ctx, app, jid)
    assert (job.status, engine.calls) == ("partial", {0: 1, 1: 2, 2: 1, 3: 2, 4: 2})
    assert len(_all(ctx, app, RevisionRow, jid)) == 1
    with ctx.db.tenant_session(app.a.scope) as s:
        trace = build_trace(s, s.get(Job, jid), "summary")
        assert all("settle" in v or "release" in v for v in _ledger(s, jid).values())
    [recovery] = [n["takeover"] for n in trace["nodes"] if n.get("takeover")]
    assert (recovery["reused"], recovery["blocked"], recovery["sent"]) == (1, 1, 1)
    calls = [r for r in _all(ctx, app, Invocation, jid) if r.node_id == lease.node_id]
    assert sum(bool(r.wire_digest) for r in calls) == 3


def test_postgres_handoff_waits_for_new_version(private_pg):
    import time

    app, _ = private_pg
    ctx = app.ctx
    jid, doc = _run(app, seed=710773)
    old = _item(app, jid, "field:total")
    _, key = _principal(app, "pg-reviewer", {"reviewer"})
    with TestClient(create_app(ctx)) as c:
        api = Api(c, doc)
        tag = api.item(key, old).headers["etag"]
        rc = api.evidence(key, {"fields": ["total"]}, old).json()["receipt_id"]
        latest = rerun(ctx, app.a.scope, jid, "new-invoice")["job_id"]
        runner, lease = before_finalize(ctx)
        staged, release = Event(), Event()
        writer = []

        def pause(s):
            writer.append(s.scalar(text("select pg_backend_pid()")))
            staged.set()
            assert release.wait(15)

        intercept_commit(runner, pause)
        with ThreadPoolExecutor(2) as pool:
            transaction = pool.submit(runner.execute, lease)
            try:
                assert staged.wait(10)
                submission = pool.submit(api.decide, key, old, tag, decision="accept", receipt_id=rc)
                # Observe a genuine lock wait on this private cluster before committing.
                blocked = text(
                    "select exists(select 1 from pg_stat_activity "
                    "where datname=current_database() and :writer = any(pg_blocking_pids(pid)))"
                )
                with ctx.db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                    for _ in range(200):
                        if connection.scalar(blocked, {"writer": writer[0]}):
                            break
                        assert not submission.done()
                        time.sleep(0.02)
                    else:
                        pytest.fail("review did not wait for document publication")
            finally:
                release.set()
            transaction.result(timeout=10)
            response = submission.result(timeout=10)
        assert (response.status_code, response.json()["code"]) == (409, "REVISION_SUPERSEDED")
        history = api.item(key, old).json()
        assert history["latest_review_id"] == _item(app, latest, "field:total")
        assert not history["decisions"]
        with ctx.db.tenant_session(app.a.scope) as s:
            assert not s.scalar(select(ReviewDecisionRow.id).where(ReviewDecisionRow.review_item_id == old))


def test_postgres_local_cpu_after_pair_receipts(tmp_path, monkeypatch):
    """Lose the process after durable OCR receipts but before publishing the page set."""
    with isolated_cluster() as (dsn, restart):
        root = tmp_path / "cpu"
        ctx = build_context(root, profile="cpu", dsn=dsn, app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            provider = type(ctx.providers["E09"])
            recognize = provider.recognize
            calls = []

            def count(self, page, timeout_s):
                calls.append(page.page_index)
                return recognize(self, page, timeout_s)

            monkeypatch.setattr(provider, "recognize", count)
            options = {
                "engines": ["E09"],
                "page_parallelism": 2,
                "native_text": "off",
                "repair": "off",
                "dpi": 200,
                "schema": {"template": "vat_invoice"},
            }
            jid = app.submit(generate_invoice(710794, rows=39), "pg-cpu", options=options).job_id
            runner = ctx.runner("lost")
            stage = runner.stage_recognize

            def lose_worker(lease):
                stage(lease)
                assert sorted(calls) == [0, 1]
                restart()
                raise _Crash()

            runner.stage_recognize = lose_worker
            with pytest.raises(_Crash):
                runner.run_until_idle()
            ctx.db.dispose()
            app.ctx = ctx = build_context(root, profile="cpu", dsn=dsn, app_role="omniocr_app")
            assert not _all(ctx, app, RevisionRow, jid)
            _restart_after_crash(app)
            job = _drain(ctx, app, jid)
            assert job.status == "succeeded", job.error_code
            assert sorted(calls) == [0, 1]
            [revision] = _all(ctx, app, RevisionRow, jid)
            assert len(revision.ir["document"]["pages"]) == 2
            inv = _all(ctx, app, Invocation, jid)
            assert len([i for i in inv if i.tool == "ocr.recognize" and i.wire_digest]) == 2
            billed = [i.work_key for i in inv if i.billable_units]
            assert len(billed) == len(set(billed))
            with ctx.db.tenant_session(app.a.scope) as s:
                assert all("settle" in v or "release" in v for v in _ledger(s, jid).values())
                trace = build_trace(s, job, "summary")
            assert not any("peer_page" in p for n in trace["nodes"] for p in n["page_routes"])
        finally:
            ctx.db.dispose()


@pytest.mark.parametrize("same_key", [True, False])
def test_postgres_batch_recovery_from_two_windows(private_pg, monkeypatch, same_key):
    from threading import Barrier

    from tests.integration.test_batch_recovery_fencing import JOBS, cancelled_batch

    app, _ = private_pg
    with TestClient(create_app(app.ctx)) as client:
        source = cancelled_batch(app, client)
        barrier = Barrier(2, timeout=10)
        original = app.ctx.intake._lookup

        def overlap(scope, key):
            found = original(scope, key)
            barrier.wait()
            return found

        def attempt(index):
            return client.post(
                f"{JOBS}/{source['job_id']}/rerun",
                json={"recovery_batch": source["batch_id"]},
                headers={"Idempotency-Key": f"window-{0 if same_key else index}"},
            )

        monkeypatch.setattr(app.ctx.intake, "_lookup", overlap)
        with ThreadPoolExecutor(2) as pool:
            replies = sorted(pool.map(attempt, (1, 2)), key=lambda r: r.status_code)
        if same_key:
            assert [r.status_code for r in replies] == [200, 202]
            assert replies[0].json() == dict(replies[1].json(), replayed=True)
        else:
            assert [r.status_code for r in replies] == [202, 409]
            assert "BATCH_CHANGED" in replies[1].text
        assert len(client.get(JOBS).json()["jobs"]) == 2
