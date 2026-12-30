"""FR-28.3 / FR-38.2 / FR-38.4: durable intent per invocation, reuse of finished work after a crash, and
no blind resend of an uncertain remote delivery."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import TenantScope
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
from omniocr.pipeline.invocations import InvocationLedger, request_fingerprint, work_key
from omniocr.pipeline.queue import WorkQueue, now
from omniocr.storage.cache import ScopedCache
from omniocr.storage.models import BudgetEntry, Invocation, Job, RevisionRow, WorkItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


class _Crash(BaseException):
    """Simulated worker process death: not an Exception, so nothing in the runner handles it."""


class _Wrapped:
    def __init__(
        self,
        inner: Any,
        *,
        crash_on: set[int] | None = None,
        remote: bool = False,
        timeout_on: set[int] | None = None,
    ) -> None:
        self.inner = inner
        self.engine_id = inner.engine_id
        self.remote = remote
        self.crash_on = set(crash_on or ())
        self.timeout_on = set(timeout_on or ())
        self.calls: list[int] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        self.calls.append(page.page_index)
        if page.page_index in self.crash_on:
            self.crash_on.discard(page.page_index)
            raise _Crash()
        if page.page_index in self.timeout_on:
            raise EngineError(EngineErrorCode.TIMEOUT, "simulated timeout after send")
        return self.inner.recognize(page, timeout_s)  # type: ignore[no-any-return]


def _restart_after_crash(app) -> None:  # type: ignore[no-untyped-def]
    """Expire the dead worker's lease, let the watchdog schedule a retry, and drop in-memory caches."""
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.status == "running")
            .values(lease_expires_at=now() - timedelta(seconds=1))
        )
    assert WorkQueue(app.ctx.db, "dog").watchdog() == 1
    with app.ctx.db.tenant_session(app.a.scope) as s:  # skip the retry backoff
        s.execute(update(WorkItem).where(WorkItem.status == "ready").values(available_at=now()))
    app.ctx.ocr_cache = ScopedCache()


def _rows(app, job_id: str) -> list[Invocation]:  # type: ignore[no-untyped-def]
    return InvocationLedger(app.ctx.db).rows(app.a.scope, job_id)


def test_crash_mid_recognition_reuses_finished_pages_and_commits_once(app) -> None:  # type: ignore[no-untyped-def]
    wrapped = _Wrapped(app.ctx.providers["FIXTURE"], crash_on={1})
    app.ctx.providers["FIXTURE"] = wrapped
    res = app.submit(generate(5, pages=2), "k")
    with pytest.raises(_Crash):
        app.ctx.runner().run_until_idle()
    assert wrapped.calls == [0, 1]
    _restart_after_crash(app)
    app.ctx.runner().run_until_idle()
    assert wrapped.calls == [0, 1, 1]  # page 0 was not recognised again

    rows = _rows(app, res.job_id)
    by_attempt = {(r.attempt, r.state) for r in rows}
    assert (1, "succeeded") in by_attempt and (2, "reused") in by_attempt
    assert (1, "abandoned") in by_attempt  # local work left open by the crash may run again
    assert (2, "succeeded") in by_attempt
    p0 = [r for r in rows if r.attempt == 2 and r.state == "reused"]
    assert len(p0) == 1 and p0[0].result_artifact_id is not None
    first = next(r for r in rows if r.attempt == 1 and r.state == "succeeded")
    assert p0[0].work_key == first.work_key and p0[0].result_artifact_id == first.result_artifact_id
    assert all(r.wire_digest for r in rows if r.state == "succeeded")

    rec = _result(app, res.job_id, "recognize")
    assert rec["engines"]["0"]["FIXTURE"]["reused_invocation"] == first.id
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "succeeded"
        assert (
            len(s.execute(select(RevisionRow).where(RevisionRow.document_id == job.document_id)).all()) == 1
        )


