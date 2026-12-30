"""FR-01.1: typed provider contract, response validation and explicit unsupported capabilities."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import select

from omniocr.data_factory.synth import generate
from omniocr.engines.base import (
    Capability,
    EngineError,
    EngineErrorCode,
    EngineProvider,
    EngineResult,
    HealthState,
    PageInput,
    RawObservation,
)
from omniocr.engines.contract import check_result
from omniocr.engines.fixture import FixtureFaults, SyntheticFixtureProvider
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.storage.models import CandidateRow, Job, WorkItem

PAGE = PageInput(Path("/nonexistent.png"), 100, 50, 72, 0, "0" * 64, "eng")


def _res(*obs: RawObservation, **kw: object) -> EngineResult:
    base = EngineResult("FIXTURE", "fixture-1", list(obs), b"", "application/json", "mock", lineage="fixture")
    return replace(base, **kw)  # type: ignore[arg-type]


def _caps() -> object:
    return SyntheticFixtureProvider(Path("/nonexistent")).capabilities()


SQUARE = [(1.0, 1.0), (10.0, 1.0), (10.0, 10.0), (1.0, 10.0)]


@pytest.mark.parametrize("provider", [SyntheticFixtureProvider(Path("/nonexistent")), TesseractCliProvider()])
def test_providers_implement_the_protocol(provider: EngineProvider) -> None:
    caps = provider.capabilities()
    assert caps.engine_id == provider.engine_id
    assert Capability.RECOGNIZE_PAGE in caps.operations
    assert provider.health().state in set(HealthState)
    assert provider.health().probe_cost == "free"


def test_optional_capability_fails_explicitly() -> None:
    caps = SyntheticFixtureProvider(Path("/nonexistent")).capabilities()
    with pytest.raises(EngineError) as e:
        caps.require(Capability.PARSE_DOCUMENT)
    assert e.value.code is EngineErrorCode.UNSUPPORTED and not e.value.retryable


@pytest.mark.parametrize(
    "obs,kw,code",
    [
        (RawObservation("glyph", "a", SQUARE), {}, EngineErrorCode.MALFORMED),
        (RawObservation("line", "a", SQUARE, [("c", float("nan"), "fixture_identity_0_1")]), {}, "MALFORMED"),
        (RawObservation("line", "a", SQUARE, [("c", 1.5, "fixture_identity_0_1")]), {}, "MALFORMED"),
        (RawObservation("line", "a", SQUARE, [("c", 0.5, "vendor_percent")]), {}, "MALFORMED"),
        (RawObservation("line", "a", [(0.0, 0.0), (500.0, 0.0), (500.0, 9.0)]), {}, "MALFORMED"),
        (RawObservation("line", "a", [(0.0, 0.0), (1.0, 0.0)]), {}, "MALFORMED"),
        (RawObservation("line", "a", [(0.0, 0.0), (float("inf"), 0.0), (1.0, 1.0)]), {}, "MALFORMED"),
        (RawObservation("line", "a", SQUARE, parent_index=0), {}, "MALFORMED"),
        (RawObservation("line", "a", SQUARE), {"engine_id": "E02"}, "MALFORMED"),
    ],
)
def test_contract_violations_reject_the_whole_response(obs: RawObservation, kw: dict, code: object) -> None:
    with pytest.raises(EngineError) as e:
        check_result(_res(obs, **kw), PAGE, _caps())  # type: ignore[arg-type]
    assert e.value.code is EngineErrorCode.MALFORMED


def test_version_drift_is_detected() -> None:
    with pytest.raises(EngineError) as e:
        check_result(_res(), PAGE, _caps(), pinned_version="fixture-0")  # type: ignore[arg-type]
    assert e.value.code is EngineErrorCode.DRIFT


def test_empty_and_unknown_lineage_are_warnings_not_success_claims() -> None:
    warnings = check_result(_res(lineage=None), PAGE, _caps())  # type: ignore[arg-type]
    assert warnings == ["empty_result", "lineage_unknown"]


def test_missing_geometry_and_score_are_allowed_as_null() -> None:
    assert check_result(_res(RawObservation("line", "a", None, [])), PAGE, _caps()) == []  # type: ignore[arg-type]


class _Lying(SyntheticFixtureProvider):
    """Claims a 0..1 score scale but returns values on 0..100."""

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        res = super().recognize(page, timeout_s)
        bad = [
            replace(o, native_scores=[("fixture_conf", 97.0, "fixture_identity_0_1")])
            for o in res.observations
        ]
        return replace(res, observations=bad)


def test_pipeline_rejects_a_malformed_response_without_storing_candidates(app) -> None:  # type: ignore[no-untyped-def]
    app.ctx.providers["FIXTURE"] = _Lying(app.ctx.fixture_dir)
    res = app.submit(generate(41), "lying")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, res.job_id)
        assert job is not None and job.status == "failed" and job.error_code == "ALL_ENGINES_REJECTED"
        assert s.execute(select(CandidateRow).where(CandidateRow.job_id == res.job_id)).first() is None


def test_open_circuit_skips_the_engine_without_calling_it(app) -> None:  # type: ignore[no-untyped-def]
    calls = {"n": 0}

    class _Down(SyntheticFixtureProvider):
        def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
            calls["n"] += 1
            raise EngineError(EngineErrorCode.UNAVAILABLE, "connection reset")

    app.ctx.providers["FIXTURE"] = _Down(app.ctx.fixture_dir, FixtureFaults())
    res = app.submit(generate(42, pages=5), "down")
    for _ in range(4):
        app.ctx.runner().run_until_idle()
        time.sleep(0.25)
    # the third transient failure opens the circuit: later pages and retries are not sent
    assert calls["n"] == 3
    assert app.ctx.breakers.get("FIXTURE").state is HealthState.OPEN
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, res.job_id)
        assert job is not None and job.status == "failed" and job.error_code == "ALL_ENGINES_FAILED"
        attempts = (
            s.execute(select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "recognize"))
            .scalars()
            .all()
        )
    assert attempts and all(a.error_code == "ALL_ENGINES_FAILED" for a in attempts)


def test_memory_stop_is_not_retried_and_next_file_can_succeed(app) -> None:  # type: ignore[no-untyped-def]
    class _Pressure(SyntheticFixtureProvider):
        calls = 0

        def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
            self.calls += 1
            if self.calls == 1:
                raise EngineError(EngineErrorCode.MEMORY_LIMIT)
            return super().recognize(page, timeout_s)

    provider = _Pressure(app.ctx.fixture_dir)
    app.ctx.providers["FIXTURE"] = provider
    first = app.submit(generate(42), "pressure")
    app.ctx.runner().run_until_idle()
    second = app.submit(generate(43), "recovered")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, first.job_id)
        assert job and job.status == "failed" and job.error_code == "ENGINE_MEMORY_LIMIT"
        assert not s.scalar(select(CandidateRow).where(CandidateRow.job_id == first.job_id))
        other = s.get(Job, second.job_id)
        assert other and other.status == "succeeded"
        assert provider.calls == 2
