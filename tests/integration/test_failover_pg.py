"""One supervisor, one fixed client origin and two disposable socket-only PostgreSQL instances."""

import io
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import httpx
import psycopg
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from tests.conftest import _make_app
from tools.check_isolated_postgres import BIN, clean_env, isolated_cluster

from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.pipeline.queue import _ledger
from omniocr.storage.models import Invocation, JobEvent, RevisionRow, WorkItem

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.getenv("OMNIOCR_PG_DRILL") != "1", reason="isolated failover drill only"),
]


@contextmanager
def replicas():
    # Neither a data directory nor a connection string can be passed into the drill.
    with isolated_cluster() as (dsn, _):
        primary = Path(dsn.split("?host=")[1])
        home = primary.parent
        data, mirror, standby = home / "data", home / "mirror", home / "replica"
        alias = home / "writer"
        alias.symlink_to(primary)
        standby.mkdir(mode=0o700)
        assert len(os.fsencode(standby / ".s.PGSQL.5432")) < 104

        def pg(name, *args):
            subprocess.run([BIN / name, *args], env=clean_env(), capture_output=True, check=True, timeout=75)

        def control(directory, *options):
            assert directory in (data, mirror) and directory.resolve() == directory
            pg("pg_ctl", "-D", directory, "-w", *options)

        with (data / "pg_hba.conf").open("a") as hba:
            hba.write("local replication omniocr_owner trust\n")
        control(data, "reload")
        pg(
            "pg_basebackup",
            "-c",
            "fast",
            "-w",
            "-h",
            primary,
            "-U",
            "omniocr_owner",
            "-D",
            mirror,
            "-X",
            "stream",
            "-R",
        )
        with (mirror / "postgresql.auto.conf").open("a") as config:
            config.write("unix_socket_directories = '" + str(standby).replace("'", "''") + "'\n")

        def switch():
            params = {"dbname": "omniocr", "user": "omniocr_owner", "connect_timeout": 5}
            with (
                psycopg.connect(host=str(primary), **params) as src,
                psycopg.connect(host=str(standby), **params) as dest,
            ):
                assert dest.execute("SELECT pg_is_in_recovery()").fetchone()[0]
                pinned = src.execute("SELECT pg_current_wal_flush_lsn()").fetchone()[0]
                for _ in range(100):
                    if dest.execute("SELECT pg_last_wal_replay_lsn() >= %s::pg_lsn", (pinned,)).fetchone()[0]:
                        break
                    time.sleep(0.1)
                else:
                    pytest.fail("replica did not replay durable work")
            control(data, "-m", "immediate", "stop")
            assert not (data / "postmaster.pid").exists()
            (home / "next").symlink_to(standby)
            (home / "next").replace(alias)

        def promote():
            assert not (data / "postmaster.pid").exists() and alias.resolve() == standby
            control(mirror, "promote")

        try:
            control(mirror, "-l", home / "mirror.log", "start")
            yield dsn.replace(str(primary), str(alias)), switch, promote
        finally:
            if (mirror / "postmaster.pid").exists():
                control(mirror, "-m", "fast", "stop")


def _ready(client, process):
    for _ in range(100):
        assert process.poll() is None
        try:
            if client.get("health/ready", timeout=2).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    pytest.fail("the original listener did not become ready")


@contextmanager
def supervised(root, dsn, key):
    env = clean_env()
    env.update(OMNIOCR_DSN=dsn)
    banner, events = root / "listener", root / "events"
    with (
        banner.open("xb") as stdout,
        events.open("xb") as stderr,
        subprocess.Popen(
            [
                sys.executable,
                "-m",
                "omniocr.cli.main",
                "serve",
                "--supervise",
                "--profile",
                "cpu",
                "--var",
                str(root),
                "--pg-app-role",
                "omniocr_app",
            ],
            env=env,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        ) as process,
    ):
        try:
            for _ in range(200):
                assert process.poll() is None
                try:
                    url = json.loads(banner.read_text())["listening"]
                    break
                except json.JSONDecodeError:
                    time.sleep(0.1)
            else:
                pytest.fail("supervised service failed to bind")
            assert url.startswith("http://127.0.0.1:")
            with httpx.Client(
                base_url=url + "/api/v1/",
                trust_env=False,
                timeout=6,
                headers={"Authorization": "Bearer " + key},
            ) as client:
                _ready(client, process)
                yield process, client
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=32)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
        assert process.returncode == 0
        assert json.loads(banner.read_text())["listening"] == url
        workers = [
            json.loads(line)["worker"]
            for line in events.read_text().splitlines()
            if '"event": "service_spawn"' in line
        ]
        assert len(set(workers)) == len(workers) == 2


def _receipts(s, job_id):
    return set(
        s.scalars(
            select(Invocation.id).where(
                Invocation.job_id == job_id,
                Invocation.tool == "ocr.recognize",
                Invocation.wire_digest.is_not(None),
            )
        )
    )


