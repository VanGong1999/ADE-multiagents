"""Pinned fan-out is local, bounded and observed independently of completion order."""

from threading import Barrier, Event

import pytest
from tests.integration.test_invocation_ledger import _Crash, _restart_after_crash
from tests.integration.test_successor_plans import _all, _drain

from omniocr.data_factory.synth import generate
from omniocr.intake.service import OptionsRejected
from omniocr.observability.trace import build_trace
from omniocr.pipeline.queue import _ledger
from omniocr.storage.models import CandidateRow, Invocation, Job, PlanRevisionRow, RevisionRow

pytestmark = pytest.mark.integration
OPTS = {
    "page_parallelism": 2,
    "native_text": "off",
    "repair": "off",
    "schema": {"template": "purchase_contract"},
}


def test_concurrent_pair_returning_out_of_order_and_odd_tail(app, monkeypatch):
    ctx = app.ctx
    provider = ctx.providers["FIXTURE"]
    original = provider.recognize
    barrier = Barrier(2, timeout=5)
    second = Event()
    finished = []

    def read(page, timeout_s):
        if page.page_index < 2:
            barrier.wait()
        value = original(page, timeout_s)
        if not page.page_index:
            assert second.wait(5)
        finished.append(page.page_index)
        if page.page_index == 1:
            second.set()
        return value

    monkeypatch.setattr(provider, "recognize", read)
    jid = app.submit(generate(81117, pages=3), "odd-pair", options=OPTS).job_id
    job = _drain(ctx, app, jid)
    assert job.status == "succeeded", job.error_code
    assert finished == [1, 0, 2]
    assert _all(ctx, app, PlanRevisionRow, jid)[0].plan["pattern"] == "fan_out_join"
    [rev] = _all(ctx, app, RevisionRow, jid)
    assert [p["page_index"] for p in rev.ir["document"]["pages"]] == [0, 1, 2]
    with ctx.db.tenant_session(app.a.scope) as s:
        trace = build_trace(s, s.get(Job, jid), "summary")
        assert all("settle" in b or "release" in b for b in _ledger(s, jid).values())
    [routes] = [n["page_routes"] for n in trace["nodes"] if n.get("page_routes")]
    assert {r["page_index"]: r.get("peer_page") for r in routes} == {0: 1, 1: 0, 2: None}
    sends = [i for i in _all(ctx, app, Invocation, jid) if i.wire_digest]
    assert [i.tool for i in sends].count("ocr.recognize") == 3
    assert [i.tool for i in sends].count("extract.fields") == 1


def test_pair_failure_saves_peer_and_does_not_misreport_a_cached_pair(app, monkeypatch):
    ctx = app.ctx
    provider = ctx.providers["FIXTURE"]
    original = provider.recognize
    calls = []

    def read(page, timeout_s):
        calls.append(page.page_index)
        if page.page_index == 0 and calls.count(0) == 1:
            raise _Crash()
        return original(page, timeout_s)

    monkeypatch.setattr(provider, "recognize", read)
    jid = app.submit(generate(81118, pages=2), "lost-pair", options=OPTS).job_id
    with pytest.raises(_Crash):
        ctx.runner().run_until_idle()
    _restart_after_crash(app)
    job = _drain(ctx, app, jid)
    assert job.status == "succeeded"
    assert sorted(calls) == [0, 0, 1]
    assert {c.page_index for c in _all(ctx, app, CandidateRow, jid)} == {0, 1}
    with ctx.db.tenant_session(app.a.scope) as s:
        trace = build_trace(s, s.get(Job, jid), "summary")
        assert not any("peer_page" in p for n in trace["nodes"] for p in n.get("page_routes", []))


def test_revoke_after_second_page_is_prepared_before_either_send(app, monkeypatch):
    ctx = app.ctx
    runner = ctx.runner()
    original = runner._ocr_prepare

    def prepare(lease, p, *args):
        call = original(lease, p, *args)
        if p["index"] == 1:
            with ctx.db.tenant_session(app.a.scope) as s:
                s.get(Job, lease.job_id).authorization_epoch += 1
        return call

    monkeypatch.setattr(runner, "_ocr_prepare", prepare)
    jid = app.submit(generate(81119, pages=2), "pair-revoke", options=OPTS).job_id
    runner.run_until_idle()
    with ctx.db.tenant_session(app.a.scope) as s:
        assert s.get(Job, jid).error_code == "POLICY_DENIED"
    rows = _all(ctx, app, Invocation, jid)
    assert len(rows) == 2 and not any(i.wire_digest for i in rows)
    assert not _all(ctx, app, RevisionRow, jid)


def test_page_pair_opt_in_never_expands_service_concurrency(app):
    intake = app.ctx.intake
    assert not any(intake.supports_page_pairs(e) for e in ("E01", "E02", "E03"))
    for width in (0, True, "2", 2.0, 3):
        with pytest.raises(OptionsRejected):
            intake.normalize_options({"page_parallelism": width})
    assert "page_parallelism" not in intake.normalize_options({})
