"""Region graph per page (FR-04 P0/P1).

Regions carry a closed type, optional confidence (``None`` when the source gives none), hierarchy via
``parent_id``, source and a polygon in render pixels - or ``None`` with ``localization="unlocalized"``
(never a guessed box). Reading order is a set of edges; ``reading_order()`` topologically sorts them
and, on a cycle, degrades to a geometric XY-cut order with an explicit flag."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

RegionType = Literal[
    "title",
    "heading",
    "paragraph",
    "line",
    "list",
    "table",
    "cell",
    "formula",
    "figure",
    "caption",
    "header",
    "footer",
    "page_number",
    "stamp",
    "signature",
    "code",
    "unknown",
]
REGION_TYPES: frozenset[str] = frozenset(RegionType.__args__)  # type: ignore[attr-defined]

Box = tuple[float, float, float, float]

# Higher wins a conflict on the same area. Layout engines outrank CV/heuristics (CV is auxiliary only).
SOURCE_PRIORITY = {"layout_engine": 3, "native_structure": 2, "cv_aux": 1, "heuristic": 0}


@dataclass
class LayoutRegion:
    region_id: str
    page_index: int
    type: str
    box: Box | None
    source: str
    confidence: float | None = None
    parent_id: str | None = None
    atom_ids: list[str] = field(default_factory=list)
    alternatives: list[dict[str, object]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.type not in REGION_TYPES:
            raise ValueError(f"unknown region type {self.type!r}")
        if self.source not in SOURCE_PRIORITY:
            raise ValueError(f"unknown layout source {self.source!r}")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be within [0, 1] or None")

    @property
    def localization(self) -> str:
        return "native" if self.box is not None else "unlocalized"

    def to_json(self) -> dict[str, object]:
        return {
            "region_id": self.region_id,
            "page_index": self.page_index,
            "type": self.type,
            "polygon": None
            if self.box is None
            else [
                [self.box[0], self.box[1]],
                [self.box[2], self.box[1]],
                [self.box[2], self.box[3]],
                [self.box[0], self.box[3]],
            ],
            "localization": self.localization,
            "source": self.source,
            "confidence": self.confidence,
            "parent_id": self.parent_id,
            "atom_ids": self.atom_ids,
            "alternatives": self.alternatives,
            "flags": self.flags,
        }


@dataclass
class RegionGraph:
    page_index: int
    regions: list[LayoutRegion]
    edges: list[tuple[str, str]] = field(default_factory=list)  # reading order: a before b
    flags: list[str] = field(default_factory=list)

    def reading_order(self) -> list[str]:
        ids = [r.region_id for r in self.regions if r.parent_id is None]
        known = set(ids)
        indeg = dict.fromkeys(ids, 0)
        out: dict[str, list[str]] = {i: [] for i in ids}
        for a, b in self.edges:
            if a in known and b in known and a != b:
                out[a].append(b)
                indeg[b] += 1
        geo = {
            rid: i for i, rid in enumerate(xy_cut_order([r for r in self.regions if r.region_id in known]))
        }
        ready = sorted((i for i in ids if indeg[i] == 0), key=lambda i: geo[i])
        order: list[str] = []
        while ready:
            cur = ready.pop(0)
            order.append(cur)
            for nxt in out[cur]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    ready.append(nxt)
                    ready.sort(key=lambda i: geo[i])
        if len(order) != len(ids):
            if "reading_order_cycle" not in self.flags:
                self.flags.append("reading_order_cycle")
            return sorted(ids, key=lambda i: geo[i])
        return order

    def to_json(self) -> dict[str, object]:
        return {
            "page_index": self.page_index,
            "regions": [r.to_json() for r in self.regions],
            "edges": [list(e) for e in self.edges],
            "reading_order": self.reading_order(),
            "flags": self.flags,
        }


# ----------------------------------------------------------------------------- XY-cut


def xy_cut_order(regions: Sequence[LayoutRegion], min_gap: float = 12.0, max_depth: int = 64) -> list[str]:
    """Recursive XY-cut: cut at the single widest gap (>= ``min_gap``) on either axis, preferring a
    vertical cut (columns) on ties, and recurse. Unlocalized regions keep input order at the end.
    Depth is bounded; past it, regions fall back to top-left order."""
    boxed = [r for r in regions if r.box is not None]
    rest = [r.region_id for r in regions if r.box is None]

    def cut(items: list[LayoutRegion], depth: int) -> list[LayoutRegion]:
        if len(items) <= 1 or depth >= max_depth:
            return sorted(items, key=lambda r: (_b(r)[1], _b(r)[0]))
        best: tuple[float, int, list[LayoutRegion], list[LayoutRegion]] | None = None
        for axis in (0, 1):  # 0: vertical gap -> columns; 1: horizontal gap -> rows
            g = _widest_gap(items, axis)
            if g is not None and g[0] >= min_gap and (best is None or g[0] > best[0]):
                best = (g[0], axis, g[1], g[2])
        if best is None:
            return sorted(items, key=lambda r: (_b(r)[1], _b(r)[0]))
        return cut(best[2], depth + 1) + cut(best[3], depth + 1)

    return [r.region_id for r in cut(boxed, 0)] + rest


def _b(r: LayoutRegion) -> Box:
    assert r.box is not None
    return r.box


def _widest_gap(
    items: list[LayoutRegion], axis: int
) -> tuple[float, list[LayoutRegion], list[LayoutRegion]] | None:
    lo, hi = (0, 2) if axis == 0 else (1, 3)
    spans = sorted(items, key=lambda r: (_b(r)[lo], r.region_id))
    reach = _b(spans[0])[hi]
    best: tuple[float, int] | None = None
    for i, r in enumerate(spans[1:], start=1):
        gap = _b(r)[lo] - reach
        if gap > 0 and (best is None or gap > best[0]):
            best = (gap, i)
        reach = max(reach, _b(r)[hi])
    if best is None:
        return None
    return best[0], spans[: best[1]], spans[best[1] :]


# ----------------------------------------------------------------------------- merging sources


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a: Box, b: Box) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def iou(a: Box, b: Box) -> float:
    i = _inter(a, b)
    u = _area(a) + _area(b) - i
    return i / u if u > 0 else 0.0


def merge_sources(page_index: int, regions: Sequence[LayoutRegion], same_iou: float = 0.6) -> RegionGraph:
    """Resolve overlaps across sources: same area (IoU >= ``same_iou``) keeps the higher-priority
    source and records the loser's type as an alternative (``type_conflict`` when types differ);
    containment assigns ``parent_id``. Nothing is dropped silently."""
    ranked = sorted(regions, key=lambda r: (-SOURCE_PRIORITY[r.source], r.region_id))
    kept: list[LayoutRegion] = []
    for r in ranked:
        dup = next(
            (k for k in kept if r.box is not None and k.box is not None and iou(r.box, k.box) >= same_iou),
            None,
        )
        if dup is None:
            kept.append(r)
            continue
        dup.alternatives.append({"type": r.type, "source": r.source, "confidence": r.confidence})
        dup.atom_ids = sorted(set(dup.atom_ids) | set(r.atom_ids))
        if r.type != dup.type and "type_conflict" not in dup.flags:
            dup.flags.append("type_conflict")
    for child in kept:
        if child.box is None or child.parent_id is not None:
            continue
        parents = [
            p
            for p in kept
            if p is not child
            and p.box is not None
            and _area(p.box) > _area(child.box)
            and _inter(p.box, child.box) >= 0.9 * _area(child.box)
        ]
        if parents:
            child.parent_id = min(parents, key=lambda p: _area(_b(p))).region_id
    return RegionGraph(page_index, kept)
