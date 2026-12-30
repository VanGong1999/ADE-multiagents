"""Judge calibration statistics (FR-20.5): weighted Cohen's kappa between two raters on an ordinal scale
and position bias with an exact binomial test. Running it on real data needs a pre-drawn double-rated
human sample (A2); without one the calibration status is NOT_RUN, never a default agreement."""

from __future__ import annotations

from collections.abc import Sequence
from math import comb
from typing import Any, Literal


def weighted_kappa(
    a: Sequence[int], b: Sequence[int], k: int, weights: Literal["linear", "quadratic"] = "quadratic"
) -> float | None:
    """Ratings are category indices 0..k-1. ``None`` when undefined (no items or no expected
    disagreement, i.e. both raters use a single category)."""
    if len(a) != len(b):
        raise ValueError("rating lists differ in length")
    n = len(a)
    if n == 0 or k < 2:
        return None
    if any(not 0 <= x < k for x in (*a, *b)):
        raise ValueError("rating outside the scale")

    def w(i: int, j: int) -> float:
        d = abs(i - j) / (k - 1)
        return d * d if weights == "quadratic" else d

    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b, strict=True):
        obs[x][y] += 1 / n
    ra = [sum(obs[i]) for i in range(k)]
    rb = [sum(obs[i][j] for i in range(k)) for j in range(k)]
    num = sum(w(i, j) * obs[i][j] for i in range(k) for j in range(k))
    den = sum(w(i, j) * ra[i] * rb[j] for i in range(k) for j in range(k))
    if den == 0:
        return None
    return 1 - num / den


def binomial_two_sided(successes: int, n: int, p: float = 0.5) -> float:
    """Exact two-sided p-value (sum of outcomes no more likely than the observed one)."""
    if n == 0:
        return 1.0
    probs = [comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(n + 1)]
    obs = probs[successes]
    return min(1.0, sum(q for q in probs if q <= obs * (1 + 1e-9)))


def position_bias(first_wins: int, decisive: int, alpha: float = 0.05) -> dict[str, Any]:
    """Whether the first-shown output wins more or less often than chance among decisive verdicts."""
    if decisive == 0:
        return {"decisive": 0, "first_share": None, "p_value": None, "biased": None}
    pv = binomial_two_sided(first_wins, decisive)
    return {"decisive": decisive, "first_share": first_wins / decisive, "p_value": pv, "biased": pv < alpha}


def calibration(
    human: Sequence[int] | None, judge: Sequence[int] | None, k: int, min_items: int = 50
) -> dict[str, Any]:
    if not human or not judge:
        return {"status": "NOT_RUN", "reason": "no pre-drawn double-rated human sample", "kappa": None}
    kappa = weighted_kappa(human, judge, k)
    return {
        "status": "insufficient" if len(human) < min_items else "measured",
        "items": len(human),
        "kappa_quadratic": kappa,
    }