def test_crashed_and_clean_runs_produce_the_same_text(tmp_path) -> None:  # type: ignore[no-untyped-def]
    def run(crash: bool) -> list[str]:
        ctx = build_context(tmp_path / ("c" if crash else "n"))
        app = _make_app(ctx)
        app.ctx.providers["FIXTURE"] = _Wrapped(ctx.providers["FIXTURE"], crash_on={1} if crash else None)
        res = app.submit(generate(5, pages=2), "k")
        if crash:
            with pytest.raises(_Crash):
                ctx.runner().run_until_idle()
            _restart_after_crash(app)
        ctx.runner().run_until_idle()
        draft = _result(app, res.job_id, "reconcile")
        with ctx.db.tenant_session(app.a.scope) as s:
            _, blob = ctx.store.read(Repo(s, app.a.scope), draft["draft_ir_artifact_id"], include_hidden=True)
        ir = json.loads(blob)
        return [a["text"] for p in ir["pages"] for a in p["atoms"] if a["kind"] == "line"]

    assert run(True) == run(False)


def test_remote_timeout_is_unknown_delivery_charged_and_never_resent(app) -> None:  # type: ignore[no-untyped-def]
    wrapped = _Wrapped(app.ctx.providers["FIXTURE"], remote=True, timeout_on={0})
    app.ctx.providers["FIXTURE"] = wrapped
    res = app.submit(generate(5, pages=2), "k")
    app.ctx.runner().run_until_idle()
    assert wrapped.calls.count(0) == 1, wrapped.calls
    rows = _rows(app, res.job_id)
    unknown = [r for r in rows if r.state == "unknown_delivery"]
    assert len(unknown) == 1 and unknown[0].billable_units == 1 and unknown[0].delivery == "remote"
    rec = _result(app, res.job_id, "recognize")
    assert rec["engines"]["0"]["FIXTURE"]["error"] == "UNKNOWN_DELIVERY"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "partial"
        refs = {b.ref for b in s.execute(select(BudgetEntry).where(BudgetEntry.job_id == job.id)).scalars()}
        assert any(":ocr:0:FIXTURE" in r for r in refs)


def test_remote_crash_after_send_blocks_the_retry(app) -> None:  # type: ignore[no-untyped-def]
    wrapped = _Wrapped(app.ctx.providers["FIXTURE"], remote=True, crash_on={1})
    app.ctx.providers["FIXTURE"] = wrapped
    res = app.submit(generate(5, pages=2), "k")
    with pytest.raises(_Crash):
        app.ctx.runner().run_until_idle()
    _restart_after_crash(app)
    app.ctx.runner().run_until_idle()
    assert wrapped.calls == [0, 1]  # neither page was sent twice
    states = {(r.attempt, r.state) for r in _rows(app, res.job_id)}
    assert (1, "unknown_delivery") in states and (2, "blocked") in states and (2, "reused") in states
    assert _result(app, res.job_id, "recognize")["engines"]["1"]["FIXTURE"]["error"] == "UNKNOWN_DELIVERY"


def test_work_key_spans_attempts_and_changes_with_input() -> None:
    a = TenantScope("t", "w", "p", frozenset())
    b = TenantScope("t2", "w", "p", frozenset())
    k = work_key(a, "job", "recognize", "page:0:E", "sha1")
    assert k == work_key(a, "job", "recognize", "page:0:E", "sha1")
    assert (
        len(
            {
                k,
                work_key(a, "job", "recognize", "page:0:E", "sha2"),
                work_key(b, "job", "recognize", "page:0:E", "sha1"),
                work_key(a, "job", "recognize", "page:1:E", "sha1"),
            }
        )
        == 4
    )
    assert request_fingerprint("t", "E", "1", {"x": 1}) != request_fingerprint("t", "E", "2", {"x": 1})


def test_ledger_guards_single_send_and_reuses_same_attempt(app_any, synth):
    from omniocr.pipeline.queue import LateResult

    app = app_any
    job = app.submit(synth, "guard")
    lease = WorkQueue(app.ctx.db, "worker").claim()
    assert lease and lease.job_id == job.job_id
    ledger = InvocationLedger(app.ctx.db)

    def start(fp="x"):
        return ledger.begin(
            lease, key="one", request_fp=fp, tool="ocr.recognize", provider="FIXTURE", delivery="remote"
        )

    intent = start()
    assert start().blocked == "INVOCATION_IN_PROGRESS"
    assert start("y").blocked == "INVOCATION_MISMATCH"
    ledger.sent(lease, intent.invocation_id, "a" * 64, ["p1"])
    assert start().blocked == "INVOCATION_IN_PROGRESS"
    with pytest.raises(LateResult):
        ledger.sent(lease, intent.invocation_id, "b" * 64, ["p2"])
    ledger.succeeded(lease, intent.invocation_id, "result", 1)
    again = start()
    assert (again.reused_from, again.reuse_artifact_id) == (intent.invocation_id, "result")
    with pytest.raises(LateResult):
        ledger.failed(lease, intent.invocation_id, "late", 0)
    (row,) = _rows(app, job.job_id)
    assert (row.state, row.materialized, row.wire_digest, row.billable_units) == (
        "succeeded",
        ["p1"],
        "a" * 64,
        1,
    )


