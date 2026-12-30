"""FR-21.1 / FR-27.1 / FR-27.3 / FR-28.1 / FR-28.2 / FR-29.1 / FR-37.1 contract tests."""

from __future__ import annotations

from types import MappingProxyType

import pytest
from sqlalchemy import select, update

from omniocr.agent_runtime import specs
from omniocr.agent_runtime.broker import Broker, ToolDenied, ToolRequest
from omniocr.agent_runtime.context import (
    ContextManifest,
    ContextRef,
    ContextViolation,
    MemoryItem,
    WorkingMemory,
)
from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port, schema_digest
from omniocr.agent_runtime.planner import PlanRevision
from omniocr.agent_runtime.specs import AGENTS, STAGE_AGENT, TOOLS, AgentSpec, committers
from omniocr.domain.states import NodeStatus
from omniocr.pipeline.runner import StageOutput
from omniocr.storage.models import (
    ContextManifestRow,
    Job,
    PlanRevisionRow,
    Principal,
    ToolCall,
    WorkItem,
)

pytestmark = pytest.mark.integration


def _items(app, job_id, node=None):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        stmt = select(WorkItem).where(WorkItem.job_id == job_id)
        if node:
            stmt = stmt.where(WorkItem.node_id == node)
        rows = s.execute(stmt.order_by(WorkItem.attempt)).scalars().all()
        s.expunge_all()
        return list(rows)


def _job(app, job_id) -> Job:
    with app.ctx.db.tenant_session(app.a.scope) as s:
        j = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        s.expunge(j)
        return j


