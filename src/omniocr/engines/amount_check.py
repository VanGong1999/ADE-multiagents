"""One-sided ink check for decimal amounts on clean, horizontal scan lines (E09).

A positive finding can require review. It never supplies a digit or a currency.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from omniocr.engines.base import RawObservation

_AMOUNT = re.compile(
    r"[^:：]{0,24}(?:金额|价款|合计|税额)[^:：0-9]{0,10}[:：]\s*[^\d\s.,+-]?\s*"
    r"(?P<number>(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,15})\.[0-9]{2})"
)


def excess_glyphs(gray: np.ndarray[Any, Any], digits: int) -> bool:
    """Count consecutive full-height glyph runs from the right, crossing low decimal punctuation."""
    h, width = gray.shape
    if not (14 <= h <= 256 and 3 * h <= width <= 48 * h and 3 <= digits <= 17):
        return False
    ink = gray < 150
    if ink.mean() > 0.48:
        return False
    cols = np.flatnonzero(ink.any(axis=0))
    groups = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)
    if not 1 <= len(groups) <= 64:
        return False
    count = 0
    decimal = False
    for group in reversed(groups):
        if not group.size:
            break
        rows = np.flatnonzero(ink[:, group[0] : group[-1] + 1].any(axis=1))
        height = rows[-1] - rows[0] + 1
        if 0.27 * h <= len(group) <= 0.76 * h and height >= 0.68 * h:
            count += 1
        elif len(group) <= 0.25 * h and height < 0.4 * h and rows[0] >= h / 2:
            if count == 2:
                decimal = True
            elif count < 2:
                return False
        else:
            break
    # Reserve one full glyph for the currency sign even when the OCR omitted it.
    return decimal and count >= digits + 2


def amount_alerts(image: Path, observations: list[RawObservation]) -> list[int]:
    """Return only observation indices. Inspect at most 32 matching lines per page."""
    gray = None
    checked = 0
    alerts = []
    for i, obs in enumerate(observations):
        if obs.granularity != "line" or not obs.polygon or len(obs.text) > 96:
            continue
        match = _AMOUNT.fullmatch(obs.text.strip())
        if not match:
            continue
        checked += 1
        if checked > 32:
            break
        if gray is None:
            gray = cv2.imread(str(image), cv2.IMREAD_GRAYSCALE)
            if gray is None:
                break
        x, y = map(int, obs.polygon[0])
        r, b = map(int, obs.polygon[2])
        if not (0 <= x < r <= gray.shape[1] and 0 <= y < b <= gray.shape[0]):
            continue
        if excess_glyphs(gray[y:b, x:r], sum(c.isdigit() for c in match["number"])):
            alerts.append(i)
    return alerts
