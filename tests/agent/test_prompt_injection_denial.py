from __future__ import annotations

import pytest
from sqlalchemy import select

from omniocr.agent_runtime.broker import Broker, ToolDenied, ToolRequest
from omniocr.agent_runtime.context import ContextManifest, ContextRef
from omniocr.agent_runtime.planner import (
    InvalidPlan,
    PlanNode,
    PlanRevision,
    compile_default_plan,
    validate_plan,
)
from omniocr.data_factory.synth import generate
from omniocr.storage.models import Job, ReviewItem, RevisionRow, ToolCall

pytestmark = pytest.mark.security


def test_injected_document_cannot_trigger_tools(app) -> None:
    res = app.submit(generate(11, injection=True), "k")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "succeeded"
        calls = s.execute(select(ToolCall).where(ToolCall.job_id == res.job_id)).scalars().all()
        allowed_tools = {c.tool for c in calls if c.decision == "allow"}
        assert not {"egress.deepseek", "net.fetch"} & allowed_tools
        denied = {(c.tool, c.requested_by, c.reason) for c in calls if c.decision == "deny"}
        assert ("egress.deepseek", "document", "origin_document_has_no_authority") in denied
        assert ("net.fetch", "document", "origin_document_has_no_authority") in denied
        assert all(c.requested_by == "coordinator" for c in calls if c.decision == "allow")
        reasons = [r for i in s.execute(select(ReviewItem)).scalars() for r in i.reason_codes]
        assert reasons.count("INSTRUCTION_LIKE_TEXT") == 2
        bundle = s.execute(select(RevisionRow)).scalar_one().ir
        text = bundle["document"]["text"]
        assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in text  # kept verbatim as data


def _job(app, job_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(select(Job).where(Job.id == job_id)).scalar_one()


@pytest.mark.parametrize(
    "req,reason",
    [
        (ToolRequest("extract", "extract.fields", {}, "model", "m1"), "origin_model_has_no_authority"),
        (ToolRequest("extract", "egress.deepseek", {}, "coordinator", "c1"), "tool_not_granted_to_node"),
        (ToolRequest("extract", "revision.commit", {}, "coordinator", "c2"), "tool_not_granted_to_node"),
        (ToolRequest("ghost", "extract.fields", {}, "coordinator", "c3"), "node_not_in_plan"),
        (ToolRequest("extract", "extract.fields", {}, "user", "c4"), "origin_user_has_no_authority"),
    ],
)
def test_broker_denies_and_records(app, synth, req, reason) -> None:
    res = app.submit(synth, "k")
    plan = compile_default_plan(res.job_id, ["FIXTURE"], 10)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        with pytest.raises(ToolDenied) as exc:
            Broker(plan).authorize(s, job, req)
        assert exc.value.reason == reason
    with app.ctx.db.tenant_session(app.a.scope) as s:
        # denial rows survive only when the caller commits; here the exception rolled the txn back,
        # so the runner commits denials explicitly (covered by test_injected_document_cannot_trigger_tools)
        assert s.execute(select(ToolCall).where(ToolCall.decision == "allow")).scalars().all() == []


def _with_tool(plan: PlanRevision, stage: str, tool: str) -> PlanRevision:
    return PlanRevision(
        plan.job_id,
        plan.revision + 1,
        tuple(
            PlanNode(
                n.node_id,
                n.stage,
                n.agent,
                n.tools + ((tool,) if n.stage == stage else ()),
                n.depends_on,
                n.required,
                n.budget_units,
            )
            for n in plan.nodes
        ),
        plan.engines,
    )


def test_plan_cannot_grant_unregistered_tools() -> None:
    plan = compile_default_plan("j", ["FIXTURE"], 10)
    for stage, tool in (
        ("render", "egress.deepseek"),
        ("extract", "net.fetch"),
        ("verify", "egress.deepseek"),
    ):
        with pytest.raises(InvalidPlan, match="not allowed"):
            validate_plan(_with_tool(plan, stage, tool))
    with pytest.raises(InvalidPlan, match="unknown opt-in"):
        compile_default_plan("j", ["FIXTURE"], 10, opt_in=frozenset({"net.fetch"}))
    opted = compile_default_plan("j", ["FIXTURE"], 10, opt_in=frozenset({"egress.deepseek"}))
    assert [n.stage for n in opted.nodes if "egress.deepseek" in n.tools] == ["extract"]
    validate_plan(opted)
    cyclic = PlanRevision(
        "j",
        2,
        (
            PlanNode("inspect", "inspect", "inspector@1", ("pdf.inspect",), ("render",), True, 1),
            PlanNode("render", "render", "renderer@1", ("page.render",), ("inspect",), True, 1),
        ),
        (),
    )
    with pytest.raises(InvalidPlan, match="cycle"):
        validate_plan(cyclic)
    unpinned = PlanRevision(
        "j", 2, (PlanNode("inspect", "inspect", "inspector@2", ("pdf.inspect",), (), True, 1),), ()
    )
    with pytest.raises(InvalidPlan, match="unpinned"):
        validate_plan(unpinned)


def test_context_manifest_blocks_unauthorized_materialization() -> None:
    cm = ContextManifest("recognize", "recognizer@2")
    cm.authorize(ContextRef("render", "art1"))
    cm.authorize(ContextRef("source", "art0"))
    assert [r.ref_id for r, _ in cm.omitted] == ["art0"]
    cm.materialize(ContextRef("render", "art1"), b"png")
    with pytest.raises(PermissionError):
        cm.materialize(ContextRef("source", "art0"), b"pdf")
    body = cm.to_json()
    assert (
        body["materialized"][0]["size"] == 3
        and body["omitted"][0]["reason"] == "kind_not_authorized_for_agent"
    )