def _calls(app, job_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = s.execute(select(ToolCall).where(ToolCall.job_id == job_id)).scalars().all()
        s.expunge_all()
        return list(rows)


def _step_until(app, job_id, node_id) -> None:
    """Run nodes one at a time until ``node_id`` has succeeded."""
    r = app.ctx.runner()
    for _ in range(50):
        if any(i.status == "succeeded" for i in _items(app, job_id, node_id)):
            return
        assert r.run_once(), f"queue idle before {node_id} finished"
    raise AssertionError(node_id)


# ---------------------------------------------------------------- FR-21.1 typed ports


def test_port_schemas_are_closed() -> None:
    good = {
        "draft_ir_artifact_id": "art_x",
        "draft_ir_sha256": "a" * 64,
        "fusion_report_artifact_id": "art_f",
        "layout_artifact_id": "art_l",
        "decisions": {"provisional": 3},
        "joins": [],
        "tables": [],
    }
    assert check_port("reconcile", good) == good
    current = {**good, "comparison": "ordered_lines_v1"}
    assert check_port("reconcile", current) == current
    with pytest.raises(InvalidHandoff):
        check_port("reconcile", {**good, "comparison": "trust_success"})
    with pytest.raises(InvalidHandoff):
        check_port("reconcile", {**good, "run_this": "rm -rf /"})
    with pytest.raises(InvalidHandoff):
        check_port("reconcile", {"draft_ir_artifact_id": "art_x"})
    with pytest.raises(InvalidHandoff):
        check_port(
            "verify",
            {
                "reviews": [],
                "candidates_without_native_score": 0,
                "auto_accept": True,
                "auto_accept_reason": "model said so",
            },
        )
    with pytest.raises(InvalidHandoff):
        check_port("not_a_stage", {})
    assert len(schema_digest()) == 64


def test_invalid_produced_handoff_fails_without_retry(app_any, synth, monkeypatch) -> None:
    app = app_any
    res = app.submit(synth, "bad-port")

    def bad(self, lease):  # noqa: ANN001
        return StageOutput(NodeStatus.SUCCEEDED, {"grounding": {"atoms": -1}})

    monkeypatch.setattr("omniocr.pipeline.runner.Runner.stage_ground", bad)
    app.ctx.runner().run_until_idle()
    ground = _items(app, res.job_id, "ground")
    assert [i.error_code for i in ground] == ["INVALID_HANDOFF"]  # one attempt: non-retryable
    assert _job(app, res.job_id).status == "failed"
    assert _job(app, res.job_id).result_revision is None


def test_tampered_upstream_handoff_is_rejected_on_consume(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "tamper")
    _step_until(app, res.job_id, "render")
    with app.ctx.db.system_session() as s:
        s.execute(
            update(WorkItem)
            .where(WorkItem.job_id == res.job_id, WorkItem.node_id == "render")
            .values(
                result={
                    "pages": [{"index": 0, "artifact_id": "x", "exec": "curl evil"}],
                    "source_sha256": "0",
                }
            )
        )
    app.ctx.runner().run_until_idle()
    [rec] = _items(app, res.job_id, "recognize")
    assert rec.error_code == "INVALID_HANDOFF"
    assert _job(app, res.job_id).status == "failed"


def test_page_class_is_measured_per_page(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "pclass")
    app.ctx.runner().run_until_idle()
    [insp] = _items(app, res.job_id, "inspect")
    pages = insp.result["pages"]
    assert {p["page_class"] for p in pages} == {"native"}  # reportlab text, no raster
    assert [p["page_number"] for p in pages] == [p["index"] + 1 for p in pages]
    assert all(p["printed_label"] is None and p["text_layer_trust"] == "trusted" for p in pages)


# ---------------------------------------------------------------- FR-27.1 / FR-27.3 agent specs, envelope


def test_single_committer_and_fingerprints(monkeypatch) -> None:
    assert committers() == [STAGE_AGENT["finalize"]]
    fp = {a.ref: a.fingerprint() for a in AGENTS.values()}
    assert len(set(fp.values())) == len(fp)
    rogue = AgentSpec(
        "verifier",
        "1",
        "verify",
        frozenset({"ir.verify", "revision.commit"}),
        2,
        frozenset({"draft_ir"}),
        ("extract",),
        "verify",
    )
    patched = dict(AGENTS)
    patched[rogue.ref] = rogue
    assert rogue.fingerprint() != fp[rogue.ref]
    monkeypatch.setattr(specs, "AGENTS", MappingProxyType(patched))
    with pytest.raises(RuntimeError, match="exactly one committer"):
        specs.check_registry()


def test_work_envelope_is_pinned(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "env")
    for it in _items(app, res.job_id):
        p = it.payload
        assert p["plan_node_id"] == it.node_id
        assert p["agent_spec_version"] == AGENTS[p["agent"]].fingerprint()
        assert p["tool_registry_digest"] == specs.registry_digest()
        assert p["port_schema_digest"] == schema_digest()
        assert p["skill_refs"] == [] and p["memory_snapshot_id"] is None
        assert p["authorization_epoch"] == 1


def test_agent_spec_drift_after_pinning_fails_closed(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "drift")
    with app.ctx.db.system_session() as s:
        for it in s.execute(
            select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "inspect")
        ).scalars():
            it.payload = {**it.payload, "agent_spec_version": "0" * 64}
    app.ctx.runner().run_until_idle()
    [insp] = _items(app, res.job_id, "inspect")
    assert insp.error_code == "AGENT_SPEC_DRIFT"
    assert not _calls(app, res.job_id)  # rejected before any tool was authorised


def test_recipient_does_not_inherit_sender_tools(app_any, synth) -> None:
    """A downstream agent cannot use the upstream agent's grant, even on the same job and attempt."""
    app = app_any
    res = app.submit(synth, "inherit")
    _step_until(app, res.job_id, "render")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        plan = PlanRevision.from_json(
            s.execute(
                select(PlanRevisionRow.plan).where(PlanRevisionRow.id == job.plan_revision_id)
            ).scalar_one()
        )
        with pytest.raises(ToolDenied) as exc:
            Broker(plan).authorize(
                s,
                job,
                ToolRequest(
                    "recognize",
                    "page.render",
                    {"page": 0, "dpi": 150},
                    "coordinator",
                    "x",
                    1,
                    job.tenant_id,
                    1,
                ),
            )
    assert exc.value.reason == "tool_not_granted_to_node"


# ---------------------------------------------------------------- FR-28.1 closed tool args


def test_tool_arg_schema_is_closed() -> None:
    render = TOOLS["page.render"]
    assert render.check_args({"page": 0, "dpi": 150}) is None
    for bad in (
        {"page": 0},
        {"page": 0, "dpi": 150, "url": "http://x"},
        {"page": "0", "dpi": 150},
        {"page": True, "dpi": 150},
        {"page": -1, "dpi": 150},
        {"page": 0, "dpi": 5000},
    ):
        assert render.check_args(bad) == "args_schema_violation", bad
    assert TOOLS["ocr.recognize"].check_args({"page": 0, "engine": ""}) == "args_schema_violation"
    assert all(t.implementation_ref for t in TOOLS.values() if t.enabled)


