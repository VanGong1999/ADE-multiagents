"""Duration semantics, bounded startup attempts and read-only transitions."""

import io
import json
import os
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from tools.check_isolated_postgres import clean_env

from omniocr.api.errors import install
from omniocr.cli import supervisor
from omniocr.cli.main import build_parser
from omniocr.data_factory.synth import generate
from omniocr.observability.trace import _ms, build_trace
from omniocr.storage.models import Job

pytestmark = pytest.mark.integration


def test_lease_snapshot_and_attempt_duration_are_independent(app):
    doc = generate(121932, pages=1)
    app.register(doc)
    scope = app.a.scope
    job = app.ctx.intake.submit(scope, "unit.pdf", io.BytesIO(doc.pdf), "lease-observation", {})
    runner = app.ctx.runner(owner="private-first-worker")
    lease = runner.q.claim()
    assert lease.job_id == job.job_id

    def inspect():
        with app.ctx.db.tenant_session(scope) as s:
            trace = build_trace(s, s.get(Job, job.job_id), "summary")
            return next(n for n in trace["nodes"] if n["node_id"] == lease.node_id)

    live = inspect()
    assert live["status"] == "running" and live["run_ms"] is None
    assert "private-first-worker" not in json.dumps(live)
    assert runner.q.heartbeat(lease)
    assert datetime.fromisoformat(inspect()["lease_expires_at"]) > datetime.fromisoformat(
        live["lease_expires_at"]
    )
    runner.q.lease = timedelta(seconds=-1)
    assert runner.q.heartbeat(lease)
    assert runner.q.watchdog() == 1
    ended = inspect()
    assert ended["error_code"] == "LEASE_EXPIRED"
    assert "lease_expires_at" not in ended and ended["run_ms"] is None


def test_negative_clock_drift_is_not_zero_duration():
    start = datetime.now(UTC)
    assert _ms(start, start - timedelta(microseconds=1)) is None
    assert _ms(start, start) == 0
    assert _ms(start, start + timedelta(milliseconds=11)) == 11


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_late_writer_loss_never_replays_business_writes(method):
    class ReadOnly(Exception):
        sqlstate = "25006"

    api = FastAPI()
    install(api)

    @api.api_route("/write", methods=[method])
    def lost_writer():
        raise OperationalError("sensitive payload", None, ReadOnly())

    with TestClient(api) as client:
        r = client.request(method, "/write")
        assert r.status_code == 503 and "sensitive" not in r.text
        assert r.headers["Retry-After"] == "2" and r.json()["retryable"] == (method == "GET")
        assert r.json()["code"] == "DATABASE_READ_ONLY"


def test_refused_configuration_does_not_restart(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omniocr.cli.main",
            "serve",
            "--supervise",
            "--pg-app-role",
            "omniocr_app",
            "--var",
            str(tmp_path),
        ],
        env=clean_env(),
        timeout=12,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2 and json.loads(result.stdout)["error"] == "POSTGRES_DSN_REQUIRED"
    assert result.stderr.count("service_spawn") == 1
    assert not (tmp_path / "omniocr.db").exists()


def test_restart_cap_and_signal_restoration(tmp_path, monkeypatch, capsys):
    # Fail to connect to an absent socket in this test's own directory.
    monkeypatch.setenv("OMNIOCR_DSN", f"postgresql+psycopg://local@/temporary?host={tmp_path}")
    monkeypatch.setattr(supervisor, "_DELAYS", (0, 0))
    logger = supervisor.logging.getLogger("omniocr")
    monkeypatch.setattr(logger, "handlers", [])
    monkeypatch.setattr(logger, "propagate", False)
    monkeypatch.setattr(logger, "level", logger.level)
    args = build_parser().parse_args(["serve", "--supervise", "--var", str(tmp_path)])
    original = signal.getsignal(signal.SIGTERM)
    assert supervisor.supervise(args) == 1
    assert signal.getsignal(signal.SIGTERM) == original
    assert "service_restarts_exhausted" in capsys.readouterr().err
    assert not os.path.exists(tmp_path / "omniocr.db")


def test_supervised_drain_closes_event_stream_before_stopping(tmp_path):
    import time

    import httpx
    from tests.conftest import _make_app

    from omniocr.app_context import build_context

    root = tmp_path / "drain"
    ctx = build_context(root, profile="cpu")
    try:
        app = _make_app(ctx)
        job = ctx.intake.submit(
            app.a.scope, "pending.pdf", io.BytesIO(generate(121842, pages=1).pdf), "drain-job", {}
        )
        assert ctx.runner().q.claim().job_id == job.job_id
    finally:
        ctx.db.dispose()

    with subprocess.Popen(
        [sys.executable, "-m", "omniocr.cli.main", "serve", "--var", str(root), "--supervise"],
        env=clean_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        try:
            import selectors

            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=15)
            banner = b""
            while len(banner) < 4096:
                line = proc.stdout.readline()
                assert line
                banner += line
                if line.strip() == b"}":
                    break
            base = json.loads(banner)["listening"]
            assert base.startswith("http://127.0.0.1:")
            with httpx.Client(
                base_url=base + "/api/v1/",
                trust_env=False,
                timeout=6,
                headers={"Authorization": "Bearer " + app.a.api_key},
            ) as client:
                for _ in range(60):
                    try:
                        if client.get("health/ready").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.1)
                with client.stream("GET", f"jobs/{job.job_id}/events", params={"max_seconds": 120}) as stream:
                    lines = stream.iter_lines()
                    assert stream.status_code == 200 and next(lines).startswith("retry:")
                    proc.terminate()
                    assert proc.wait(timeout=6) == 0
                    assert "event: end" not in list(lines)
            assert proc.stderr.read().count(b"service_spawn") == 1
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