@pytest.mark.parametrize("cause", ["cancel", "expiry"])
def test_late_result_cannot_resurrect_or_replace_delivery(app_any, synth, cause):
    from dataclasses import replace

    from omniocr.pipeline.queue import LateResult, cancel_job

    app = app_any
    job = app.submit(synth, "fence-ledger")
    queue = WorkQueue(app.ctx.db, "worker")
    lease = queue.claim()
    assert lease and lease.job_id == job.job_id
    ledger = InvocationLedger(app.ctx.db)
    for kind in ["remote", "local"]:
        inv = ledger.begin(
            lease, key=kind, request_fp="x", tool="ocr.recognize", provider="FIXTURE", delivery=kind
        )
        ledger.sent(lease, inv.invocation_id, "a" * 64, ["p1"])
    wrong = replace(lease, scope=replace(lease.scope, workspace_id="different"))
    with pytest.raises(LateResult):
        ledger.succeeded(wrong, inv.invocation_id, "fake", 1)
    if cause == "cancel":
        cancel_job(app.ctx.db, app.a.scope, job.job_id)
    else:
        with app.ctx.db.tenant_session(app.a.scope) as s:
            s.execute(
                update(WorkItem)
                .where(WorkItem.id == lease.item_id)
                .values(lease_expires_at=now() - timedelta(seconds=1))
            )
        assert queue.watchdog() == 1
    for row in _rows(app, job.job_id):
        with pytest.raises(LateResult):
            ledger.succeeded(lease, row.id, "fake", 1)
    assert {(r.delivery, r.state, r.result_artifact_id) for r in _rows(app, job.job_id)} == {
        ("remote", "unknown_delivery", None),
        ("local", "abandoned", None),
    }


def test_cache_hit_shows_material_read_but_no_new_provider_send(app, synth):
    from omniocr.agent_runtime.assembly import receipt_from_invocation

    app.submit(synth, "first")
    app.ctx.runner().run_until_idle()
    second = app.submit(synth, "cached")
    app.ctx.runner().run_until_idle()
    rows = [r for r in _rows(app, second.job_id) if r.tool == "ocr.recognize"]
    assert rows
    for row in rows:
        assert row.state == "succeeded" and row.delivery == "cache" and not row.wire_digest
        assert row.billable_units == 0 and row.materialized and row.result_artifact_id
        assert receipt_from_invocation(row).state == "cache_hit"
    from omniocr.observability.replay import trace_replay

    report = trace_replay(app.ctx, app.a.scope, second.job_id)
    assert report["rasters_cached"] == len(rows) and not report["raster_mismatch"]


def test_cancelled_wave_does_not_mark_unsent_work_delivered(app, synth, monkeypatch):
    from omniocr.pipeline import runner
    from omniocr.pipeline.queue import cancel_job

    wrapped = _Wrapped(app.ctx.providers["FIXTURE"], remote=True)
    app.ctx.providers["FIXTURE"] = wrapped
    job = app.submit(synth, "wave-before-send")
    dispatch = runner._dispatch_wave

    def stop(calls, timeout):
        assert calls
        cancel_job(app.ctx.db, app.a.scope, job.job_id)
        dispatch(calls, timeout)

    monkeypatch.setattr(runner, "_dispatch_wave", stop)
    app.ctx.runner().run_until_idle()
    assert wrapped.calls == []
    (inv,) = _rows(app, job.job_id)
    assert (inv.state, inv.wire_digest, inv.billable_units) == ("abandoned", None, 0)