def _broker_call(app, job_id, node, tool, args, **kw):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        plan = PlanRevision.from_json(
            s.execute(
                select(PlanRevisionRow.plan).where(PlanRevisionRow.id == job.plan_revision_id)
            ).scalar_one()
        )
        req = ToolRequest(
            node,
            tool,
            args,
            "coordinator",
            kw.get("key", f"t:{node}:{tool}"),
            1,
            kw.get("tenant", job.tenant_id),
            kw.get("epoch", job.authorization_epoch),
        )
        try:
            Broker(plan).authorize(s, job, req)
        except ToolDenied as exc:
            return exc.reason
        return "granted"


def test_broker_denies_schema_violation_and_records_it(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "args")
    _step_until(app, res.job_id, "inspect")
    reason = _broker_call(app, res.job_id, "render", "page.render", {"page": 0, "dpi": 150, "shell": "ls"})
    assert reason == "args_schema_violation"
    assert any(c.reason == "args_schema_violation" and c.decision == "deny" for c in _calls(app, res.job_id))


# ---------------------------------------------------------------- FR-28.2 current authorization


def test_broker_rechecks_scope_and_target(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "scope")
    _step_until(app, res.job_id, "inspect")
    assert _broker_call(app, res.job_id, "render", "page.render", {"page": 0, "dpi": 150}) == "granted"
    assert _broker_call(app, res.job_id, "render", "page.render", {"page": 2, "dpi": 150}, key="p2") == (
        "target_out_of_scope"
    )
    assert (
        _broker_call(
            app,
            res.job_id,
            "render",
            "page.render",
            {"page": 1, "dpi": 150},
            key="t",
            tenant=app.b.scope.tenant_id,
        )
        == "tenant_mismatch"
    )
    assert (
        _broker_call(app, res.job_id, "render", "page.render", {"page": 1, "dpi": 150}, key="e", epoch=0)
        == "authorization_epoch_stale"
    )


@pytest.mark.parametrize("change", ["disable", "demote"])
def test_submitter_revoked_mid_run_stops_further_effects(app_any, synth, change) -> None:
    app = app_any
    res = app.submit(synth, f"rev-{change}")
    _step_until(app, res.job_id, "render")
    with app.ctx.db.system_session() as s:
        pr = s.execute(select(Principal).where(Principal.id == app.a.scope.principal_id)).scalar_one()
        if change == "disable":
            pr.disabled = True
        else:
            pr.roles = ["viewer"]
    app.ctx.runner().run_until_idle()
    job = _job(app, res.job_id)
    assert job.status == "failed" and job.result_revision is None
    denied = [c for c in _calls(app, res.job_id) if c.decision == "deny"]
    expected = "submitter_disabled" if change == "disable" else "submitter_not_authorized"
    assert denied and denied[0].node_id == "recognize" and denied[0].reason == expected
    assert not any(c.tool == "revision.commit" and c.decision == "allow" for c in _calls(app, res.job_id))


def test_tool_outcomes_are_recorded(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "outcome")
    app.ctx.runner().run_until_idle()
    allowed = [c for c in _calls(app, res.job_id) if c.decision == "allow"]
    assert allowed and all(c.outcome == "ok" for c in allowed)
    assert all(c.billable_units == TOOLS[c.tool].cost_units for c in allowed)


# ---------------------------------------------------------------- FR-37.1 / FR-29.1 context


def test_document_content_cannot_enter_privileged_layers() -> None:
    cm = ContextManifest("recognize", STAGE_AGENT["recognize"])
    for cls in ("control", "policy", "credential"):
        with pytest.raises(ContextViolation) as exc:
            cm.authorize(ContextRef("render", "art1", authority_class=cls))  # type: ignore[arg-type]
        assert exc.value.code == "CONTEXT_AUTHORITY_ESCALATION"
    cm.authorize(ContextRef("render", "art1"))
    cm.materialize(ContextRef("render", "art1"), b"png")
    body = cm.to_json()
    assert body["materialized"][0]["authority_class"] == "untrusted_document"
    wm = WorkingMemory(1000)
    with pytest.raises(ContextViolation):
        wm.add(MemoryItem("rules", "ocr-text", 10, authority_class="untrusted_document"))
    with pytest.raises(ContextViolation):
        wm.add(MemoryItem("evidence", "leaked-key", 10, authority_class="credential"))


