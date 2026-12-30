"""FR-24.3 / G13: exact finite-sample bounds, cluster-aware conversion, source-group splits, drift
invalidation and an acceptance gate that stays closed without supporting evidence."""

from __future__ import annotations

import math
import random
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from omniocr.calibration.scores import Bucket
from omniocr.calibration.upper_bound import (
    CalibrationRecord,
    acceptance_gate,
    clopper_pearson_upper,
    cluster_upper,
    min_n_zero_failures,
    split_by_source_group,
)

B = Bucket(engine_version="E09@5.3", route="balanced:unknown:E09", language="chi_sim", scenario="contract")


def test_zero_failure_rule_matches_prd_example() -> None:
    assert min_n_zero_failures(0.005) == 598
    assert clopper_pearson_upper(0, 598) <= 0.005 < clopper_pearson_upper(0, 597)


@pytest.mark.parametrize("k,n", [(1, 10), (5, 100), (10, 1000), (3, 598), (40, 50)])
def test_clopper_pearson_solves_the_exact_binomial_tail(k: int, n: int) -> None:
    """Independent check with exact rationals: P(X <= k | n, u) == alpha at the returned bound."""
    u = clopper_pearson_upper(k, n)
    cdf = lambda p: sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))  # noqa: E731
    assert float(cdf(Fraction(u))) == pytest.approx(0.05, abs=1e-8)
    assert float(cdf(Fraction(u) * Fraction(999, 1000))) > 0.05
    assert clopper_pearson_upper(1, 10) == pytest.approx(0.3942, abs=1e-4)


@given(st.integers(1, 400), st.data())
def test_bound_is_monotone_and_covers_point_estimate(n: int, data: st.DataObject) -> None:
    k = data.draw(st.integers(0, n - 1))
    u = clopper_pearson_upper(k, n)
    assert k / n <= u <= 1.0
    assert clopper_pearson_upper(k + 1, n) >= u
    if n > 1:
        assert clopper_pearson_upper(k, n - 1) >= u - 1e-9


def test_bound_coverage_by_simulation() -> None:
    rnd = random.Random(7)
    p, n, trials, miss = 0.02, 150, 400, 0
    for _ in range(trials):
        k = sum(rnd.random() < p for _ in range(n))
        miss += clopper_pearson_upper(k, n) < p
    assert miss / trials <= 0.05 + 0.03  # nominal 5 % plus Monte-Carlo slack


def test_correlated_fields_are_not_independent_samples() -> None:
    clusters = [(0, 10)] * 100  # 1000 fields but only 100 documents
    b = cluster_upper(clusters)
    assert b.fields == 1000 and b.clusters == 100
    assert b.field_upper == pytest.approx(clopper_pearson_upper(0, 100))
    assert b.field_upper > clopper_pearson_upper(0, 1000)
    uneven = cluster_upper([(0, 2)] * 99 + [(0, 40)])
    assert uneven.field_upper > uneven.doc_upper  # size factor keeps the per-field bound valid


def test_source_group_split_has_no_leakage_and_is_deterministic() -> None:
    items = [(f"src{g}", i) for g in range(60) for i in range(5)]
    s1 = split_by_source_group(items, lambda t: t[0])
    s2 = split_by_source_group(list(reversed(items)), lambda t: t[0])
    groups = {k: {g for g, _ in v} for k, v in s1.items()}
    assert not (groups["dev"] & groups["calibration"] or groups["dev"] & groups["test"])
    assert not groups["calibration"] & groups["test"]
    assert {k: sorted(v) for k, v in s1.items()} == {k: sorted(v) for k, v in s2.items()}
    assert all(groups.values())


def _record(**kw: object) -> CalibrationRecord:
    base: dict[str, object] = {
        "calibrator_version": "cal-1",
        "target_event": "field_correct",
        "bucket": B,
        "frozen": True,
        "dev_groups": frozenset({"a"}),
        "calibration_groups": frozenset({"b"}),
        "test_groups": frozenset({"c"}),
        "test_clusters": tuple([(0, 1)] * 700),
        "preregistered_coverage": 0.6,
    }
    return CalibrationRecord(**(base | kw))  # type: ignore[arg-type]


def test_gate_closed_without_record_and_open_only_with_full_support() -> None:
    assert acceptance_gate(None, B).reasons == ["no_calibration_record"]
    ok = acceptance_gate(_record(), B)
    assert ok.allowed and ok.bound is not None and ok.bound.field_upper <= 0.005


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"frozen": False}, "calibrator_not_frozen"),
        ({"target_event": "line_correct"}, "target_mismatch"),
        ({"test_groups": frozenset({"b"})}, "source_group_leakage"),
        ({"test_clusters": tuple([(0, 1)] * 500)}, "risk_bound_exceeds_target"),
        ({"test_clusters": tuple([(0, 1)] * 699 + [(1, 1)])}, "risk_bound_exceeds_target"),
        ({"preregistered_coverage": None}, "coverage_not_reported"),
    ],
)
def test_gate_refuses_each_missing_support(change: dict[str, object], reason: str) -> None:
    d = acceptance_gate(_record(**change), B)
    assert not d.allowed and any(r.startswith(reason) for r in d.reasons)


@pytest.mark.parametrize("key", ["engine_version", "route", "language", "scenario", "schema_version"])
def test_drift_invalidates(key: str) -> None:
    d = acceptance_gate(_record(), B.model_copy(update={key: "changed"}))
    assert not d.allowed and d.drift == [key]


def test_pipeline_never_auto_accepts_without_calibration(app) -> None:  # type: ignore[no-untyped-def]
    from tests.integration.test_fr02_inputs import _result

    from omniocr.data_factory.synth import generate

    for i, mode in enumerate(["balanced", "audit"]):
        res = app.submit(generate(2), f"k{i}", options={"mode": mode})
        app.ctx.runner().run_until_idle()
        ver = _result(app, res.job_id, "verify")
        assert ver["auto_accept"] is False
        assert "no_calibration_record" in ver["auto_accept_reason"]
        if mode == "audit":
            assert ver["auto_accept_reason"].startswith("mode_forbids_auto_accept:audit")
    assert math.isfinite(clopper_pearson_upper(3, 10))
