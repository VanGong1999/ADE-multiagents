"""FR-38.2 through the normal runner: a page lost to a transient engine failure gets one appended successor
revision; earlier nodes and their recorded results never change, downstream nodes wait for it, and a
failed successor leaves the page explicitly missing instead of failing the job."""

from __future__ import annotations

import time
from copy import copy
from pathlib import Path

import pytest
from sqlalchemy import select
from tests.conftest import _make_app

from omniocr.agent_runtime.planner import PlanRevision
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineError, EngineErrorCode, PageInput
from omniocr.engines.fixture import FixtureFaults
from omniocr.observability.trace import build_trace
from omniocr.storage.models import Job, JobEvent, PlanRevisionRow, WorkItem

pytestmark = pytest.mark.integration


class _PageFault:
    """Wraps the fixture provider: page ``page`` fails with ``code`` for the first ``times`` calls."""

    def __init__(self, inner, page: int, code: EngineErrorCode, times: int) -> None:  # type: ignore[no-untyped-def]
        self.inner, self.page, self.code, self.left = inner, page, code, times
        self.engine_id = inner.engine_id
        self.remote = False

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        return getattr(self.inner, name)

    def recognize(self, page: PageInput, timeout_s: float):  # type: ignore[no-untyped-def]
        if page.page_index == self.page and self.left > 0:
            self.left -= 1
            raise EngineError(self.code, "injected")
        return self.inner.recognize(page, timeout_s)


def _ctx(tmp_path: Path, faults: FixtureFaults | None = None):  # type: ignore[no-untyped-def]
    ctx = build_context(tmp_path / "var", faults=faults)
    return ctx, _make_app(ctx)


def _drain(ctx, app, job_id: str) -> Job:  # type: ignore[no-untyped-def]
    for _ in range(100):
        ctx.runner().run_until_idle()
        with ctx.db.tenant_session(app.a.scope) as s:
            job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
            s.expunge(job)
        if job.status not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not settle")


def _all(ctx, app, model, job_id):  # type: ignore[no-untyped-def]
    with ctx.db.tenant_session(app.a.scope) as s:
        rows = list(s.execute(select(model).where(model.job_id == job_id)).scalars())
        s.expunge_all()
        return rows


def test_transient_page_failure_appends_one_successor_and_recovers_the_page(app_any) -> None:
    ctx, app = app_any.ctx, app_any
    ctx.providers["FIXTURE"] = _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.UNAVAILABLE, 1)
    res = app.submit(generate(7, pages=2), "succ")
    job = _drain(ctx, app, res.job_id)
    assert job.status in ("succeeded", "review_required"), job.error_code

    plans = sorted(_all(ctx, app, PlanRevisionRow, res.job_id), key=lambda r: r.revision)
    assert [p.revision for p in plans] == [1, 2]
    p1, p2 = (PlanRevision.from_json(p.plan) for p in plans)
    assert all(PlanRevision.from_json(p.plan).digest == p.digest for p in plans)
    assert p2.parent_revision == 1 and p2.reason_code == "PAGE_UNRECOGNIZED_TRANSIENT"
    assert p2.nodes[: len(p1.nodes)] == p1.nodes  # earlier nodes are unchanged
    [succ] = p2.nodes[len(p1.nodes) :]
    assert succ.node_id == "recognize#r2:pages:1" and succ.depends_on == ("recognize",) and not succ.required
    assert job.plan_revision_id == plans[1].id

    items = _all(ctx, app, WorkItem, res.job_id)
    by_node = {}
    for it in items:
        by_node.setdefault(it.node_id, []).append(it)
    [base] = by_node["recognize"]
    assert base.status == "partial"
    assert base.result["engines"]["1"]["FIXTURE"]["status"] == "failed"  # the recorded result is kept
    [s_item] = by_node[succ.node_id]
    assert s_item.status == "succeeded" and s_item.payload["target_pages"] == [1]
    assert s_item.payload["plan_digest"] == p2.digest
    assert set(s_item.result["engines"]) == {"1"}
    with ctx.db.tenant_session(app.a.scope) as session:
        trace_nodes = build_trace(session, job, "summary")["nodes"]
    successor = next(n for n in trace_nodes if n["node_id"] == succ.node_id)
    assert successor["assignment"]["plan_revision"] == 2
    assert successor["assignment"]["successor_of"] == "recognize"
    assert not successor["assignment"]["required"]
    ids = [n["node_id"] for n in trace_nodes]
    assert ids.index("recognize") < ids.index(succ.node_id) < ids.index("reconcile")

    [rec] = by_node["reconcile"]
    assert rec.created_at <= s_item.updated_at <= rec.updated_at
    joins = {j["join_kind"]: j for j in rec.result["joins"]}
    assert joins["all_required"]["missing"] == []

    events = [
        e
        for e in sorted(_all(ctx, app, JobEvent, res.job_id), key=lambda e: e.seq)
        if e.kind.startswith("plan.")
    ]
    assert [e.kind for e in events] == ["plan.successor_appended"]
    assert events[0].payload["pages"] == [1]


