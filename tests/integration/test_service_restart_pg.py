"""Full service process loss and a socket-only PostgreSQL outage. No shared services."""

import io
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager, suppress

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from tests.conftest import _make_app
from tools.check_isolated_postgres import clean_env, isolated_cluster

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.pipeline.queue import _ledger
from omniocr.storage.models import Invocation, JobEvent, RevisionRow, WorkItem

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("OMNIOCR_PG_DRILL") != "1", reason="isolated recovery drill only"),
]


@contextmanager
def service(root, dsn, key, name):
    env = clean_env()
    env.update(OMNIOCR_DSN=dsn, OMNIOCR_SSE_REPLAY_WINDOW="2")
    with (
        (root / name).open("xb") as stdout,
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "omniocr.cli.main",
                "serve",
                "--profile",
                "cpu",
                "--var",
                str(root),
                "--pg-app-role",
                "omniocr_app",
                "--port",
                "0",
            ],
            env=env,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
        ) as process,
    ):
        try:
            for _ in range(200):
                assert process.poll() is None
                try:
                    url = json.loads((root / name).read_text())["listening"]
                except json.JSONDecodeError:
                    time.sleep(0.1)
                    continue
                break
            else:
                pytest.fail("listener did not start")
            assert url.startswith("http://127.0.0.1:")
            with httpx.Client(
                base_url=url + "/api/v1/",
                trust_env=False,
                timeout=8,
                headers={"Authorization": "Bearer " + key},
            ) as client:
                for _ in range(80):
                    try:
                        if client.get("health/ready").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                else:
                    pytest.fail("service did not become ready")
                yield process, client
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def test_joint_service_and_postgres_loss(tmp_path):
    def outage():
        assert client.get("health").status_code == 200
        for path in ("health/ready", "jobs/" + ids[0]):
            resp = client.get(path)
            assert resp.status_code == 503 and resp.json()["code"] == "DATABASE_UNAVAILABLE"
            assert resp.json()["retryable"] and resp.headers["retry-after"] == "2"
            assert resp.json()["request_id"] == resp.headers["x-request-id"]
            assert "psycopg" not in resp.text and "omniocr_owner" not in resp.text
        proc.kill()
        assert proc.wait(timeout=10) < 0

    with isolated_cluster(during_outage=outage) as (dsn, restart):
        root = tmp_path / "instance"
        ctx = build_context(root, dsn=dsn, profile="cpu", app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            batch = "drill-joint-crash-114"
            docs = [generate_invoice(714031, rows=34), generate_invoice(714032, rows=9)]
            options = dict(
                engines=["E09"],
                native_text="off",
                repair="off",
                languages="chi_sim+eng",
                dpi=200,
                schema={"template": "vat_invoice"},
            )
            ids = [
                ctx.intake.submit(
                    app.a.scope, f"{i}.pdf", io.BytesIO(doc.pdf), f"joint-input-{i}", options, batch_key=batch
                ).job_id
                for i, doc in enumerate(docs)
            ]
            # Hold exactly the first OCR stage commit, after its durable page receipts.
            # The lock belongs to the disposable cluster and vanishes on immediate shutdown.
            with ctx.db.engine.begin() as db:
                db.execute(
                    text("""CREATE FUNCTION pause_recognition() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                  IF current_user <> 'omniocr_app' THEN RAISE EXCEPTION 'role mismatch'; END IF;
                  PERFORM pg_advisory_xact_lock(714021);
                  RETURN NEW;
                END $$""")
                )
                db.execute(
                    text("""CREATE TRIGGER pause_ocr BEFORE UPDATE ON work_items
                FOR EACH ROW WHEN (NEW.stage='recognize' AND NEW.status='succeeded' AND NEW.attempt=1)
                EXECUTE FUNCTION pause_recognition()""")
                )
            blocker = ctx.db.engine.connect()
            try:
                blocker.execute(text("SELECT pg_advisory_xact_lock(714021)"))
                with service(root, dsn, app.a.api_key, "before") as (proc, client):
                    for _ in range(240):
                        with ctx.db.engine.connect() as db:
                            if db.scalar(
                                text(
                                    "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' "
                                    "AND objid=714021 AND NOT granted)"
                                )
                            ):
                                break
                        time.sleep(0.25)
                    else:
                        pytest.fail("worker did not reach the OCR commit")
                    with ctx.db.tenant_session(app.a.scope) as s:
                        item = s.scalars(
                            select(WorkItem).where(
                                WorkItem.stage == "recognize", WorkItem.status == "running"
                            )
                        ).one()
                        lost = item.job_id
                        receipts = set(
                            s.scalars(
                                select(Invocation.id).where(
                                    Invocation.job_id == lost,
                                    Invocation.tool == "ocr.recognize",
                                    Invocation.wire_digest.is_not(None),
                                )
                            )
                        )
                        assert receipts and item.lease_owner.startswith(f"api-worker-{proc.pid}-")
                    restart()
            finally:
                with suppress(DBAPIError):
                    blocker.close()
            ctx.db.dispose()
            with service(root, dsn, app.a.api_key, "after") as (replacement, live):
                assert replacement.pid != proc.pid
                for i, doc in enumerate(docs):
                    reply = live.post(
                        "jobs",
                        data={"batch_key": batch, "options": json.dumps(options)},
                        files={"file": (f"{i}.pdf", doc.pdf)},
                        headers={"Idempotency-Key": f"joint-input-{i}"},
                    )
                    assert reply.status_code == 200 and reply.json()["job_id"] == ids[i]
                # Production defaults. Let the lease expire without any clock or row mutations.
                for _ in range(200):
                    states = [live.get("jobs/" + jid).json() for jid in ids]
                    if all(
                        row["status"] in {"succeeded", "partial", "cancelled", "failed"} for row in states
                    ):
                        break
                    time.sleep(0.5)
                assert [row["status"] for row in states] == ["succeeded", "succeeded"]
                assert len(live.get("jobs").json()["jobs"]) == 2
                for jid, row in zip(ids, states, strict=True):
                    path = f"jobs/{jid}/events"
                    assert live.get(path).status_code == 410
                    cursor = row["last_event_id"] - 1
                    stream = live.get(path, params={"after_seq": cursor})
                    assert stream.status_code == 200 and stream.text.count("id: ") == 1
                    assert "event: end" in stream.text
                    assert (
                        live.get(
                            "jobs/" + jid, headers={"Authorization": "Bearer " + app.b.api_key}
                        ).status_code
                        == 404
                    )
            with ctx.db.tenant_session(app.a.scope) as s:
                assert states[0]["batch_id"] and states[0]["batch_id"] == states[1]["batch_id"]
                for jid, count in zip(ids, [2, 1], strict=True):
                    rev = s.scalars(select(RevisionRow).where(RevisionRow.job_id == jid)).one()
                    assert rev.revision == 1 and len(rev.ir["document"]["pages"]) == count
                    inv = s.scalars(select(Invocation).where(Invocation.job_id == jid)).all()
                    sent = {r.id for r in inv if r.tool == "ocr.recognize" and r.wire_digest}
                    assert len(sent) == count
                    if jid == lost:
                        assert sent == receipts
                    keys = [r.work_key for r in inv if r.billable_units]
                    assert len(set(keys)) == len(keys)
                    assert all("settle" in v or "release" in v for v in _ledger(s, jid).values())
                    events = list(s.scalars(select(JobEvent.kind).where(JobEvent.job_id == jid)))
                    assert events.count("node.lease_expired") == int(jid == lost)
                    assert events.count("job.succeeded") == 1
        finally:
            ctx.db.dispose()


def test_watermark_drift_blocks_a_running_service_after_database_restart(tmp_path):
    """The file is unchanged, but the live pool reconnects to a DB missing an applied deletion."""
    from tests.integration.test_snapshot_recovery import _intent

    from omniocr.intake import lifecycle
    from omniocr.storage.models import LifecycleState

    with isolated_cluster() as (dsn, restart):
        root = tmp_path / "restore"
        ctx = build_context(root, dsn=dsn, profile="cpu", app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            job = ctx.intake.submit(
                app.a.scope, "restore.pdf", io.BytesIO(generate_invoice(714052).pdf), "restore-job", {}
            )
            ledger = lifecycle.DeletionLedger(lifecycle.ledger_path(root))
            ledger.append(_intent(app, job))
            assert lifecycle.apply_ledger(ctx.db, ctx.store, ledger)["applied"] == 1
            with service(root, dsn, app.a.api_key, "listener") as (proc, client):
                assert client.get("jobs").status_code == 200
                restart()
                # Simulate a restored metadata watermark only in this private cluster.
                # Verify the cached file generation cannot hide a database change.
                with ctx.db.system_session() as s:
                    row = s.get(LifecycleState, lifecycle.STATE_ID)
                    row.applied_seq, row.chain_head = 0, None
                for path in ("jobs", "health/ready"):
                    response = client.get(path)
                    assert response.status_code == 503
                    assert response.json()["code"] == "RESTORE_LEDGER_PENDING"
                assert client.get("health").status_code == 200
                assert lifecycle.apply_ledger(ctx.db, ctx.store, ledger)["applied"] == 1
                assert client.get("jobs").status_code == 200
                assert client.get("jobs/" + job.job_id).status_code == 404
                with ctx.db.system_session() as s:
                    s.get(LifecycleState, lifecycle.STATE_ID).chain_head = "a" * 64
                assert client.get("jobs").json()["code"] == "LEDGER_DIVERGED"
                assert proc.poll() is None
        finally:
            ctx.db.dispose()


def test_stream_during_database_loss_does_not_advance_cursor(tmp_path):
    from datetime import timedelta

    from sqlalchemy import update

    from omniocr.pipeline.queue import now

    def while_down():
        tail = list(lines)
        assert "event: error" in tail
        assert 'data: {"code": "DATABASE_UNAVAILABLE"}' in tail
        assert not any(line.startswith("id:") for line in tail)
        assert "psycopg" not in str(tail)
        response = client.post(path + "/events/token")
        assert response.status_code == 503 and response.json()["retryable"] is False

    with isolated_cluster(during_outage=while_down) as (dsn, restart):
        root = tmp_path / "stream"
        ctx = build_context(root, dsn=dsn, profile="cpu", app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            job = ctx.intake.submit(
                app.a.scope, "stream.pdf", io.BytesIO(generate_invoice(714071).pdf), "stream-job", {}
            )
            with ctx.db.tenant_session(app.a.scope) as s:
                s.execute(update(WorkItem).values(available_at=now() + timedelta(minutes=3)))
            path = "jobs/" + job.job_id
            with service(root, dsn, app.a.api_key, "stream-instance") as (proc, client):
                cursor = client.get(path).json()["last_event_id"]
                assert cursor >= 1
                with client.stream("GET", path + "/events", params={"after_seq": cursor}) as events:
                    assert events.status_code == 200
                    lines = events.iter_lines()
                    assert next(lines) == "retry: 2000"
                    restart()
                assert proc.poll() is None
                assert client.get("health/ready").status_code == 200
                token = client.post(path + "/events/token").json()["token"]
                replay = client.get(
                    path + "/events",
                    params={"after_seq": cursor + 1, "max_seconds": 0.5, "stream_token": token},
                    headers={"Last-Event-ID": str(cursor - 1)},
                )
                assert replay.status_code == 200 and f"id: {cursor}\n" in replay.text
                assert client.get(path + "/events", params={"after_seq": cursor + 1}).status_code == 410
                assert client.get(path + "/events", params={"after_seq": -1}).status_code == 422
        finally:
            ctx.db.dispose()
