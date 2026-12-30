"""Coverage ownership across independent sources (FR-36.3).

Each source (OCR lines, ink components, layout regions...) reports boxes. A source box not covered by
any selected line is a *gap*; absence in a single source never proves a region is empty, so a page is
only "empty" when every source that actually ran found nothing. ``first_ownership_deviation`` finds
where identical values were attached to the wrong row."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

Box = tuple[float, float, float, float]

MIN_COVER = 0.5
GLYPH_WIDTH = 0.6  # of the cross-line size: the narrowest gap that can hold a whole glyph


@dataclass
class SourceCoverage:
    source: str
    ran: bool
    boxes: int = 0
    covered: int = 0
    gaps: list[Box] = field(default_factory=list)


@dataclass
class CoverageReport:
    status: str  # "complete" | "gaps" | "empty" | "unknown"
    sources: list[SourceCoverage]
    gap_regions: list[Box]

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status,
            "gap_regions": [list(b) for b in self.gap_regions],
            "sources": [
                {
                    "source": s.source,
                    "ran": s.ran,
                    "boxes": s.boxes,
                    "covered": s.covered,
                    "gaps": len(s.gaps),
                }
                for s in self.sources
            ],
        }


def _area(b: Box) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _merged_intervals(intervals: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for lo, hi in sorted(intervals):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
        else:
            merged.append((lo, hi))
    return merged


def covered_fraction(box: Box, selected: Sequence[Box]) -> float:
    """Exact clipped union area; repeated/overlapping OCR boxes do not add evidence."""
    a = _area(box)
    if a <= 0:
        return 1.0
    events: dict[float, list[tuple[float, float, int]]] = {}
    for s in selected:
        x0, y0 = max(box[0], s[0]), max(box[1], s[1])
        x1, y1 = min(box[2], s[2]), min(box[3], s[3])
        if x0 < x1 and y0 < y1:
            events.setdefault(x0, []).append((y0, y1, 1))
            events.setdefault(x1, []).append((y0, y1, -1))
    active: dict[tuple[float, float], int] = {}
    area = 0.0
    prev = box[0]
    for x, changes in sorted(events.items()):
        area += (x - prev) * sum(hi - lo for lo, hi in _merged_intervals(list(active)))
        for y0, y1, delta in changes:
            key = (y0, y1)
            count = active.get(key, 0) + delta
            if count:
                active[key] = count
            else:
                del active[key]
        prev = x
    return min(1.0, area / a)


def end_residuals(box: Box, selected: Sequence[Box]) -> list[Box]:
    """Glyph-sized uncovered runs, including internal gaps and vertical column ends.

    The longer box axis supplies the reading direction; only boxes on the same row/column count.
    Small segmentation slack remains tolerated. The legacy function name is kept for callers.
    """
    axis = 1 if box[3] - box[1] > box[2] - box[0] else 0
    cross = 1 - axis
    size = box[cross + 2] - box[cross]
    if size <= 0:
        return []
    intervals = [
        (max(box[axis], s[axis]), min(box[axis + 2], s[axis + 2]))
        for s in selected
        if s[cross + 2] > s[cross]
        and min(box[cross + 2], s[cross + 2]) - max(box[cross], s[cross])
        >= 0.5 * min(size, s[cross + 2] - s[cross])
        and s[axis] < box[axis + 2]
        and s[axis + 2] > box[axis]
    ]
    if not intervals:
        return []
    out: list[Box] = []
    cursor = box[axis]
    for lo, hi in [*_merged_intervals(intervals), (box[axis + 2], box[axis + 2])]:
        if lo - cursor >= GLYPH_WIDTH * size:
            out.append((cursor, box[1], lo, box[3]) if axis == 0 else (box[0], cursor, box[2], lo))
        cursor = hi
    return out


def coverage_report(
    selected: Sequence[Box],
    sources: dict[str, Sequence[Box] | None],
    min_side_px: float = 0.0,
    *,
    truncated: bool = False,
) -> CoverageReport:
    """``sources[name] is None`` means the source did not run. Boxes smaller than ``min_side_px`` on
    either side (specks, rules) are ignored as non-text ink. A covered box still contributes its
    uncovered glyph-sized runs as gaps."""
    out: list[SourceCoverage] = []
    gaps: list[Box] = []
    for name in sorted(sources):
        boxes = sources[name]
        if boxes is None:
            out.append(SourceCoverage(name, ran=False))
            continue
        sc = SourceCoverage(name, ran=True)
        for b in boxes:
            if min(b[2] - b[0], b[3] - b[1]) < min_side_px:
                continue
            sc.boxes += 1
            if covered_fraction(b, selected) >= MIN_COVER:
                sc.covered += 1
                sc.gaps += end_residuals(b, selected)
            else:
                sc.gaps.append(b)
        gaps.extend(sc.gaps)
        out.append(sc)
    ran = [s for s in out if s.ran]
    if not ran or (truncated and not gaps):
        status = "unknown"
    elif not selected and all(s.boxes == 0 for s in ran):
        status = "empty" if len(ran) >= 2 and len(ran) == len(out) else "unknown"
    else:
        status = "gaps" if gaps else "complete"
    return CoverageReport(status, out, _merge(gaps))


def _merge(boxes: list[Box], gap: float = 8.0) -> list[Box]:
    merged: list[Box] = []
    for b in sorted(boxes, key=lambda b: (b[1], b[0])):
        for i, m in enumerate(merged):
            if b[0] <= m[2] + gap and b[2] >= m[0] - gap and b[1] <= m[3] + gap and b[3] >= m[1] - gap:
                merged[i] = (min(m[0], b[0]), min(m[1], b[1]), max(m[2], b[2]), max(m[3], b[3]))
                break
        else:
            merged.append(b)
    return merged


def first_ownership_deviation(
    expected: Sequence[Sequence[str]], observed: Sequence[Sequence[str]]
) -> tuple[int, int, str] | None:
    """First (row, col, value) where ``observed`` holds the right value in the wrong place — e.g. an
    amount that also occurs in the expected table but on another row. Values only compared verbatim."""
    present = {v for row in expected for v in row if v}
    for r, row in enumerate(observed):
        exp_row = expected[r] if r < len(expected) else []
        for c, v in enumerate(row):
            want = exp_row[c] if c < len(exp_row) else None
            if v and v != want and v in present:
                return r, c, v
    return None
