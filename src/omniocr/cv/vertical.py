"""Vertical stacked labels (P4-F8): 全电发票 section cues such as 购买方信息, one upright glyph per row.

A horizontal-line engine reads such a column as unrelated one-glyph lines (or merges a glyph into the text
beside it). :func:`restack` checks that the ink in an ROI really is one tightly pitched column of roughly
square glyphs and lays the glyphs out left to right on a white strip. Each glyph keeps a slot
``(strip_x0, strip_x1, x0, y0, x1, y1)`` naming its exact source box, so a box the engine reports on the
strip maps back to the union of the source glyph boxes it overlaps - a piecewise translation, no
resampling and no invented geometry."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from omniocr.grounding.vertical import PROJECTION_VERSION as PROJECTION_VERSION
from omniocr.grounding.vertical import Slot
from omniocr.grounding.vertical import map_back as map_back

RULE_FRACTION = 0.6  # a row/column inked over this share of the ROI is a ruling, not a glyph
MAX_GLYPH_ASPECT = 1.35  # a glyph band no taller than this many column widths
MAX_PITCH_GAP = 0.6  # inter-glyph white rows above this share of the glyph size: not one stacked label
MIN_GLYPHS = 3
MAX_GLYPHS = 40


@dataclass(frozen=True)
class Restacked:
    strip: NDArray[np.uint8]
    slots: list[Slot]


def _runs(on: NDArray[np.bool_]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    start = None
    for i, v in enumerate(on.tolist()):
        if v and start is None:
            start = i
        elif not v and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(on)))
    return out


def _glyphs(bands: list[tuple[int, int]], size: int) -> list[tuple[int, int]]:
    """Group ink bands into glyphs (息 = 自 over 心; the dot of 方 is a band of its own) by the partition
    whose glyphs are closest to square, so a part is never glued to its neighbour above. A band group
    taller than ``MAX_GLYPH_ASPECT`` widths is not one glyph."""
    n = len(bands)
    best: list[tuple[float, int]] = [(0.0, -1)] + [(float("inf"), -1)] * n
    for j in range(1, n + 1):
        for i in range(j - 1, -1, -1):
            h = bands[j - 1][1] - bands[i][0]
            if h > MAX_GLYPH_ASPECT * size:
                break
            cost = best[i][0] + (h - size) ** 2
            if cost < best[j][0]:
                best[j] = (cost, i)
    if best[n][0] == float("inf"):
        return []
    out: list[tuple[int, int]] = []
    j = n
    while j > 0:
        i = best[j][1]
        out.append((bands[i][0], bands[j - 1][1]))
        j = i
    return out[::-1]


def restack(gray: NDArray[np.uint8]) -> Restacked | str:
    """The restacked strip, or the reason the ROI is not a single vertical stack of glyphs."""
    from omniocr.cv.base import ink_mask

    h, w = gray.shape[:2]
    if h < 8 or w < 4:
        return "roi_too_small"
    ink = ink_mask(gray).copy()
    ink[:, ink.sum(axis=0) > RULE_FRACTION * h] = False
    ink[ink.sum(axis=1) > RULE_FRACTION * w, :] = False
    cols = _runs(ink.any(axis=0))
    if not cols:
        return "no_ink"
    x0, x1 = max(cols, key=lambda r: int(ink[:, r[0] : r[1]].sum()))
    column = ink[:, x0:x1]
    size = x1 - x0
    glyphs = _glyphs(_runs(column.any(axis=1)), size)
    if not MIN_GLYPHS <= len(glyphs) <= MAX_GLYPHS:
        return "not_vertical_stack"
    heights = sorted(g[1] - g[0] for g in glyphs)
    unit = max(heights[len(heights) // 2], size)
    if any(b[0] - a[1] > MAX_PITCH_GAP * unit for a, b in zip(glyphs, glyphs[1:], strict=False)):
        return "not_vertical_stack"
    if size > 1.6 * heights[len(heights) // 2]:
        return "not_vertical_stack"
    pad, gap = max(2, unit // 3), max(1, unit // 8)
    boxes: list[tuple[int, int, int, int]] = []
    for gy0, gy1 in glyphs:
        xs = np.flatnonzero(column[gy0:gy1].any(axis=0))
        boxes.append((x0 + int(xs[0]), gy0, x0 + int(xs[-1]) + 1, gy1))
    strip_h = max(b[3] - b[1] for b in boxes) + 2 * pad
    strip_w = sum(b[2] - b[0] for b in boxes) + gap * (len(boxes) - 1) + 2 * pad
    strip = np.full((strip_h, strip_w), 255, dtype=np.uint8)
    slots: list[Slot] = []
    sx = pad
    for bx0, by0, bx1, by1 in boxes:
        gw, gh = bx1 - bx0, by1 - by0
        top = pad + (strip_h - 2 * pad - gh) // 2
        strip[top : top + gh, sx : sx + gw] = gray[by0:by1, bx0:bx1]
        slots.append((sx, sx + gw, bx0, by0, bx1, by1))
        sx += gw + gap
    return Restacked(strip, slots)
