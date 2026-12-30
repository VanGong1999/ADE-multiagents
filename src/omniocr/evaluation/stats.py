"""Paired, cluster-aware comparison statistics (FR-20.8, FR-36.5).

Documents are paired across conditions; resampling draws whole source groups so variants of one
document never count as independent evidence. A difference is only called significant when the 95%
interval excludes zero after Holm correction and enough clusters exist; otherwise it is reported as
inconclusive or insufficient evidence, never as a win.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

MIN_CLUSTERS = 5
MIN_BUCKET_PAGES = 30


@dataclass(frozen=True)
class Pair:
    doc_id: str
    cluster: str
    a: float
    b: float


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def paired_bootstrap(
    pairs: list[Pair], *, iterations: int = 2000, seed: int = 0, higher_is_better: bool = True
) -> dict[str, Any]:
    """Mean per-document difference ``b - a`` with a cluster bootstrap 95% CI and two-sided p-value."""
    if not pairs:
        return {
            "n_documents": 0,
            "n_clusters": 0,
            "status": "insufficient_evidence",
            "reason": "no paired documents",
        }
    clusters: dict[str, list[float]] = defaultdict(list)
    for p in pairs:
        clusters[p.cluster].append(p.b - p.a)
    keys = sorted(clusters)
    mean_a = _mean([p.a for p in pairs])
    mean_b = _mean([p.b for p in pairs])
    diff = mean_b - mean_a
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(iterations):
        draw = [clusters[keys[rng.randrange(len(keys))]] for _ in keys]
        vals = [v for c in draw for v in c]
        stats.append(_mean(vals))
    stats.sort()
    lo = stats[int(0.025 * (iterations - 1))]
    hi = stats[int(0.975 * (iterations - 1))]
    le = sum(1 for s in stats if s <= 0) / iterations
    ge = sum(1 for s in stats if s >= 0) / iterations
    p_value = min(1.0, 2 * min(le, ge))
    out: dict[str, Any] = {
        "n_documents": len(pairs),
        "n_clusters": len(keys),
        "mean_a": mean_a,
        "mean_b": mean_b,
        "absolute_change": diff,
        "relative_change": (diff / mean_a) if mean_a else None,
        "ci95": [lo, hi],
        "p_value": p_value,
        "iterations": iterations,
        "seed": seed,
        "higher_is_better": higher_is_better,
    }
    if len(keys) < MIN_CLUSTERS:
        out["status"] = "insufficient_evidence"
        out["reason"] = f"{len(keys)} source groups < {MIN_CLUSTERS}"
    elif lo == hi == 0:
        out["status"] = "no_difference"
    else:
        out["status"] = "pending_correction"
    return out


def holm(results: dict[str, dict[str, Any]], alpha: float = 0.05) -> dict[str, dict[str, Any]]:
    """Holm–Bonferroni over every comparison that reached a p-value; declared up front, applied to all."""
    tested = sorted(
        (k for k, r in results.items() if r.get("status") == "pending_correction"),
        key=lambda k: results[k]["p_value"],
    )
    m = len(tested)
    adj = 0.0
    for i, k in enumerate(tested):
        r = results[k]
        adj = max(adj, min(1.0, r["p_value"] * (m - i)))
        r["p_adjusted"] = adj
        better = r["absolute_change"] > 0 if r["higher_is_better"] else r["absolute_change"] < 0
        excludes_zero = r["ci95"][0] > 0 or r["ci95"][1] < 0
        if adj <= alpha and excludes_zero:
            r["status"] = "improved" if better else "regressed"
        else:
            r["status"] = "inconclusive"
        r["correction"] = {"method": "holm", "family_size": m, "alpha": alpha}
    return results


def strata_report(rows: list[dict[str, Any]], keys: list[str], metric: str) -> dict[str, Any]:
    """Per-stratum mean with sample sizes; buckets under the page floor are flagged, never dropped."""
    out: dict[str, Any] = {}
    for key in keys:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            vals = r.get(key)
            for v in vals if isinstance(vals, list) else [vals]:
                buckets[str(v)].append(r)
        out[key] = {}
        for b, items in sorted(buckets.items()):
            vals = [float(i[metric]) for i in items if i.get(metric) is not None]
            pages = sum(int(i.get("pages", 1)) for i in items)
            out[key][b] = {
                "documents": len(items),
                "pages": pages,
                "scored": len(vals),
                "mean": _mean(vals) if vals else None,
                "evidence": "sufficient" if pages >= MIN_BUCKET_PAGES else "insufficient_evidence",
            }
    return out


def percentiles(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"p50": None, "p95": None, "p99": None}
    xs = sorted(values)

    def q(p: float) -> float:
        i = p * (len(xs) - 1)
        lo, hi = int(i), min(int(i) + 1, len(xs) - 1)
        return xs[lo] + (xs[hi] - xs[lo]) * (i - lo)

    return {"p50": q(0.5), "p95": q(0.95), "p99": q(0.99)}
