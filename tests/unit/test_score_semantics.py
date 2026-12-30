"""FR-24.2: native scores keep their scale, ranking is ordinal within one scale, and ``p_correct`` exists
only from a frozen calibrator for the same target and bucket (fallback only when declared)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omniocr.calibration.scores import (
    Bucket,
    CalibratedP,
    CalibrationRegistry,
    Calibrator,
    NativeScoreRecord,
    ScoreBundle,
    display_probability,
    ranking_score,
)

B = Bucket(
    engine_version="E09@5.3", route="balanced:unknown:E09", language="chi_sim+eng", scenario="contract"
)
FEAT = "native:recognition_score:tess_0_100"


def cal(**kw: object) -> Calibrator:
    base: dict[str, object] = {
        "version": "cal-1",
        "target_event": "line_correct",
        "bucket": B,
        "feature": FEAT,
        "thresholds": (50.0, 80.0, 100.0),
        "probabilities": (0.2, 0.7, 0.95),
    }
    return Calibrator.model_validate(base | kw)


def native(v: float, scale: str = "tess_0_100") -> NativeScoreRecord:
    return NativeScoreRecord(
        value=v, scale=scale, granularity="line", kind="recognition_score", provider_fingerprint="E09@5.3"
    )


def test_ranking_is_only_within_one_scale() -> None:
    assert ranking_score([native(91), native(40)], "recognition_score", "tess_0_100") == 40
    assert ranking_score([native(91), native(0.9, "other")], "recognition_score", "tess_0_100") is None
    assert ranking_score([], "recognition_score", "tess_0_100") is None


def test_p_correct_requires_matching_frozen_calibrator() -> None:
    reg = CalibrationRegistry([cal()])
    p = reg.p_correct("line_correct", B, {FEAT: 75.0})
    assert p is not None and p.value == 0.7 and p.calibrator_version == "cal-1" and p.fallback_from is None
    assert reg.p_correct("field_correct", B, {FEAT: 75.0}) is None  # different target
    assert reg.p_correct("line_correct", B.model_copy(update={"language": "eng"}), {FEAT: 75.0}) is None
    assert reg.p_correct("line_correct", B, {}) is None  # missing feature
    assert reg.p_correct("line_correct", B, {FEAT: 120.0}) is None  # no extrapolation
    assert CalibrationRegistry([cal(frozen=False)]).p_correct("line_correct", B, {FEAT: 75.0}) is None
    bad = cal(probabilities=(0.9, 0.5, 0.95))
    assert CalibrationRegistry([bad]).p_correct("line_correct", B, {FEAT: 75.0}) is None


def test_weak_bucket_falls_back_only_when_declared() -> None:
    weak = B.model_copy(update={"scenario": "contract_faded"})
    assert CalibrationRegistry([cal()]).p_correct("line_correct", weak, {FEAT: 90}) is None
    reg = CalibrationRegistry([cal(fallback_for=("contract_faded",))])
    p = reg.p_correct("line_correct", weak, {FEAT: 90})
    assert p is not None and p.fallback_from == "contract_faded" and p.bucket == B
    other = weak.model_copy(update={"engine_version": "E09@5.4"})
    assert reg.p_correct("line_correct", other, {FEAT: 90}) is None


def test_bundle_keeps_statuses_apart_and_never_shows_native_as_probability() -> None:
    bundle = ScoreBundle(
        native_scores=[native(99.0)],
        ranking_score=99.0,
        p_correct=None,
        evidence_status="verified",
        decision_status="provisional",
    )
    assert display_probability(bundle) is None
    with pytest.raises(ValidationError):
        CalibratedP(value=1.2, target_event="line_correct", calibrator_version="x", bucket=B)
    with pytest.raises(ValidationError):
        ScoreBundle.model_validate(bundle.model_dump() | {"confidence": 0.99})
