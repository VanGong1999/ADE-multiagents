"""Conservative Latin-script cue for the local OCR preset. Operates on the final orientation."""

from functools import lru_cache
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.number_orientation import _vector
from omniocr.domain.script import MAX_SHAPES, ScriptReport, decision


@lru_cache(maxsize=1)
def _bank() -> NDArray[np.float32]:
    shapes = []
    # The ten digit classes can veto a letter. No recognized strings are assembled.
    for glyph in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz":
        for face in (
            cv2.FONT_HERSHEY_SIMPLEX,
            cv2.FONT_HERSHEY_DUPLEX,
            cv2.FONT_HERSHEY_COMPLEX,
            cv2.FONT_HERSHEY_TRIPLEX,
        ):
            buf = np.zeros((96, 96), np.uint8)
            cv2.putText(buf, glyph, (7, 65), face, 2, 1, 5)
            x, y, w, h = cv2.boundingRect(buf)
            shapes.append(_vector(buf[y : y + h, x : x + w]))
    return np.stack(shapes)


def diagnose(bgr: NDArray[Any]) -> ScriptReport:
    def skip(complexity: bool = False) -> ScriptReport:
        return ScriptReport(
            components=0,
            wide=0,
            votes=0,
            distinct=0,
            bands=0,
            language="chi_sim",
            reason="complex" if complexity else "insufficient",
        )

    h, w = bgr.shape[:2]
    if min(h, w) < 80:
        return skip()
    scale = min(1.0, 1800 / max(h, w))
    small = (
        cv2.resize(bgr, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        if scale < 1
        else bgr
    )
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    mask = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    if not 0.001 <= mask.mean() <= 0.22:
        return skip()
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    if n > 25000:
        return skip(True)
    _, _, width, height, _ = stats.T
    ids = np.flatnonzero((height >= 10) & (height <= 100) & (width >= 3) & (width < 1.4 * height))
    ids = ids[ids > 0]
    if len(ids) > MAX_SHAPES:
        return skip(True)
    if not len(ids):
        return skip()
    wide = int(np.count_nonzero(width[ids] >= 0.9 * height[ids]))
    vectors = []
    for idx in ids:
        x, y, bw, bh = stats[idx, :4]
        vectors.append(_vector(labels[y : y + bh, x : x + bw] == idx))
    scores = np.einsum("ij,kj->ik", np.stack(vectors), _bank())
    best = scores.max(axis=1)
    accepted = (best >= 0.76) & (best - scores[:, :40].max(axis=1) > 0.06)
    distinct = len(np.unique(scores[accepted].argmax(axis=1) // 4))
    ys = stats[ids[accepted], 1]
    hs = height[ids[accepted]]
    bands = 0
    end = -1
    for y, bh in sorted(zip(ys, hs, strict=True)):
        if y >= end:
            bands += 1
        end = max(end, int(y + bh))
    reason = decision(len(ids), wide, len(ys), distinct, bands)
    return ScriptReport(
        components=len(ids),
        wide=wide,
        votes=len(ys),
        distinct=distinct,
        bands=bands,
        language="eng" if reason == "latin" else "chi_sim",
        reason=reason,
    )
