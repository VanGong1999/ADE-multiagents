"""Public ADE stop explanations must be attributable to a single failed dispatch."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.integration.test_review_handoff import _h

from omniocr.agent_runtime import broker
from omniocr.agent_runtime.specs import STAGE_AGENT
from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import new_id
from omniocr.observability.denials import verified_stops
from omniocr.storage.models import Job, ToolCall, WorkItem

pytestmark = pytest.mark.integration


def _call_limit(app, patch, seed):
    agent = STAGE_AGENT["render"]
    with patch.context() as local:
        local.setattr(
            broker, "AGENTS", {**broker.AGENTS, agent: replace(broker.AGENTS[agent], max_tool_calls=1)}
        )
        submitted = app.submit(generate(seed, pages=2), f"call-limit-{seed}")
        app.ctx.runner().run_until_idle()
    return submitted.job_id


def _denial(s, jid):
    return s.scalars(select(ToolCall).where(ToolCall.job_id == jid, ToolCall.decision == "deny")).one()


def test_public_cap_and_disabled_tool_are_distinct(app, monkeypatch):
    jid = _call_limit(app, monkeypatch, 99017)
    tool = "pdf.inspect"
    with monkeypatch.context() as patch:
        patch.setattr(broker, "TOOLS", {**broker.TOOLS, tool: replace(broker.TOOLS[tool], enabled=False)})
        disabled = app.submit(generate(99019), "disabled-inspection").job_id
        app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        denial = _denial(s, jid)
        assert denial.reason == "agent_call_limit_reached"
        ref = denial.id
        stage = s.scalars(select(WorkItem).where(WorkItem.job_id == jid, WorkItem.stage == "render")).one()
        assert stage.result["denied_call_id"] == ref and stage.error_code == "BUDGET_EXHAUSTED"
        assert _denial(s, disabled).reason == "tool_disabled"
    with TestClient(create_app(app.ctx), headers=_h(app.a.api_key)) as c:
        summary = {j["job_id"]: j for j in c.get("/api/v1/jobs?status=failed").json()["jobs"]}
        for key, category, reason, where in [
            (jid, "call_limit", "budget", "render"),
            (disabled, "tool_unavailable", "authorization", "inspect"),
        ]:
            url = f"/api/v1/jobs/{key}"
            for item in [summary[key], c.get(url).json(), c.get(url + "/trace").json()["job"]]:
                assert item["stop_detail"] == dict(stage=where, attempt=1, category=category)
                assert item["stop_reason"] == reason
                assert ref not in str(item)
            assert c.get(url, headers=_h(app.b.api_key)).status_code == 404
        assert c.get("/api/v1/jobs?status=failed", headers=_h(app.b.api_key)).json()["jobs"] == []


def test_historical_proof_and_ambiguous_records(app, monkeypatch):
    jid = _call_limit(app, monkeypatch, 99021)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, jid)
        item = s.scalars(select(WorkItem).where(WorkItem.job_id == jid, WorkItem.stage == "render")).one()
        row = _denial(s, jid)
        assert row.reason == "agent_call_limit_reached"
        job.error_code = item.error_code = "POLICY_DENIED"

        def observe():
            s.flush()
            return verified_stops(s, [job])

        pinned = dict(item.result)
        item.result = {"error": row.reason}
        assert observe()[jid]["stop_reason"] == "budget"
        assert job.error_code == "POLICY_DENIED"
        row.requested_by = "document"
        assert observe() == {}
        row.requested_by = "coordinator"
        row.attempt = 2
        assert observe() == {}
        row.attempt = 1
        item.result = {"error": "unverified"}
        assert observe() == {}
        row.reason = "PRIVATE-IDENTIFIER"
        item.result = {"error": row.reason}
        assert observe() == {}
        row.reason = "agent_call_limit_reached"
        item.result = {"error": row.reason}
        clone = ToolCall(
            id=new_id("tc"),
            tenant_id=row.tenant_id,
            job_id=jid,
            node_id=row.node_id,
            agent_id=row.agent_id,
            tool=row.tool,
            decision="deny",
            reason=row.reason,
            args_digest=row.args_digest,
            requested_by="coordinator",
            attempt=1,
        )
        s.add(clone)
        assert observe() == {}
        item.result = pinned
        assert observe()[jid]["stop_detail"]["category"] == "call_limit"
        item.result = {**pinned, "denied_call_id": "missing"}
        assert observe() == {}
        item.result = pinned
        item.payload = {**item.payload, "required": False}
        assert observe() == {}
