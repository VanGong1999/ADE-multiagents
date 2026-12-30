"""CV02 small-angle correction. The source page is immutable; only accepted variants are returned."""

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.base import ink_mask, luma
from omniocr.cv.geometry_ops import Deskew, _profile_score, _small
from omniocr.domain.deskew import MAX_ANGLE, MAX_RESIDUAL, MIN_ANGLE, MIN_GAIN, DeskewProbe
from omniocr.domain.geometry import rotate


def _supported(gray: NDArray[np.uint8]) -> bool:
    # A single frame edge or a diagonal rule is not evidence of skewed text.
    small, _ = _small(gray, 1100)
    mask = ink_mask(small).astype(np.uint8)
    if not 0.001 <= mask.mean() <= 0.32:
        return False
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n > 30_000:
        return False
    components = stats[1:]
    widths, heights = components[:, 2], components[:, 3]
    text = components[(heights >= 5) & (heights <= 80) & (widths >= 2) & (widths <= 100)]
    if len(text) < 30:
        return False
    # Require actual ink across multiple bands. Empty page borders do not count.
    return bool(np.ptp(text[:, 1]) > max(30, 3 * np.median(text[:, 3])) and np.ptp(text[:, 0]) > 60)


def warp(bgr: NDArray[np.uint8], angle: float) -> NDArray[np.uint8]:
    """Apply the exact same edge-coordinate mapping to the reference and OCR rasters."""
    h, w = bgr.shape[:2]
    t = rotate(angle, (w, h))
    nw, nh = t.dst_size
    # OpenCV uses centre coordinates; our transforms map the top-left pixel edge.
    m = t.as_array()
    pixel = m[:2].copy()
    pixel[:, 2] += pixel[:, :2] @ np.array([0.5, 0.5]) - 0.5
    out = cv2.warpAffine(bgr, pixel, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))
    return out.astype(np.uint8, copy=False)


def correct(bgr: NDArray[np.uint8], limit: int) -> tuple[NDArray[np.uint8], DeskewProbe]:
    h, w = bgr.shape[:2]
    gray = luma(bgr)
    if min(h, w) < 100 or max(h, w) > 20 * min(h, w) or not _supported(gray):
        return bgr, DeskewProbe(width=w, height=h, reason="sparse")
    operator = Deskew()
    estimate, gain = operator.estimate(gray)
    if estimate is None:
        return bgr, DeskewProbe(width=w, height=h, reason="sparse")
    # Refine the coarse response on a higher-resolution view before any full page warp.
    if 0.3 <= abs(estimate) <= MAX_ANGLE + 0.5:
        small, _ = _small(gray, 1450)
        mask = ink_mask(small).astype(np.uint8)
        candidates = [round(estimate + i * 0.05, 2) for i in range(-9, 10)]
        estimate = max(candidates, key=lambda angle: _profile_score(mask, angle))
        gain = _profile_score(mask, estimate) / max(1.0, _profile_score(mask, 0))
    angle = round(estimate, 2)
    gain = round(gain, 4)
    report = DeskewProbe(
        width=w, height=h, estimate=angle, gain=gain, reason="straight" if abs(angle) < MIN_ANGLE else "weak"
    )
    if abs(angle) < MIN_ANGLE or abs(angle) > MAX_ANGLE or gain < MIN_GAIN:
        return bgr, report
    t = rotate(angle, (w, h))
    nw, nh = t.dst_size
    if nw * nh > limit:
        return bgr, report.model_copy(update={"reason": "limit"})
    m = t.as_array()
    out = warp(bgr, angle)
    residual, _ = operator.estimate(luma(out))
    if residual is None or abs(residual) > MAX_RESIDUAL:
        return bgr, report.model_copy(update={"reason": "residual", "residual": residual})
    return out.astype(np.uint8, copy=False), DeskewProbe(
        width=w,
        height=h,
        estimate=angle,
        angle_ccw=angle,
        gain=gain,
        residual=round(residual, 2),
        reason="corrected",
        source_to_render=t.matrix,
        render_to_source=np.linalg.inv(m).tolist(),
    )


def grid_view(bgr: NDArray[np.uint8]) -> tuple[NDArray[np.uint8], int] | None:
    """Restrict CV24 to closed grids. This mask is never applied to the displayed evidence."""
    from omniocr.cv.structure import LinedTable
    from omniocr.layout.ruled_tables import detect_ruled_tables

    if bgr.shape[0] * bgr.shape[1] > 12_000_000:
        return None
    gray = luma(bgr)
    grids = [
        g for g in detect_ruled_tables(gray) if not g.irregular and len(g.rows) >= 3 and len(g.cols) >= 3
    ]
    if not grids:
        return None
    hz, vt = LinedTable().lines(gray)
    mask = np.zeros(gray.shape, np.uint8)
    count = 0
    for grid in grids:
        x0, y0, x1, y1 = grid.box
        if x1 - x0 < 150 or y1 - y0 < 90:
            continue
        # Require continuous support over the entire cell boundary, avoiding
        # strokes in the middle of a cell and partial lines in merged cells.
        left, top = max(x0 - 4, 0), max(y0 - 4, 0)
        right, bottom = x1 + 5, y1 + 5
        h = hz[top:bottom, left:right]
        v = vt[top:bottom, left:right]
        horizontal = h.sum(axis=1) >= 0.8 * (x1 - x0)
        vertical = v.sum(axis=0) >= 0.8 * (y1 - y0)
        if not (
            all(horizontal[max(0, y - top - 2) : y - top + 3].any() for y in grid.rows)
            and all(vertical[max(0, x - left - 2) : x - left + 3].any() for x in grid.cols)
        ):
            continue
        valid_rows = np.zeros_like(horizontal)
        valid_cols = np.zeros_like(vertical)
        for y in grid.rows:
            valid_rows[max(0, y - top - 3) : y - top + 4] = True
        for x in grid.cols:
            valid_cols[max(0, x - left - 3) : x - left + 4] = True
        mask[top:bottom, left:right] |= (h & valid_rows[:, None]) | (v & valid_cols[None, :])
        count += 1
    if not count:
        return None
    expanded = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    view = bgr.copy()
    view[expanded != 0] = 255
    return view, count
