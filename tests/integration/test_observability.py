"""NFR-06 / P1-F14: JSON logs carry IDs, durations and codes only; tenant metrics expose queue, errors,
retries, review rate, circuits and threshold alerts without crossing tenants."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.observability.logs import JsonFormatter, configure, event
from omniocr.observability.metrics import AlertPolicy, Registry, tenant_metrics
from omniocr.pipeline.kill_switch import KillSwitches

pytestmark = pytest.mark.integration


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    buf = io.StringIO()
    root = logging.getLogger("omniocr")
    before = (root.level, root.propagate)
    handler = configure(buf)
    try:
        yield buf
    finally:
        root.removeHandler(handler)
        root.setLevel(before[0])
        root.propagate = before[1]


def _records(buf: io.StringIO) -> list[dict]:  # type: ignore[type-arg]
    return [json.loads(line) for line in buf.getvalue().splitlines() if line.strip()]


def test_formatter_keeps_only_allowlisted_machine_values(captured: io.StringIO) -> None:
    log = logging.getLogger("omniocr.test")
    event(log, "probe", job_id="job_1", code="甲方：某某公司 合同金额", ocr_text="secret text", duration_ms=5)
    event(log, "probe2", code="sk-" + "a" * 40)
    log.info("合同编号 %s", "HT-2024-0001")
    try:
        raise ValueError("payload with 合同 text")
    except ValueError:
        log.exception("boom %s", "HT-2024-0001")
    a, b, plain, exc = _records(captured)
    assert a["job_id"] == "job_1" and a["duration_ms"] == 5 and a["code"] == "[DROPPED]"
    assert "ocr_text" not in a
    assert b["code"] == "[REDACTED]"
    assert plain["event"] == "unstructured" and "HT-2024" not in json.dumps(plain)
    assert exc["exc_type"] == "ValueError" and "合同" not in json.dumps(exc, ensure_ascii=False)
    assert isinstance(JsonFormatter(), logging.Formatter)


def test_job_run_logs_stages_and_requests_without_content(app, captured: io.StringIO) -> None:  # type: ignore[no-untyped-def]
    doc = generate(21)
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        app.register(doc)
        r = c.post(
            "/api/v1/jobs",
            headers=h | {"Idempotency-Key": "obs"},
            files={"file": ("c.pdf", doc.pdf, "application/pdf")},
        )
        job_id = r.json()["job_id"]
        app.ctx.runner().run_until_idle()
        assert c.get(f"/api/v1/jobs/{job_id}/result", headers=h).status_code == 200
    recs = _records(captured)
    stages = [x for x in recs if x["event"] == "stage_finished" and x.get("job_id") == job_id]
    assert {x["stage"] for x in stages} >= {"inspect", "render", "recognize", "finalize"}
    assert all(isinstance(x["duration_ms"], int) and x["attempt"] >= 1 for x in stages)
    http = [x for x in recs if x["event"] == "http_request"]
    routes = {x["route"] for x in http}
    assert "/api/v1/jobs" in routes and "/api/v1/jobs/{job_id}/result" in routes
    assert all(x["request_id"].startswith("req_") for x in http)
    blob = json.dumps(recs, ensure_ascii=False)
    assert app.a.api_key not in blob
    for value in doc.ground_truth["fields"].values():
        assert value not in blob


def test_metrics_are_tenant_scoped_and_permissioned(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(22), "m1")
    app.ctx.runner().run_until_idle()
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap("tenant-obs").api_key)
    viewer = ids.create_api_key(admin, ids.create_principal(admin, "obs-viewer", {"viewer"}))
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        mine = c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {app.a.api_key}"})
        other = c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {app.b.api_key}"})
        assert c.get("/api/v1/metrics", headers={"Authorization": f"Bearer {viewer}"}).status_code == 403
    assert mine.status_code == 200, mine.text
    body = mine.json()
    assert body["jobs"]["finished"] >= 1 and body["queue"]["capacity"] > 0
    runs = [x for x in body["series"] if x["name"] == "stage_runs"]
    assert runs and all("tenant" not in x["labels"] for x in runs)
    assert any(x["name"] == "rendered_pixels" and x["sum"] > 0 for x in body["series"])
    assert "cer" not in json.dumps(body).lower()
    assert other.status_code == 200
    assert other.json()["jobs"]["finished"] == 0 and other.json()["series"] == []
    assert res.job_id not in json.dumps(other.json())


def test_error_rate_and_queue_alerts_follow_policy(app) -> None:  # type: ignore[no-untyped-def]
    ks = KillSwitches(app.ctx.db)
    sid = ks.engage("engine", "FIXTURE", "incident", "ops")
    app.submit(generate(23), "e1")
    app.ctx.runner().run_until_idle()
    ks.release(sid, "ops")
    app.submit(generate(24), "e2")  # left queued
    with app.ctx.db.tenant_session(app.a.scope) as s:
        strict = tenant_metrics(s, app.a.scope.tenant_id, 1, {"E09": "open"}, AlertPolicy(min_samples=1))
        default = tenant_metrics(s, app.a.scope.tenant_id, 100, {}, AlertPolicy())
    kinds = {a["alert"] for a in strict["alerts"]}
    assert kinds == {"job_error_rate", "queue_watermark", "circuit_open"}
    assert strict["errors"] == {"ALL_ENGINES_REJECTED": 1}
    # One failure is not a signal: the default policy needs 20 finished jobs before alerting.
    assert default["alerts"] == [] and default["jobs"]["error_rate"] == 1.0


def test_full_registry_evicts_stale_series_not_new_tenants() -> None:
    reg = Registry(max_series=3)
    for t in ("t1", "t2", "t3"):
        reg.observe("stage_runs", 1.0, tenant=t)
    reg.observe("stage_runs", 1.0, tenant="t1")
    reg.observe("stage_runs", 2.0, tenant="t4")
    assert reg.evicted == 1
    assert reg.snapshot("t2") == []
    assert reg.snapshot("t4") == [{"name": "stage_runs", "labels": {}, "count": 1, "sum": 2.0}]
    assert reg.snapshot("t1")[0]["count"] == 2
