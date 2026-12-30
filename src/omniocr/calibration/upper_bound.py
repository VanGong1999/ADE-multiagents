"""Finite-sample risk bounds and the selective-acceptance gate (FR-24.3, G13).

* ``clopper_pearson_upper`` is the exact one-sided binomial bound (zero failures reduces to
  ``1 - alpha**(1/n)``; 0/598 gives <= 0.005 at 95 %).
* Correlated fields: ``cluster_upper`` uses the document as the sampling unit with worst-case
  intra-document correlation and converts the document-failure bound to a per-field bound with the
  factor ``max_size / mean_size`` (valid because errors per document <= its size).
* Splits are by source group; a group can only be in one of dev / calibration / test.
* The gate refuses unless a frozen record matches the current bucket exactly and its *test* bound is
  within target; anything else keeps auto-acceptance off with a reason. A record measured under a
  product or evaluator ref that is no longer active (FR-31.4 rollout) is stale."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from omniocr.calibration.scores import Bucket


def _log_binom_cdf(k: int, n: int, p: float) -> float:
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 0.0 if k >= n else -math.inf
    lp, lq = math.log(p), math.log1p(-p)
    terms = [
        math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * lp + (n - i) * lq
        for i in range(k + 1)
    ]
    m = max(terms)
    return m + math.log(sum(math.exp(t - m) for t in terms))


def clopper_pearson_upper(k: int, n: int, alpha: float = 0.05) -> float:
    """Smallest p with P(X <= k | n, p) <= alpha (one-sided upper bound)."""
    if n <= 0:
        return 1.0
    if not 0 <= k <= n:
        raise ValueError("need 0 <= k <= n")
    if k == n:
        return 1.0
    if k == 0:
        return 1.0 - math.pow(alpha, 1.0 / n)
    lo, hi, la = 0.0, 1.0, math.log(alpha)
    for _ in range(200):
        mid = (lo + hi) / 2
        if _log_binom_cdf(k, n, mid) > la:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return hi


def min_n_zero_failures(target: float, alpha: float = 0.05) -> int:
    return math.ceil(math.log(alpha) / math.log(1.0 - target))


@dataclass(frozen=True)
class ClusterBound:
    clusters: int
    failed_clusters: int
    fields: int
    errors: int
    doc_upper: float
    field_upper: float
    method: str = "cluster_cp_worst_case_icc"


def cluster_upper(clusters: Sequence[tuple[int, int]], alpha: float = 0.05) -> ClusterBound:
    """``clusters`` holds (errors, fields) per independent document/source unit."""
    sizes = [n for _, n in clusters if n > 0]
    if not sizes:
        return ClusterBound(0, 0, 0, 0, 1.0, 1.0)
    failed = sum(1 for e, n in clusters if n > 0 and e > 0)
    doc = clopper_pearson_upper(failed, len(sizes), alpha)
    factor = max(sizes) / (sum(sizes) / len(sizes))
    return ClusterBound(
        len(sizes),
        failed,
        sum(sizes),
        sum(e for e, _ in clusters),
        doc,
        min(1.0, doc * factor),
    )


def split_by_source_group[T](
    items: Iterable[T],
    group_of: Callable[[T], str],
    ratios: tuple[float, float, float] = (0.2, 0.4, 0.4),
    salt: str = "omniocr-split-v1",
) -> dict[str, list[T]]:
    """Deterministic dev/calibration/test assignment by hashing the source group, never the item."""
    if abs(sum(ratios) - 1.0) > 1e-9 or any(r < 0 for r in ratios):
        raise ValueError("ratios must be non-negative and sum to 1")
    out: dict[str, list[T]] = {"dev": [], "calibration": [], "test": []}
    for it in items:
        h = int(hashlib.sha256(f"{salt}|{group_of(it)}".encode()).hexdigest()[:12], 16) / 16**12
        name = "dev" if h < ratios[0] else "calibration" if h < ratios[0] + ratios[1] else "test"
        out[name].append(it)
    return out


@dataclass(frozen=True)
class CalibrationRecord:
    calibrator_version: str
    target_event: str
    bucket: Bucket
    frozen: bool
    dev_groups: frozenset[str]
    calibration_groups: frozenset[str]
    test_groups: frozenset[str]
    test_clusters: tuple[tuple[int, int], ...]  # (errors, accepted fields) per test document
    preregistered_coverage: float | None = None  # G3 coverage target reported alongside
    bound_to: frozenset[str] = frozenset()  # product/evaluator refs the record was measured under


@dataclass
class GateDecision:
    allowed: bool
    reasons: list[str]
    bound: ClusterBound | None = None
    drift: list[str] = field(default_factory=list)


def drift(record: Bucket, current: Bucket) -> list[str]:
    a, b = record.model_dump(), current.model_dump()
    return sorted(k for k in a if a[k] != b[k])


def acceptance_gate(
    record: CalibrationRecord | None,
    current: Bucket,
    target_event: str = "field_correct",
    max_error: float = 0.005,
    alpha: float = 0.05,
    active_refs: frozenset[str] | None = None,
) -> GateDecision:
    if record is None:
        return GateDecision(False, ["no_calibration_record"])
    reasons: list[str] = []
    if active_refs is not None:
        reasons += [f"calibration_stale:{r}" for r in sorted(record.bound_to - active_refs)]
    if not record.frozen:
        reasons.append("calibrator_not_frozen")
    if record.target_event != target_event:
        reasons.append("target_mismatch")
    groups = [record.dev_groups, record.calibration_groups, record.test_groups]
    if any(a & b for i, a in enumerate(groups) for b in groups[i + 1 :]):
        reasons.append("source_group_leakage")
    if not record.test_groups:
        reasons.append("no_test_split")
    d = drift(record.bucket, current)
    if d:
        reasons.append("drift:" + ",".join(d))
    bound = cluster_upper(record.test_clusters, alpha)
    if bound.field_upper > max_error:
        reasons.append(f"risk_bound_exceeds_target:{bound.field_upper:.4f}>{max_error}")
    if record.preregistered_coverage is None:
        reasons.append("coverage_not_reported")
    return GateDecision(not reasons, reasons, bound, d)