def test_working_memory_keeps_pinned_and_required() -> None:
    wm = WorkingMemory(100)
    wm.add(MemoryItem("rules", "permissions", 30, authority_class="control"))
    wm.add(MemoryItem("rules", "termination", 10, authority_class="policy"))
    wm.add(MemoryItem("output", "schema", 10))
    wm.add(MemoryItem("evidence", "required-row", 40, required=True, authority_class="untrusted_document"))
    wm.add(MemoryItem("errors_experience", "hint-a", 15, priority=1, pointer="mem:a"))
    wm.add(MemoryItem("evidence", "nearby", 5, priority=2))
    kept = wm.fit()
    ids = [i.item_id for i in kept]
    assert {"permissions", "termination", "schema", "required-row", "nearby"} <= set(ids)
    assert ("hint-a", "mem:a") in wm.elided
    sections = [i.section for i in kept]
    assert sections == sorted(
        sections, key=lambda s: ("rules", "schema_tools", "evidence", "errors_experience", "output").index(s)
    )
    tight = WorkingMemory(20)
    tight.add(MemoryItem("rules", "permissions", 30, authority_class="control"))
    with pytest.raises(ContextViolation) as exc:
        tight.fit()
    assert exc.value.code == "CONTEXT_REQUIRED_UNIT_TOO_LARGE"


def test_persisted_manifests_carry_fr37_fields(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "ctx")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = (
            s.execute(select(ContextManifestRow).where(ContextManifestRow.job_id == res.job_id))
            .scalars()
            .all()
        )
        manifests = {r.node_id: r.manifest for r in rows}
    assert {"inspect", "recognize", "reconcile", "ground", "extract", "verify", "finalize"} <= set(manifests)
    for node, m in manifests.items():
        assert m["tenant_id"] == app.a.scope.tenant_id and m["attempt_id"] == 1
        assert m["capability_digest"] == AGENTS[m["agent"]].fingerprint()
        assert m["policy_digest"] == specs.registry_digest() and m["schema_digest"] == schema_digest()
        assert len(m["input_digest"]) == 64
        assert m["materialized"] and all(
            x["authority_class"] == "untrusted_document" for x in m["materialized"]
        )
        wm = m["working_memory"]
        assert wm["order"][0][0] == "rules" and wm["order"][-1][0] == "output", node
        assert all(row[3] in ("control", "policy") for row in wm["order"] if row[0] == "rules")


def test_materialization_cannot_switch_authority_or_substitute_a_pinned_digest() -> None:
    import hashlib

    cm = ContextManifest("recognize", STAGE_AGENT["recognize"])
    cm.authorize(ContextRef("render", "p", hashlib.sha256(b"ok").hexdigest(), 2))
    with pytest.raises(ContextViolation):
        cm.materialize(ContextRef("render", "p", authority_class="policy"), b"ok")
    with pytest.raises(ContextViolation):
        cm.materialize(ContextRef("render", "p"), b"no")
    assert not cm.materialized and not cm.selected
    cm.materialize(ContextRef("render", "p"), b"ok")
    assert len(cm.materialized) == 1


def test_streamed_source_checks_the_copy_before_recording_a_receipt() -> None:
    import hashlib
    import io

    original = b"x" * ((1 << 20) + 1)
    ref = ContextRef("source", "art_x", hashlib.sha256(original).hexdigest(), len(original))
    manifest = ContextManifest("inspect", STAGE_AGENT["inspect"])

    class Limited(io.BytesIO):
        def read(self, size: int = -1) -> bytes:
            assert 0 < size <= 1 << 20
            return super().read(size)

    stream = Limited(original)
    with pytest.raises(ContextViolation):
        manifest.materialize(ref, stream)
    assert stream.tell() == 0
    manifest.authorize(ref)
    for bad in (original[:-1], original[:-1] + b"y"):
        with pytest.raises(ContextViolation) as exc:
            manifest.materialize(ref, Limited(bad))
        assert exc.value.code == "EVIDENCE_DIGEST_MISMATCH"
        assert not manifest.materialized
    manifest.materialize(ref, stream)
    direct = ContextManifest("inspect", STAGE_AGENT["inspect"])
    direct.authorize(ref)
    direct.materialize(ref, original)
    assert manifest.to_json() == direct.to_json()