def test_persistent_failure_settles_as_missing_without_failing_the_job(tmp_path) -> None:
    ctx, app = _ctx(tmp_path, FixtureFaults(fail_pages={1}))
    res = app.submit(generate(8, pages=2), "stuck")
    job = _drain(ctx, app, res.job_id)
    assert job.status == "partial"
    plans = _all(ctx, app, PlanRevisionRow, res.job_id)
    assert sorted(p.revision for p in plans) == [1, 2]  # no successor of a successor
    items = _all(ctx, app, WorkItem, res.job_id)
    succ = [it for it in items if it.node_id.startswith("recognize#")]
    assert len(succ) == 1 and succ[0].status == "failed" and succ[0].attempt == 1
    rec = next(it for it in items if it.node_id == "reconcile")
    joins = {j["join_kind"]: j for j in rec.result["joins"]}
    assert joins["all_required"]["missing"] == ["physical_page:1"]
    kinds = [e.kind for e in sorted(_all(ctx, app, JobEvent, res.job_id), key=lambda e: e.seq)]
    assert "node.optional_failed" in kinds and "job.failed" not in kinds


def test_non_transient_failure_is_not_replanned(tmp_path) -> None:
    ctx, app = _ctx(tmp_path)
    ctx.providers["FIXTURE"] = _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.MALFORMED, 9)
    res = app.submit(generate(9, pages=2), "bad")
    job = _drain(ctx, app, res.job_id)
    assert job.status == "partial"
    assert [p.revision for p in _all(ctx, app, PlanRevisionRow, res.job_id)] == [1]
    assert not any(it.node_id.startswith("recognize#") for it in _all(ctx, app, WorkItem, res.job_id))


@pytest.mark.parametrize("permanent", [EngineErrorCode.MALFORMED, EngineErrorCode.TIMEOUT])
def test_retry_selects_only_transient_engine_and_preserves_page_cost(tmp_path, permanent):
    from omniocr.agent_runtime.broker import Broker, ToolRequest
    from omniocr.storage.models import Invocation

    ctx = build_context(tmp_path / "var", profile="cpu")
    app = _make_app(ctx)
    fixture = ctx.providers["FIXTURE"]
    ctx.providers["FIXTURE"] = _PageFault(fixture, 1, EngineErrorCode.UNAVAILABLE, 1)
    second = copy(fixture)
    second.engine_id = "E09"
    other = _PageFault(second, 1, permanent, 2)
    other.remote = permanent == EngineErrorCode.TIMEOUT
    ctx.providers["E09"] = other
    res = app.submit(
        generate(640, pages=3),
        "mixed",
        options={"engines": ["E09", "FIXTURE"], "mode": "accurate", "native_text": "off", "repair": "off"},
    )
    job = _drain(ctx, app, res.job_id)
    assert job.status == "partial"  # the other engine remains explicitly failed
    [retry] = [i for i in _all(ctx, app, WorkItem, job.id) if i.node_id.startswith("recognize#")]
    attempts = [i for i in _all(ctx, app, Invocation, job.id) if i.node_id == retry.node_id]
    assert [i.provider for i in attempts] == ["FIXTURE"]
    assert other.left == 1
    assert retry.result["routes"]["1"]["calls_before"] == 2
    assert retry.result["routes"]["1"]["calls_after"] == 3
    [row] = [p for p in _all(ctx, app, PlanRevisionRow, job.id) if p.revision == 2]
    plan = PlanRevision.from_json(row.plan)
    assert plan.node(retry.node_id).budget_units == 5
    with ctx.db.tenant_session(app.a.scope) as s:
        for page, engine in [(0, "FIXTURE"), (1, "E09"), (2, "FIXTURE")]:
            decision = Broker(plan).decide(
                s,
                job,
                ToolRequest(
                    retry.node_id,
                    "ocr.recognize",
                    {"page": page, "engine": engine},
                    "coordinator",
                    "extra",
                    tenant_id=job.tenant_id,
                    authorization_epoch=job.authorization_epoch,
                ),
            )
            assert not decision.allowed and decision.reason == "target_out_of_scope"
        trace = build_trace(s, job, "summary")
    [record] = [n["retry"] for n in trace["nodes"] if n.get("retry")]
    assert record["targets"] == [
        {"page_index": 1, "engine": "FIXTURE", "reason": "ENGINE_UNAVAILABLE", "outcome": "recovered"}
    ]
    assert record["dispatches"] == 1 and record["reserved_units"] == 5


