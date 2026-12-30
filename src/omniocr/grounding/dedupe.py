"""FR-14.7: remove tile-overlap and hybrid-layer duplicates without erasing genuine repetitions.

Two items are the *same observation* only if they come from different sources (two tiles, or the
PDF text layer vs OCR), overlap in page space and carry matching text. Identical strings at
different positions — or two occurrences inside one source — are real repetitions and are kept.
Same place with disagreeing text is a conflict and both survive for reconciliation.
Inputs must already be back-projected into page coordinates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from omniocr.domain.geometry import Point, polygon_bbox
from omniocr.grounding.text_align import norm, sim

MIN_OVERLAP = 0.5
MIN_TEXT_SIM = 0.85
CONFLICT_OVERLAP = 0.7

SOURCE_PRIORITY = {"native_text_layer": 0, "ocr": 1}


@dataclass(frozen=True)
class TextItem:
    item_id: str
    page_index: int
    polygon: list[Point]
    text: str
    source: str  # e.g. "tile_3", "native_text_layer", "ocr"
    kind: Literal["tile", "layer"] = "tile"


@dataclass(frozen=True)
class DedupeResult:
    kept: list[TextItem]
    merged: list[tuple[str, str, str]]  # (kept_id, dropped_id, reason)
    conflicts: list[tuple[str, str]]


def overlap(a: list[Point], b: list[Point]) -> float:
    """Intersection over the smaller box (tile crops cut words, so IoU understates sameness)."""
    A, B = polygon_bbox(a), polygon_bbox(b)
    ix = max(0.0, min(A.xmax, B.xmax) - max(A.xmin, B.xmin))
    iy = max(0.0, min(A.ymax, B.ymax) - max(A.ymin, B.ymin))
    small = min(A.area, B.area)
    return ix * iy / small if small > 0 else 0.0


def _rank(it: TextItem) -> tuple[int, float, str]:
    b = polygon_bbox(it.polygon)
    return (SOURCE_PRIORITY.get(it.source, 2), -b.area, it.item_id)


def dedupe(items: list[TextItem]) -> DedupeResult:
    ordered = sorted(items, key=_rank)
    kept: list[TextItem] = []
    merged: list[tuple[str, str, str]] = []
    conflicts: list[tuple[str, str]] = []
    for it in ordered:
        dup_of: TextItem | None = None
        for k in kept:
            if k.page_index != it.page_index or k.source == it.source:
                continue
            ov = overlap(k.polygon, it.polygon)
            if ov < MIN_OVERLAP:
                continue
            a, b = norm(k.text), norm(it.text)
            if sim(a, b) >= MIN_TEXT_SIM or (len(b) >= 2 and b in a):
                dup_of = k
                break
            if ov >= CONFLICT_OVERLAP:
                conflicts.append((k.item_id, it.item_id))
        if dup_of is None:
            kept.append(it)
        else:
            reason = (
                "hybrid_layer_duplicate"
                if "native_text_layer" in (dup_of.source, it.source)
                else "tile_overlap"
            )
            merged.append((dup_of.item_id, it.item_id, reason))
    kept.sort(key=lambda x: (x.page_index, polygon_bbox(x.polygon).ymin, polygon_bbox(x.polygon).xmin))
    return DedupeResult(kept, merged, conflicts)
