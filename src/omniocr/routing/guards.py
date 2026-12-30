"""Compound-defect regression guard, harm attribution and rollback switches (FR-36.4).

For every named compound case, the enabled operator chain is compared with the original view on the
same input using a caller-supplied quality measure (higher is better). If the chain harms the case,
leave-one-out runs attribute the harm to the operator whose removal recovers the most, and the
switchboard turns that operator off for the case's bucket. Every decision keeps the before/after
numbers so the same comparison can be re-run."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

COMPOUNDS: dict[str, tuple[str, ...]] = {
    "seal+fade+glare": ("red_seal", "faded", "glare"),
    "vertical+bleed+gutter": ("vertical_text", "bleed_through", "gutter"),
    "crop+stretch+template": ("cropped", "anisotropic", "template_mismatch"),
    "dense+long+mixed_orientation": ("dense", "long_canvas", "mixed_orientation"),
    "transparent_mark+16bit": ("transparent_mark", "gray16"),
}

Image = NDArray[np.uint8]
Op = Callable[[Image], Image]
Measure = Callable[[Image], float]


@dataclass
class CaseResult:
    case_id: str
    compound: str
    baseline: float
    chain: float
    harmed: bool
    attribution: dict[str, float] = field(default_factory=dict)  # op -> recovery when removed
    blamed: str | None = None


@dataclass
class Switchboard:
    """Per-bucket operator enable flags with an append-only change log (the kill switch)."""

    enabled: dict[str, set[str]] = field(default_factory=dict)
    log: list[dict[str, object]] = field(default_factory=list)

    def ops_for(self, bucket: str, default: Sequence[str]) -> list[str]:
        on = self.enabled.get(bucket)
        return [o for o in default if on is None or o in on]

    def disable(self, bucket: str, op: str, default: Sequence[str], reason: str) -> None:
        cur = set(self.ops_for(bucket, default))
        cur.discard(op)
        self.enabled[bucket] = cur
        self.log.append({"bucket": bucket, "op": op, "action": "disable", "reason": reason})

    def restore(self, bucket: str) -> None:
        self.enabled.pop(bucket, None)
        self.log.append({"bucket": bucket, "action": "restore"})


def _run(img: Image, ops: Sequence[tuple[str, Op]]) -> Image:
    out = img
    for _, op in ops:
        out = op(out)
    return out


def evaluate_case(
    case_id: str,
    compound: str,
    img: Image,
    ops: Sequence[tuple[str, Op]],
    measure: Measure,
    tol: float = 1e-3,
) -> CaseResult:
    if compound not in COMPOUNDS:
        raise KeyError(f"unregistered compound {compound!r}")
    base = measure(img)
    full = measure(_run(img, ops))
    res = CaseResult(case_id, compound, base, full, harmed=full < base - tol)
    if res.harmed and ops:
        for i, (name, _) in enumerate(ops):
            loo = measure(_run(img, [o for j, o in enumerate(ops) if j != i]))
            res.attribution[name] = loo - full
        res.blamed = max(res.attribution, key=lambda k: (res.attribution[k], k))
    return res


def guard(
    cases: Sequence[tuple[str, str, Image]],
    ops: Sequence[tuple[str, Op]],
    measure: Measure,
    board: Switchboard,
) -> list[CaseResult]:
    """Evaluate each case with the bucket's enabled ops; disable blamed ops and re-check until the
    bucket no longer harms or no op is left (bounded by the number of ops)."""
    names = [n for n, _ in ops]
    results: list[CaseResult] = []
    for case_id, compound, img in cases:
        for _ in range(len(ops) + 1):
            active = [(n, f) for n, f in ops if n in board.ops_for(compound, names)]
            r = evaluate_case(case_id, compound, img, active, measure)
            if not r.harmed or r.blamed is None:
                break
            board.disable(compound, r.blamed, names, f"{case_id}: {r.baseline:.4f}->{r.chain:.4f}")
        results.append(r)
    return results