def test_successor_fails_closed_if_target_payload_changes(tmp_path):
    from omniocr.storage.models import Invocation

    ctx, app = _ctx(tmp_path)
    ctx.providers["FIXTURE"] = _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.UNAVAILABLE, 1)
    job_id = app.submit(generate(641, pages=3), "scope").job_id
    runner = ctx.runner()
    for _ in range(8):
        assert runner.run_once()
        with ctx.db.tenant_session(app.a.scope) as s:
            item = s.scalar(
                select(WorkItem).where(WorkItem.job_id == job_id, WorkItem.node_id.like("recognize#%"))
            )
            if item:
                item.payload = {**item.payload, "target_pages": [0, 1]}
                break
    else:
        pytest.fail("missing retry")
    job = _drain(ctx, app, job_id)
    assert job.status == "partial"
    assert not [i for i in _all(ctx, app, Invocation, job.id) if i.node_id.startswith("recognize#")]
    [retry] = [i for i in _all(ctx, app, WorkItem, job.id) if i.node_id.startswith("recognize#")]
    assert retry.error_code == "INVALID_HANDOFF"


def test_retry_budget_cannot_starve_required_stages(app_any):
    ctx, app = app_any.ctx, app_any
    ctx.providers["FIXTURE"] = _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.UNAVAILABLE, 1)
    jid = app.submit(generate(642, pages=2), "limited").job_id
    with ctx.db.tenant_session(app.a.scope) as s:
        s.get(Job, jid).budget_units = 21  # inspect 1 + render 4 + OCR 10 + mandatory stages 6
    job = _drain(ctx, app, jid)
    assert job.status == "partial", job.error_code
    assert not [i for i in _all(ctx, app, WorkItem, jid) if i.node_id.startswith("recognize#")]
    [event] = [e for e in _all(ctx, app, JobEvent, jid) if e.kind == "plan.successor_refused"]
    assert event.payload == {"reason": "insufficient_retry_budget", "pages": [1]}


def test_retry_timeout_blocks_follow_up_region_calls(tmp_path, monkeypatch):
    from omniocr.pipeline import runner
    from omniocr.repair import gaps
    from omniocr.storage.models import Invocation

    ctx, app = _ctx(tmp_path)
    engine = _PageFault(
        _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.TIMEOUT, 1), 1, EngineErrorCode.UNAVAILABLE, 1
    )
    engine.remote = True
    ctx.providers["FIXTURE"] = engine
    diag = runner.Diagnosis("miss", "missing_region", 1, (50, 50, 200, 200), [], {}, "high")
    monkeypatch.setattr(runner, "diagnose", lambda *args, **kwargs: [diag])
    monkeypatch.setattr(
        gaps,
        "cascade",
        lambda *args: [runner.RepairAction("roi_recognize", "miss", {"engine": "FIXTURE"}, 3, "test")],
    )
    reasons = []
    original = runner._repair_record

    def capture(d, act, status, reason):
        reasons.append(reason)
        return original(d, act, status, reason)

    monkeypatch.setattr(runner, "_repair_record", capture)
    jid = app.submit(
        generate(643, pages=2), "timeout", options={"mode": "accurate", "native_text": "off"}
    ).job_id
    job = _drain(ctx, app, jid)
    assert job.status == "partial", job.error_code
    calls = _all(ctx, app, Invocation, jid)
    assert any(c.node_id.startswith("recognize#") and c.state == "unknown_delivery" for c in calls)
    assert reasons == ["unknown_delivery_pending"]
    assert not [c for c in calls if c.node_id == "repair"]


@pytest.mark.parametrize("changed", ["engine", "page", "wave", "calls"])
def test_join_rejects_changed_retry_result(tmp_path, changed):
    import copy

    ctx, app = _ctx(tmp_path)
    ctx.providers["FIXTURE"] = _PageFault(ctx.providers["FIXTURE"], 1, EngineErrorCode.UNAVAILABLE, 1)
    jid = app.submit(generate(645, pages=2), "result-scope").job_id
    runner = ctx.runner()
    for _ in range(100):
        if not runner.run_once():
            time.sleep(0.05)
            continue
        with ctx.db.tenant_session(app.a.scope) as s:
            retry = s.scalar(
                select(WorkItem).where(WorkItem.job_id == jid, WorkItem.node_id.like("recognize#%"))
            )
            if retry and retry.status == "succeeded":
                result = copy.deepcopy(retry.result)
                if changed == "engine":
                    result["engines"]["1"]["FIXTURE"]["engine"] = "E09"
                elif changed == "page":
                    result["routes"]["1"]["page_index"] = 0
                elif changed == "wave":
                    result["routes"]["1"]["waves"] = [["E09"]]
                else:
                    result["routes"]["1"]["calls_after"] = 0
                retry.result = result
                break
    else:
        pytest.fail("missing successful retry")
    job = _drain(ctx, app, jid)
    assert job.status == "failed" and job.error_code == "INVALID_HANDOFF"
