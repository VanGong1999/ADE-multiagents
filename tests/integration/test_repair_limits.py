"""Budget exclusions are per unresolved diagnosis. Successful readings remain usable."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_mobile_band import run_page
from tests.integration.test_repair_dispatch_limit import capped

from omniocr.agent_runtime.broker import Broker
from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port
from omniocr.observability.trace import _quality_summary
from omniocr.pipeline import runner

pytestmark = pytest.mark.integration
EMPTY = dict(agent=0, page=0, region=0, job=0, deadline=0)


def test_six_exclusions_require_one_negative_lookup(tmp_path, monkeypatch):
    capped(monkeypatch, 1)
    original = runner.mobile_date_regions

    def dates(*args):
        (anchor,) = original(*args)
        return [replace(anchor, diagnosis_id=f"case-{i}") for i in range(6)]

    monkeypatch.setattr(runner, "mobile_date_regions", dates)
    readings = []
    remaining = Broker.remaining_calls

    def observe(self, s, job, node_id, attempt):
        count = remaining(self, s, job, node_id, attempt)
        readings.append(count)
        return count

    monkeypatch.setattr(Broker, "remaining_calls", observe)
    app, job, sent = run_page(tmp_path, monkeypatch, "签订时间：2031年8月", ["签订时间：2031年8月2日"])
    try:
        assert not sent and readings == [0]
        output = _result(app, job.job_id, "repair")
        assert output["limited"] == dict(EMPTY, agent=6)
        summary = _quality_summary(SimpleNamespace(stage="repair", status="succeeded", result=output))
        assert summary["limited"] == output["limited"]
        assert "2031" not in str(summary)
        assert _result(app, job.job_id, "finalize")["committed"]
        old = {k: v for k, v in output.items() if k != "limited"}
        assert "limited" not in check_port("repair", old)
        assert "limited" not in _quality_summary(
            SimpleNamespace(stage="repair", status="succeeded", result=old)
        )
        for bad in [
            EMPTY,
            dict(EMPTY, page=7),
            dict(EMPTY, page=True),
            dict(EMPTY, agent=-1),
            dict(EMPTY, secret="unexpected"),
        ]:
            with pytest.raises(InvalidHandoff):
                check_port("repair", dict(output, limited=bad))
            assert "limited" not in _quality_summary(
                SimpleNamespace(stage="repair", status="succeeded", result=dict(output, limited=bad))
            )
    finally:
        app.ctx.db.dispose()


def test_no_double_count_or_resolved_limits():
    def rec(key, reason, status="skipped"):
        return dict(diagnosis_id=key, reason=reason, status=status)

    rows = [
        rec("1", "page_budget_exhausted"),
        rec("1", "job_budget_exhausted"),
        rec("2", "roi_rounds_exhausted"),
        rec("3", "deadline"),
        rec("4", "job_budget_exhausted"),
        rec("5", "agent_call_limit_reached"),
        rec("6", "deadline", "failed"),
        rec("7", "duplicate_fingerprint"),
    ]
    assert runner._limited_diagnoses(rows, {"4"}) == dict(EMPTY, page=1, agent=1, region=1, deadline=1)
    assert runner._limited_diagnoses(rows, set("12345")) is None
