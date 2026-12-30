"""Ruled table geometry (FR-18.3 input): grids, merged cells and their boxes, from rule lines only.

Rules are isolated with long morphological openings, grouped into connected grids, and each grid's rule
positions define base cells. Adjacent base cells merge when the rule segment between them is absent;
a merged group must be a rectangle, otherwise the group is kept as base cells and the table is marked
irregular. No text is read here; reconcile assigns OCR lines to cells afterwards. Tables without vertical
rules (three-line tables) are not ruled tables and are left to the lineless path."""

from __future__ import annotations

from dataclasses import replace

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.base import binary_ink, u8
from omniocr.domain.table_grid import GridCell, TableGrid

MAX_TABLES = 20
MAX_ROWS = 400
MAX_COLS = 60
MIN_GAP_PX = 6
SEGMENT_PRESENT = 0.6


def _runs(profile: NDArray[np.float64], threshold: float) -> list[int]:
    on = profile >= threshold
    out: list[int] = []
    i = 0
    while i < len(on):
        if on[i]:
            j = i
            while j < len(on) and on[j]:
                j += 1
            out.append((i + j - 1) // 2)
            i = j
        else:
            i += 1
    merged: list[int] = []
    for p in out:
        if merged and p - merged[-1] < MIN_GAP_PX:
            merged[-1] = (merged[-1] + p) // 2
        else:
            merged.append(p)
    return merged


def _present(mask: NDArray[np.uint8], horizontal: bool, at: int, lo: int, hi: int) -> bool:
    """Share of the boundary segment [lo, hi) covered by rule pixels within ±2 px of ``at``."""
    pad = max(2, (hi - lo) // 10)
    lo, hi = lo + pad, hi - pad
    if hi <= lo:
        return True
    if horizontal:
        band = mask[max(0, at - 2) : at + 3, lo:hi]
        covered = band.any(axis=0)
    else:
        band = mask[lo:hi, max(0, at - 2) : at + 3]
        covered = band.any(axis=1)
    return bool(covered.size) and float(covered.mean()) >= SEGMENT_PRESENT


def _grid(hz: NDArray[np.uint8], vt: NDArray[np.uint8], x: int, y: int) -> TableGrid | None:
    rows = _runs(hz.sum(axis=1).astype(np.float64), 0.1 * hz.shape[1])
    cols = _runs(vt.sum(axis=0).astype(np.float64), 0.1 * vt.shape[0])
    if len(rows) < 2 or len(cols) < 2:
        return None
    notes: list[str] = []
    if len(rows) - 1 > MAX_ROWS or len(cols) - 1 > MAX_COLS:
        return None
    nr, nc = len(rows) - 1, len(cols) - 1
    parent = list(range(nr * nc))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    for r in range(nr):
        for c in range(nc):
            if c + 1 < nc and not _present(vt, False, cols[c + 1], rows[r], rows[r + 1]):
                union(r * nc + c, r * nc + c + 1)
            if r + 1 < nr and not _present(hz, True, rows[r + 1], cols[c], cols[c + 1]):
                union(r * nc + c, (r + 1) * nc + c)
    groups: dict[int, list[tuple[int, int]]] = {}
    for r in range(nr):
        for c in range(nc):
            groups.setdefault(find(r * nc + c), []).append((r, c))
    cells: list[GridCell] = []
    irregular = False
    for members in groups.values():
        r0, r1 = min(m[0] for m in members), max(m[0] for m in members)
        c0, c1 = min(m[1] for m in members), max(m[1] for m in members)
        if len(members) != (r1 - r0 + 1) * (c1 - c0 + 1):
            irregular = True
            for r, c in members:
                cells.append(
                    GridCell(r, c, 1, 1, (x + cols[c], y + rows[r], x + cols[c + 1], y + rows[r + 1]))
                )
            continue
        box = (x + cols[c0], y + rows[r0], x + cols[c1 + 1], y + rows[r1 + 1])
        cells.append(GridCell(r0, c0, r1 - r0 + 1, c1 - c0 + 1, box))
    if irregular:
        notes.append("NON_RECTANGULAR_MERGE")
    cells.sort(key=lambda c: (c.row, c.col))
    return TableGrid(
        (x + cols[0], y + rows[0], x + cols[-1], y + rows[-1]),
        [y + r for r in rows],
        [x + c for c in cols],
        cells,
        irregular,
        notes,
    )


def _interior_ink(mask: NDArray[np.uint8], cell: GridCell) -> bool:
    """Veto an empty-cell claim when a small glyph evades word segmentation.

    Stay clear of the four rules and require ink in both dimensions. This is
    only an occupancy signal and cannot provide a reading or a character box.
    """
    x0, y0, x1, y1 = cell.box
    inset = max(3, min(8, (y1 - y0) // 10))
    tile = mask[y0 + inset : y1 - inset, x0 + inset : x1 - inset]
    if tile.size < 16 or cv2.countNonZero(tile) < 12:
        return False
    _, _, w, h = cv2.boundingRect(tile)
    return w >= 3 and h >= 5


def detect_ruled_tables(gray: NDArray[np.uint8]) -> list[TableGrid]:
    return ruled_tables_from_mask(binary_ink(gray))


def ruled_tables_from_mask(m: NDArray[np.uint8]) -> list[TableGrid]:
    """Detect grids on a 0/1 foreground mask in the same pixel space as the page thumbnail."""
    h, w = m.shape[:2]
    hz = u8(
        cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 40), 1)))
    )
    vt = u8(
        cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 60))))
    )
    both = cv2.dilate(hz | vt, np.ones((3, 3), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(both, connectivity=8)
    comps = sorted(
        (tuple(int(v) for v in stats[i][:4]) for i in range(1, n)),
        key=lambda b: (b[1], b[0]),
    )
    out: list[TableGrid] = []
    for x, y, bw, bh in comps:
        if bw < max(40, w // 10) or bh < 20:
            continue
        g = _grid(hz[y : y + bh, x : x + bw], vt[y : y + bh, x : x + bw], x, y)
        if g is not None:
            g.cells = [replace(c, interior_ink=_interior_ink(m, c)) for c in g.cells]
            out.append(g)
        if len(out) >= MAX_TABLES:
            break
    return out
