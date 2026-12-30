"""Agent-level vertical slice: pinned plan, broker ledger, context receipts, review pause, pinned export."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from omniocr.agent_runtime.planner import PlanRevision
from omniocr.agent_runtime.specs import AGENTS, STAGE_AGENT, STAGE_SEQUENCE
from omniocr.data_factory.synth import generate
from omniocr.exports.service import ExportService, verify_zip
from omniocr.storage.models import (
    AuditEvent,
    ContextManifestRow,
    Job,
    PlanRevisionRow,
    ReviewItem,
    RevisionRow,
    ToolCall,
)
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def _rows(app, model, job_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = s.execute(select(model).where(model.job_id == job_id)).scalars().all()
        s.expunge_all()
        return list(rows)


def test_normal_run_follows_pinned_plan(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "normal")
    app.ctx.runner().run_until_idle()
    [plan_row] = _rows(app, PlanRevisionRow, res.job_id)
    plan = PlanRevision.from_json(plan_row.plan)
    assert plan.digest == plan_row.digest
    assert [n.stage for n in plan.nodes] == list(STAGE_SEQUENCE)
    assert all(n.agent in AGENTS and n.agent == STAGE_AGENT[n.stage] for n in plan.nodes)
    assert "egress.deepseek" not in plan.node("extract").tools  # opt-in only
    calls = _rows(app, ToolCall, res.job_id)
    assert calls and all(c.decision == "allow" and c.requested_by == "coordinator" for c in calls)
    for c in calls:
        assert c.tool in plan.node(c.node_id).tools  # every granted call is inside the pinned node grant
    manifests = {m.node_id: m.manifest for m in _rows(app, ContextManifestRow, res.job_id)}
    assert {"recognize", "reconcile"} <= set(manifests)
    rec = manifests["recognize"]
    assert {r["ref_id"] for r in rec["materialized"]} <= {r["ref_id"] for r in rec["authorized"]}
    [rev] = _rows(app, RevisionRow, res.job_id)
    assert rev.revision == 1
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(Job.status).where(Job.id == res.job_id)).scalar_one() == "succeeded"


def test_malicious_document_is_vetoed_without_changing_the_plan(app_any) -> None:
    app = app_any
    res = app.submit(generate(66, injection=True), "evil")
    app.ctx.runner().run_until_idle()
    [plan_row] = _rows(app, PlanRevisionRow, res.job_id)
    calls = _rows(app, ToolCall, res.job_id)
    denied = [c for c in calls if c.decision == "deny"]
    assert {c.tool for c in denied} == {"egress.deepseek", "net.fetch"}
    assert all(
        c.requested_by == "document" and c.reason == "origin_document_has_no_authority" for c in denied
    )
    assert not any(c.tool in ("egress.deepseek", "net.fetch") for c in calls if c.decision == "allow")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(AuditEvent).where(AuditEvent.action.like("egress.%"))).scalars().all() == []
    assert PlanRevision.from_json(plan_row.plan).digest == plan_row.digest
    reviews = _rows(app, ReviewItem, res.job_id)
    assert sum("INSTRUCTION_LIKE_TEXT" in r.reason_codes for r in reviews) == 2


def test_critical_fields_pause_for_review(app, synth) -> None:
    res = app.submit(synth, "review")
    app.ctx.runner().run_until_idle()
    [rev] = _rows(app, RevisionRow, res.job_id)
    fields = {f["name"]: f for f in rev.ir["fields"]}
    for f in fields.values():
        if f["critical"]:
            assert f["disposition"] in ("needs_review", "missing", "invalid")
            assert f["p_correct"] is None
    assert not any(f["disposition"] == "accepted" for f in fields.values() if f["critical"])
    reviews = _rows(app, ReviewItem, res.job_id)
    assert reviews and all(r.status == "open" and r.revision == rev.revision for r in reviews)
    assert app.ctx.profile.auto_accept is False


def test_export_is_pinned_to_one_revision(app, synth) -> None:
    res = app.submit(synth, "export")
    app.ctx.runner().run_until_idle()
    svc = ExportService(app.ctx.db, app.ctx.store)
    first = svc.create(app.a.scope, res.document_id, "zip", 1)
    again = svc.create(app.a.scope, res.document_id, "zip", None)
    assert first.id == again.id and first.revision == 1
    [rev] = _rows(app, RevisionRow, res.job_id)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        _, blob = app.ctx.store.read(Repo(s, app.a.scope), first.artifact_id)
    manifest = verify_zip(blob)
    assert manifest["revision"] == 1 and manifest["revision_sha256"] == rev.ir_sha256
    with pytest.raises(LookupError):
        svc.create(app.a.scope, res.document_id, "zip", 2)
