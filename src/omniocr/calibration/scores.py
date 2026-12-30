"""Separated score semantics (FR-24.2).

* native scores stay on their original scale, typed by kind and granularity;
* ``ranking_score`` is ordinal and only defined within one scale;
* ``p_correct`` is a calibrated probability for a named target event, carrying calibrator version,
  bucket and fallback source - otherwise it is ``None``;
* evidence status and decision status travel separately.

There is deliberately no function that turns a native score into a probability."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ScoreKind = Literal["detection_prob", "recognition_score", "logprob", "layout_score", "field_semantic"]
TargetEvent = Literal["char_correct", "word_correct", "line_correct", "field_correct"]


class NativeScoreRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float
    scale: str
    granularity: Literal["char", "word", "line", "block", "field", "page"]
    kind: ScoreKind
    provider_fingerprint: str


class Bucket(BaseModel):
    """Applicability scope of a calibrator; any difference invalidates it (drift)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_version: str
    route: str
    language: str
    scenario: str
    schema_version: str | None = None


class CalibratedP(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: float = Field(ge=0.0, le=1.0)
    target_event: TargetEvent
    calibrator_version: str
    bucket: Bucket
    fallback_from: str | None = None  # weaker bucket that delegated to this calibrator


class ScoreBundle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    native_scores: list[NativeScoreRecord]
    ranking_score: float | None
    p_correct: CalibratedP | None
    evidence_status: Literal["verified", "unverified", "invalid", "missing"]
    decision_status: Literal["accepted", "provisional", "needs_review", "unreadable", "missing"]


def ranking_score(scores: Sequence[NativeScoreRecord], kind: ScoreKind, scale: str) -> float | None:
    """Ordinal score for sorting candidates of the *same* provider scale; mixed scales give ``None``."""
    vals = [s.value for s in scores if s.kind == kind]
    if not vals or any(s.scale != scale for s in scores if s.kind == kind):
        return None
    return min(vals)


class Calibrator(BaseModel):
    """A frozen monotone mapping (isotonic step table) from one feature to ``p_correct``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    target_event: TargetEvent
    bucket: Bucket
    feature: str  # e.g. "native:recognition_score:fixture_identity_0_1" or "agreement:independent"
    thresholds: tuple[float, ...]  # ascending upper edges
    probabilities: tuple[float, ...]  # non-decreasing, one per threshold
    frozen: bool = True
    fallback_for: tuple[str, ...] = ()  # weak buckets (scenario names) that may delegate here


class CalibrationRegistry:
    def __init__(self, calibrators: Sequence[Calibrator] = ()) -> None:
        self._c = list(calibrators)

    def p_correct(
        self, target: TargetEvent, bucket: Bucket, features: Mapping[str, float | None]
    ) -> CalibratedP | None:
        """Exact bucket first; a weak bucket may fall back only to a calibrator that declares it, with
        the same target and every other bucket key equal. Missing feature or no match gives ``None``."""
        exact = [c for c in self._c if c.frozen and c.target_event == target and c.bucket == bucket]
        fallback = [
            c
            for c in self._c
            if c.frozen
            and c.target_event == target
            and bucket.scenario in c.fallback_for
            and c.bucket.model_copy(update={"scenario": bucket.scenario}) == bucket
        ]
        for c, via in [(c, None) for c in exact] + [(c, bucket.scenario) for c in fallback]:
            x = features.get(c.feature)
            if x is None:
                continue
            p = _step(c, x)
            if p is None:
                continue
            return CalibratedP(
                value=p,
                target_event=target,
                calibrator_version=c.version,
                bucket=c.bucket,
                fallback_from=via,
            )
        return None


def _step(c: Calibrator, x: float) -> float | None:
    if len(c.thresholds) != len(c.probabilities) or not c.thresholds:
        return None
    if any(b < a for a, b in zip(c.probabilities, c.probabilities[1:], strict=False)):
        return None
    for edge, p in zip(c.thresholds, c.probabilities, strict=True):
        if x <= edge:
            return p
    return None  # outside the fitted range: no extrapolation


def display_probability(bundle: ScoreBundle) -> float | None:
    """What a UI may show as 'probability correct'. Native scores are never shown as such."""
    return bundle.p_correct.value if bundle.p_correct is not None else None
