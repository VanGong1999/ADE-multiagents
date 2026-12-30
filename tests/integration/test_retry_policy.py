from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from omniocr.intake.service import OptionsRejected
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.storage.models import Job, ToolCall, WorkItem

pytestmark = pytest.mark.integration


def _drain(app, seconds: float = 3.0) -> None:
    runner = app.ctx.runner()
    # Start the backoff wait after the initial dispatch. Rendering and OCR
    # can exceed the entire wait on a cold worker before any retry exists.
    runner.run_until_idle()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        runner.run_until_idle()
        with app.ctx.db.system_session() as s:
            if all(
                j.status in ("succeeded", "partial", "failed", "cancelled")
                for j in s.execute(select(Job)).scalars()
            ):
                return
        time.sleep(0.05)
    pytest.fail("retry did not reach a terminal state within the backoff window")


def _flaky_extract(monkeypatch, code: str, failures: int) -> None:
    original = Runner.stage_extract
    state = {"left": failures}

    def flaky(self, lease):
        out = original(self, lease)  # authorizes extract.fields for this attempt first
        if state["left"] > 0:
            state["left"] -= 1
            raise StageFailure(code, "injected")
        return out

    monkeypatch.setattr(Runner, "stage_extract", flaky)


def test_retry_attempt_is_reauthorized_and_succeeds(app_any, synth, monkeypatch) -> None:
    app = app_any
    _flaky_extract(monkeypatch, "ENGINE_TIMEOUT", 1)
    res = app.submit(synth, "retry")
    _drain(app)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(Job.status).where(Job.id == res.job_id)).scalar_one() == "succeeded"
        calls = (
            s.execute(select(ToolCall).where(ToolCall.job_id == res.job_id, ToolCall.node_id == "extract"))
            .scalars()
            .all()
        )
        assert sorted((c.attempt, c.decision) for c in calls) == [(1, "allow"), (2, "allow")]


def test_invalid_options_is_not_retried(app, synth, monkeypatch) -> None:
    _flaky_extract(monkeypatch, "INVALID_OPTIONS", 5)
    res = app.submit(synth, "noretry")
    _drain(app)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert (job.status, job.error_code) == ("failed", "INVALID_OPTIONS")
        attempts = (
            s.execute(
                select(WorkItem.attempt).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "extract")
            )
            .scalars()
            .all()
        )
        assert attempts == [1]


@pytest.mark.parametrize(
    "fields",
    [
        [{"name": "amount", "aliases": ["金额"], "type": "money"}],
        [{"name": "a", "aliases": ["甲"]}, {"name": "a", "aliases": ["乙"]}],
        [{"name": "a", "aliases": ["甲"], "regex": ".*"}],
        [{"name": "A-b", "aliases": ["甲"]}],
    ],
)
def test_bad_field_specs_rejected_at_submit(app, synth, fields) -> None:
    with pytest.raises(OptionsRejected) as exc:
        app.submit(synth, None, options={"fields": fields})
    assert exc.value.code == "INVALID_OPTIONS"
