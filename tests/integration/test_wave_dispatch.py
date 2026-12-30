"""FR-27.5 / P3-F6: engines in one routing wave are recognised concurrently, never above the wave width,
and a failing wave member settles on its own without affecting its sibling."""

from __future__ import annotations

import threading
from copy import copy
from typing import Any

import pytest
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput

pytestmark = pytest.mark.integration


class _Rendezvous:
    """On the first page call every wrapped engine must reach the barrier before any may return, so a
    sequential first wave times out. Later single-engine calls (repairs, retries) pass straight through."""

    def __init__(self, inner: Any, engine_id: str, barrier: threading.Barrier, fail: bool = False) -> None:
        self.inner = copy(inner)
        self.inner.engine_id = self.engine_id = engine_id
        self.barrier = barrier
        self.fail = fail
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.first = True

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            first, self.first = self.first, False
        try:
            if first:
                self.barrier.wait(timeout=10)
            if self.fail:
                raise EngineError(EngineErrorCode.BUSINESS, "simulated wave member failure")
            return self.inner.recognize(page, timeout_s)  # type: ignore[no-any-return]
        finally:
            with self.lock:
                self.active -= 1


def _app(tmp_path, fail_second: bool = False):  # type: ignore[no-untyped-def]
    ctx = build_context(tmp_path / "var", profile="cpu")
    fixture = ctx.providers["FIXTURE"]
    barrier = threading.Barrier(2)
    a = _Rendezvous(fixture, "E09", barrier)
    b = _Rendezvous(fixture, "FIXTURE", barrier, fail=fail_second)
    ctx.providers["E09"], ctx.providers["FIXTURE"] = a, b
    return _make_app(ctx), a, b, barrier


def test_two_engines_of_one_wave_run_concurrently(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, a, b, barrier = _app(tmp_path)
    res = app.submit(
        generate(3), "k", options={"engines": ["E09", "FIXTURE"], "mode": "accurate", "native_text": "off"}
    )
    app.ctx.runner().run_until_idle()
    assert not barrier.broken
    rec = _result(app, res.job_id, "recognize")
    assert rec["routes"]["0"]["waves"] == [["E09", "FIXTURE"]]
    assert {e["status"] for e in rec["engines"]["0"].values()} == {"ok"}
    assert a.peak == 1 and b.peak == 1


def test_failed_wave_member_does_not_sink_its_sibling(tmp_path) -> None:  # type: ignore[no-untyped-def]
    app, _, _, barrier = _app(tmp_path, fail_second=True)
    res = app.submit(
        generate(3), "k", options={"engines": ["E09", "FIXTURE"], "mode": "accurate", "native_text": "off"}
    )
    app.ctx.runner().run_until_idle()
    assert not barrier.broken
    engines = _result(app, res.job_id, "recognize")["engines"]["0"]
    assert engines["E09"]["status"] == "ok"
    assert engines["FIXTURE"]["status"] == "failed" and engines["FIXTURE"]["error"] == "ENGINE_BUSINESS_ERROR"


@pytest.mark.parametrize("sibling_timeout", [False, True])
def test_memory_stop_keeps_other_reading_or_stops_whole_stage_once(tmp_path, sibling_timeout, monkeypatch):
    from unittest.mock import Mock

    from omniocr.storage.models import Job

    app, first, second, _ = _app(tmp_path)
    # No rendezvous needed here. Exercise the normal result and error handoff.
    first.first = second.first = False
    stopped = Mock(side_effect=EngineError(EngineErrorCode.MEMORY_LIMIT))
    monkeypatch.setattr(first, "recognize", stopped)
    if sibling_timeout:
        monkeypatch.setattr(second, "recognize", Mock(side_effect=EngineError(EngineErrorCode.TIMEOUT)))
    result = app.submit(
        generate(3),
        "memory",
        options={"engines": ["E09", "FIXTURE"], "mode": "accurate", "native_text": "off"},
    )
    app.ctx.runner().run_until_idle()
    stopped.assert_called_once()
    if sibling_timeout:
        with app.ctx.db.tenant_session(app.a.scope) as session:
            job = session.get(Job, result.job_id)
            assert job and job.error_code == "ENGINE_MEMORY_LIMIT" and job.status == "failed"
    else:
        engines = _result(app, result.job_id, "recognize")["engines"]["0"]
        assert engines["E09"]["error"] == "ENGINE_MEMORY_LIMIT"
        assert engines["FIXTURE"]["status"] == "ok"
