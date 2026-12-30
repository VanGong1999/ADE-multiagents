"""Estimate print orientation from aligned runs of asymmetric, digit-shaped components.

This diagnostic emits only aggregate geometry and votes. It never transcribes a value.
"""

from collections import Counter
from functools import lru_cache
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.domain.orientation import OrientationReport

SIDE = 1800
MAX_COMPONENTS = 25000
MAX_SHAPES = 1200
Image = NDArray[Any]


def _vector(crop: Image) -> NDArray[np.float32]:
    tile = cv2.resize(crop.astype(np.float32), (16, 24), interpolation=cv2.INTER_AREA)
    v = cv2.GaussianBlur(tile, (3, 3), 0.65).ravel()
    v = v - v.mean()
    return np.asarray(v / (np.linalg.norm(v) + 1e-8), dtype=np.float32)


@lru_cache(maxsize=1)
def _references() -> Image:
    """Fixed OpenCV strokes. Symmetric shapes, 1, and the 6/9 pair can only veto a vote."""
    rows = []
    for shape in "2345710689":
        for face in (
            cv2.FONT_HERSHEY_SIMPLEX,
            cv2.FONT_HERSHEY_DUPLEX,
            cv2.FONT_HERSHEY_TRIPLEX,
            cv2.FONT_HERSHEY_COMPLEX,
        ):
            m = np.zeros((80, 80), np.uint8)
            cv2.putText(m, shape, (5, 64), face, 2, 1, 5)
            x, y, w, h = cv2.boundingRect(m)
            rows.append(_vector(m[y : y + h, x : x + w]))
    return np.stack(rows)


def _aligned(boxes: Image) -> Image:
    """Require two nearby characters of comparable height along the putative baseline."""
    keep = np.zeros(len(boxes), dtype=bool)
    for vertical in (True, False):
        x, y, w, h = boxes.T
        if vertical:
            x, y, w, h = y, x, h, w
        indices = np.flatnonzero(h > w)
        along = x[indices] + w[indices] * 0.5
        across = y[indices] + h[indices] * 0.5
        heights = h[indices]
        for i, j in enumerate(indices):
            near = (np.abs(across - across[i]) < heights[i] * 0.22) & (
                np.abs(heights - heights[i]) < heights[i] * 0.24
            )
            adjacent = np.abs(along - along[i]) / heights[i]
            keep[j] = np.count_nonzero(near & (adjacent > 0.36) & (adjacent < 2.4)) >= 2
    return keep


def diagnose(gray: Image) -> OrientationReport:
    h, w = gray.shape
    scale = min(1.0, SIDE / max(w, h))
    sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
    base = dict(width=w, height=h, probe_width=sw, probe_height=sh)
    if min(sw, sh) < 80:
        return OrientationReport(**base, reason="insufficient")
    small = cv2.resize(gray, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1 else gray
    _, mask = cv2.threshold(small, 0, 1, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if not 0.001 <= mask.mean() <= 0.28:
        return OrientationReport(**base, reason="insufficient")
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count > MAX_COMPONENTS:
        return OrientationReport(**base, reason="complex")
    _, _, width, height, area = stats.T
    long = np.maximum(width, height)
    short = np.minimum(width, height)
    density = area / np.maximum(1, width * height)
    ids = np.flatnonzero(
        (long >= 12)
        & (long <= 110)
        & (short >= long * 0.36)
        & (short <= long * 0.85)
        & (density >= 0.17)
        & (density <= 0.68)
    )
    ids = ids[ids > 0]
    if len(ids) > MAX_SHAPES:
        return OrientationReport(**base, reason="complex")
    ids = ids[_aligned(stats[ids, :4])]
    votes: Counter[int] = Counter()
    rows: dict[int, list[tuple[int, int, int]]] = {0: [], 90: [], 180: [], 270: []}
    for idx in ids:
        x, y, bw, bh, _ = map(int, stats[idx])
        crop = labels[y : y + bh, x : x + bw] == idx
        v = _vector(np.rot90(crop) if bw > bh else crop)
        scores = np.stack([v, v[::-1]]) @ _references().T
        flip, shape = divmod(int(scores.argmax()), scores.shape[1])
        best = scores[flip, shape]
        if best < 0.60 or best - max(scores[1 - flip].max(), scores[:, 20:].max()) < 0.13:
            continue
        angle = (flip * 180 + (270 if bw > bh else 0)) % 360
        votes[angle] += 1
        rows[angle].append((x + bw // 2 if bw > bh else y + bh // 2, max(bw, bh), shape // 4))
    winner = max(rows, key=lambda a: votes[a])
    bands = 0
    edge = -1
    for center, size, _ in sorted(rows[winner]):
        if center > edge:
            bands += 1
            edge = center + size
    support = votes[winner]
    opposition = sum(votes.values()) - support
    distinct = len({s for _, _, s in rows[winner]})
    report = dict(
        **base, votes=tuple(votes[i] for i in rows), bands=bands, aligned=len(ids), distinct_shapes=distinct
    )
    if opposition >= 4 or opposition * 5 > support:
        return OrientationReport(**report, reason="conflict")
    if support < 7 or bands < 3 or distinct < 2:
        return OrientationReport(**report, reason="insufficient")
    return OrientationReport(**report, reason="consensus", clockwise=winner)