def test_failover_with_bound_listener_and_ocr_receipts(tmp_path):
    with replicas() as (dsn, switch, promote):
        root = tmp_path / "instance"
        ctx = build_context(root, dsn=dsn, profile="cpu", app_role="omniocr_app")
        try:
            app = _make_app(ctx)
            scope = app.a.scope
            docs = [generate_invoice(121041, rows=32), generate_invoice(121042, rows=8)]
            options = dict(
                engines=["E09"],
                native_text="off",
                repair="off",
                languages="chi_sim+eng",
                dpi=200,
                schema={"template": "vat_invoice"},
            )
            jobs = [
                ctx.intake.submit(
                    scope,
                    f"{i}.pdf",
                    io.BytesIO(doc.pdf),
                    f"promote-job-{i}",
                    options,
                    batch_key="failover-batch-121",
                )
                for i, doc in enumerate(docs)
            ]
            with ctx.db.engine.begin() as db:
                db.execute(
                    text("""CREATE FUNCTION hold_stage() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                      IF current_user <> 'omniocr_app' THEN RAISE EXCEPTION 'role mismatch'; END IF;
                      PERFORM pg_advisory_xact_lock(121041);
                      RETURN NEW;
                    END $$""")
                )
                db.execute(
                    text("""CREATE TRIGGER hold_stage BEFORE UPDATE ON work_items
                    FOR EACH ROW WHEN (NEW.stage='recognize' AND NEW.status='succeeded' AND NEW.attempt=1)
                    EXECUTE FUNCTION hold_stage()""")
                )
            blocker = ctx.db.engine.connect()
            try:
                blocker.execute(text("SELECT pg_advisory_xact_lock(121041)"))
                with supervised(root, dsn, app.a.api_key) as (parent, client):
                    for _ in range(240):
                        with ctx.db.engine.connect() as db:
                            if db.scalar(
                                text(
                                    "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='advisory' "
                                    "AND objid=121041 AND NOT granted)"
                                )
                            ):
                                break
                        time.sleep(0.25)
                    else:
                        pytest.fail("OCR stage did not reach commit")
                    with ctx.db.tenant_session(scope) as s:
                        item = s.scalars(
                            select(WorkItem).where(
                                WorkItem.stage == "recognize", WorkItem.status == "running"
                            )
                        ).one()
                        lost = item.job_id
                        before = _receipts(s, lost)
                        assert before and item.lease_owner.startswith("api-worker-")
                        worker = int(item.lease_owner.split("-")[2])
                    start = time.monotonic()
                    switch()
                    assert client.get("health").status_code == 200
                    for method, path in (("GET", "health/ready"), ("GET", "jobs"), ("POST", "jobs")):
                        r = client.request(method, path)
                        assert r.status_code == 503 and r.json()["code"] == "DATABASE_READ_ONLY"
                        assert r.json()["retryable"] == (method == "GET") and r.headers["Retry-After"] == "2"
                    assert parent.poll() is None and worker != parent.pid and os.getpgid(worker) == parent.pid
                    os.kill(worker, signal.SIGKILL)
                    promote()
                    _ready(client, parent)
                    ready = time.monotonic() - start
                    for _ in range(200):
                        states = [client.get("jobs/" + job.job_id).json() for job in jobs]
                        if all(row["status"] == "succeeded" for row in states):
                            break
                        time.sleep(0.5)
                    assert [row["status"] for row in states] == ["succeeded", "succeeded"]
                    assert len(client.get("jobs").json()["jobs"]) == 2
                    assert states[0]["batch_id"] == states[1]["batch_id"] == jobs[0].batch_id
                    report = {
                        "ready_seconds": round(ready, 2),
                        "batch_seconds": round(time.monotonic() - start, 2),
                    }
                    for row, job in zip(states, jobs, strict=True):
                        stream = client.get(
                            f"jobs/{job.job_id}/events", params={"after_seq": row["last_event_id"] - 1}
                        )
                        assert stream.status_code == 200 and stream.text.count("id: ") == 1
                        assert (
                            client.get(
                                "jobs/" + job.job_id, headers={"Authorization": "Bearer " + app.b.api_key}
                            ).status_code
                            == 404
                        )
                    ctx.db.dispose()
                    with ctx.db.tenant_session(scope) as s:
                        assert s.scalar(text("SELECT NOT pg_is_in_recovery()"))
                        for job, count in zip(jobs, [2, 1], strict=True):
                            jid = job.job_id
                            rev = s.scalars(select(RevisionRow).where(RevisionRow.job_id == jid)).one()
                            assert rev.revision == 1 and len(rev.ir["document"]["pages"]) == count
                            sent = _receipts(s, jid)
                            assert len(sent) == count
                            if jid == lost:
                                assert sent == before
                            charges = [
                                r.work_key
                                for r in s.scalars(select(Invocation).where(Invocation.job_id == jid))
                                if r.billable_units
                            ]
                            assert charges and len(set(charges)) == len(charges)
                            assert all(
                                "settle" in row or "release" in row for row in _ledger(s, jid).values()
                            )
                            events = list(s.scalars(select(JobEvent.kind).where(JobEvent.job_id == jid)))
                            assert events.count("node.lease_expired") == int(jid == lost)
                            assert events.count("job.succeeded") == 1
                    print("failover", json.dumps(report))
            finally:
                with suppress(DBAPIError):
                    blocker.close()
        finally:
            ctx.db.dispose()
