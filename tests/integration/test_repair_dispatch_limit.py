"""Never start half a high-resolution action or suppress a genuine refusal."""

from dataclasses import replace

import pytest
from sqlalchemy import select
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_mobile_band import run_page
from tests.integration.test_review_handoff import _item

from omniocr.agent_runtime import broker
from omniocr.agent_runtime.specs import STAGE_AGENT
from omniocr.storage.models import Job, ToolCall, WorkItem

pytestmark = pytest.mark.integration


def capped(monkeypatch, limit):
    key = STAGE_AGENT["repair"]
    restricted = replace(broker.AGENTS[key], max_tool_calls=limit)
    monkeypatch.setattr(broker, "AGENTS", {**broker.AGENTS, key: restricted})


def test_only_one_call_left(tmp_path, monkeypatch):
    capped(monkeypatch, 2)
    app, job, sent = run_page(tmp_path, monkeypatch, "签署日期：2027年10月", ["签署日期：2027年10月22日"])
    try:
        with app.ctx.db.tenant_session(app.a.scope) as s:
            actions = s.scalars(
                select(ToolCall).where(ToolCall.job_id == job.job_id, ToolCall.node_id == "repair")
            ).all()
            assert [(a.tool, a.decision, a.reason) for a in actions] == [
                ("repair.diagnose", "allow", "granted")
            ]
            assert s.get(Job, job.job_id).status == "succeeded"
        assert not sent and _item(app, job.job_id, "field:sign_date")
        out = _result(app, job.job_id, "repair")
        assert out["exit_reason"] == "budget_exhausted" and out["attempts"] == 0
        assert out["regional_stops"] == [
            dict(role="sign_date", page_index=0, engine="E10", reason="region_budget")
        ]
        assert _result(app, job.job_id, "finalize")["committed"]
    finally:
        app.ctx.db.dispose()


def test_exact_capacity(tmp_path, monkeypatch):
    capped(monkeypatch, 3)
    app, job, sent = run_page(tmp_path, monkeypatch, "签署日期：2028年11月", ["签署日期：2028年11月23日"])
    try:
        out = _result(app, job.job_id, "repair")
        assert len(sent) == len(out["date_bands"]) == 1
        with app.ctx.db.tenant_session(app.a.scope) as s:
            actions = s.scalars(
                select(ToolCall).where(ToolCall.job_id == job.job_id, ToolCall.node_id == "repair")
            ).all()
            assert len(actions) == 3 and all(a.decision == "allow" for a in actions)
        assert _result(app, job.job_id, "finalize")["committed"]
    finally:
        app.ctx.db.dispose()


def test_permission_revoked_after_diagnosis(tmp_path, monkeypatch):
    grant = broker.Broker._current_grants

    def revoked(self, s, job, req):
        if req.tool == "page.render_roi":
            return "authorization_epoch_stale"
        return grant(self, s, job, req)

    monkeypatch.setattr(broker.Broker, "_current_grants", revoked)
    app, job, sent = run_page(tmp_path, monkeypatch, "签署日期：2029年11月", ["签署日期：2029年11月22日"])
    try:
        assert not sent
        with app.ctx.db.tenant_session(app.a.scope) as s:
            repair = s.scalar(
                select(WorkItem).where(WorkItem.job_id == job.job_id, WorkItem.node_id == "repair")
            )
            assert repair.error_code == "POLICY_DENIED" and s.get(Job, job.job_id).status == "failed"
    finally:
        app.ctx.db.dispose()
