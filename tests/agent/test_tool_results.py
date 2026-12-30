"""FR-28.1 / P1-F13: every authorised call settles with a typed ToolResult - invocation, refs, units,
elapsed time, retryability and truncation - instead of inheriting its stage's outcome."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from omniocr.agent_runtime.broker import ToolResult
from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput
from omniocr.observability.trace import build_trace
from omniocr.pipeline.runner import TOOL_COST, _reason_code
from omniocr.storage.models import Invocation, Job, ToolCall

pytestmark = pytest.mark.integration


def _calls(app, job_id: str) -> list[ToolCall]:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        rows = list(s.execute(select(ToolCall).where(ToolCall.job_id == job_id)).scalars())
        s.expunge_all()
        return rows


class _Failing:
    def __init__(self, inner: Any, code: EngineErrorCode) -> None:
        self.inner = inner
        self.engine_id = inner.engine_id
        self.code = code

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        raise EngineError(self.code, "simulated")


def test_ocr_call_result_names_invocation_artifacts_and_units(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(11), "k1")
    app.ctx.runner().run_until_idle()
    calls = _calls(app, res.job_id)
    ocr = [c for c in calls if c.tool == "ocr.recognize" and c.decision == "allow"]
    assert ocr and all(c.result is not None for c in ocr)
    r = ocr[0].result
    assert r is not None
    assert r["outcome"] == "ok" == ocr[0].outcome
    assert r["billable_units"] == TOOL_COST["ocr.recognize"] == ocr[0].billable_units
    assert isinstance(r["elapsed_ms"], int) and r["elapsed_ms"] >= 0
    assert len(r["artifact_refs"]) == 2 and r["evidence_refs"][0].startswith("attempt:")
    assert r["retryable"] is False and r["truncated"] is False
    with app.ctx.db.tenant_session(app.a.scope) as s:
        inv = s.execute(select(Invocation).where(Invocation.id == r["invocation_id"])).scalar_one()
        assert inv.tool == "ocr.recognize" and inv.result_artifact_id in r["artifact_refs"]
    # Deterministic stage tools settle from the stage outcome and say they were not individually timed.
    reconcile = next(c for c in calls if c.tool == "ir.reconcile")
    assert reconcile.result is not None
    assert reconcile.result["outcome"] == "ok" and reconcile.result["elapsed_ms"] is None


def test_cache_hit_is_not_billable(app) -> None:  # type: ignore[no-untyped-def]
    doc = generate(12)
    first = app.submit(doc, "k1")
    app.ctx.runner().run_until_idle()
    second = app.submit(doc, "k2")
    app.ctx.runner().run_until_idle()
    a = next(c for c in _calls(app, first.job_id) if c.tool == "ocr.recognize")
    b = next(c for c in _calls(app, second.job_id) if c.tool == "ocr.recognize")
    assert a.result is not None and b.result is not None
    assert a.result["billable_units"] > 0
    assert b.result["outcome"] == "ok" and b.result["billable_units"] == 0 and b.result["elapsed_ms"] is None


@pytest.mark.parametrize(
    ("code", "retryable", "truncated"),
    [(EngineErrorCode.TIMEOUT, True, False), (EngineErrorCode.TRUNCATED, False, True)],
)
def test_failed_engine_call_is_typed(app, code, retryable, truncated) -> None:  # type: ignore[no-untyped-def]
    app.ctx.providers["FIXTURE"] = _Failing(app.ctx.providers["FIXTURE"], code)
    res = app.submit(generate(13), f"k-{code.value}")
    app.ctx.runner().run_until_idle()
    ocr = [c for c in _calls(app, res.job_id) if c.tool == "ocr.recognize" and c.decision == "allow"]
    assert ocr
    r = ocr[0].result
    assert r is not None
    assert r["outcome"] == "failed" and r["reason_code"] == code.value
    assert r["retryable"] is retryable and r["truncated"] is truncated
    assert r["artifact_refs"] == [] and r["billable_units"] == TOOL_COST["ocr.recognize"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        trace = build_trace(s, job, "operator")
    traced = [t for t in trace["tool_calls"] if t["tool"] == "ocr.recognize" and t["result"]]
    assert traced and traced[0]["result"]["reason_code"] == code.value


def test_transport_error_text_is_never_persisted() -> None:
    assert _reason_code("TRANSPORT_ERROR:connect to 10.0.0.8:443 refused") == "TRANSPORT_ERROR"
    assert _reason_code("UNKNOWN_DELIVERY") == "UNKNOWN_DELIVERY" and _reason_code(None) is None
    assert ToolResult("noop").to_json()["artifact_refs"] == []
