"""Plan and account for coverage gaps separately from field and structure checks."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import replace
from typing import Any

from omniocr.repair.actions import Capabilities, RepairAction, cascade
from omniocr.repair.diagnose import Diagnosis


def gap_coverage(diagnoses: Sequence[Diagnosis], records: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Count each region once. A withheld action or human handoff is not a reread."""
    targets = {d.diagnosis_id: d.page_index for d in diagnoses if d.kind == "missing_region"}
    if not targets:
        return None
    totals = Counter(targets.values())
    attempts: Counter[str] = Counter()
    recovered: set[str] = set()
    for record in records:
        key = record["diagnosis_id"]
        if key in targets and record["status"] not in {"skipped", "handed_to_human"}:
            attempts[key] += 1
            if record["status"] == "accepted":
                recovered.add(key)
    pages = {
        index: dict(page_index=index, total=count, tried=0, recovered=0, retried=0, recovered_on_retry=0)
        for index, count in sorted(totals.items())
    }
    for key, count in attempts.items():
        page = pages[targets[key]]
        page["tried"] += 1
        page["retried"] += int(count > 1)
        page["recovered"] += int(key in recovered)
        page["recovered_on_retry"] += int(count > 1 and key in recovered)
    return {"pages": list(pages.values())}


GAP_POLICY = "local-contract-gaps-v1"


def prioritize_gaps(ranked: Sequence[Diagnosis], field_atoms: set[str]) -> list[Diagnosis]:
    """Reorder only the ordinary gap slots. Keep all critical and structural decisions in place."""
    bands: dict[int, list[tuple[float, float, float, float]]] = {}
    for d in ranked:
        if d.kind in ("price_band", "date_band") and d.region:
            bands.setdefault(d.page_index, []).append(d.region)

    def priority(d: Diagnosis) -> int:
        if not field_atoms.isdisjoint(d.atom_ids):
            return 0
        if not d.region:
            return 4
        x, y, r, b = d.region
        if any(
            min(b, band[3]) > max(y, band[1]) and min(r, band[2]) > max(x, band[0])
            for band in bands.get(d.page_index, ())
        ):
            return 0
        if d.atom_ids:
            return 1
        # Isolated rule-like marks are weak leads. Retain them and their fallback
        # for documents with remaining capacity, including vertical writing.
        if b - y > 3 * (r - x):
            return 4
        return 2 if r - x >= 3 * (b - y) else 3

    slots = [
        i
        for i, d in enumerate(ranked)
        if d.kind == "missing_region" and not d.critical_field and d.severity == "high"
    ]
    result = list(ranked)
    ordered = sorted((ranked[i] for i in slots), key=priority)
    for i, d in zip(slots, ordered, strict=True):
        result[i] = replace(d, evidence={**d.evidence, "gap_priority": priority(d)})
    return result


def dispatch_groups(
    ranked: Sequence[Diagnosis], caps: Capabilities, used: set[str | None], *, withheld: bool
) -> Iterator[tuple[Diagnosis, list[RepairAction]]]:
    """Preserve full cascades for cited/anchored rows. Spread scans across isolated gaps first."""
    deferred = []
    for d in ranked:
        actions = [] if withheld else cascade(d, caps, used)
        if d.kind == "missing_region" and "gap_priority" in d.evidence:
            actions = [replace(a, policy_version=GAP_POLICY) for a in actions]
            if d.evidence["gap_priority"] >= 2:
                cut = next((i for i, a in enumerate(actions) if a.kind == "roi_variant_recognize"), None)
                if cut is not None and any(a.kind == "roi_recognize" for a in actions[:cut]):
                    deferred.append((d, actions[cut:]))
                    actions = actions[:cut]
        yield d, actions
    yield from deferred
