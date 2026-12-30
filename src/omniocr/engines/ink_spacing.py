"""Resolve ambiguous word boundaries against the rendered ink of horizontal contract lines."""

from __future__ import annotations

import re
from bisect import bisect_left
from dataclasses import dataclass
from typing import Any

import numpy as np

from omniocr.engines.base import RawObservation

SPACING_VERSION = "mixed-contract-v2"
_ORDINAL = re.compile(r"[0-9]{1,4}\.")
_HAN = re.compile(r"[\u3400-\u9fff]")


@dataclass(frozen=True)
class InkGaps:
    height: int
    centers: tuple[float, ...]
    numbered: bool

    def separates(self, prev: RawObservation, word: RawObservation) -> bool:
        a, b = prev.polygon, word.polygon
        if not a or not b:
            return False
        left, right = prev.text[-1], word.text[0]
        han_left, han_right = bool(_HAN.fullmatch(left)), bool(_HAN.fullmatch(right))
        # Never separate adjacent numeric fragments, signs or currency markers.
        if self.numbered and _ORDINAL.fullmatch(prev.text):
            if not (right.isascii() and right.isalpha() and len(word.text) > 1):
                return False
        elif han_left and han_right:
            if not self.numbered:
                return False
        elif han_left != han_right:
            token = word.text if han_left else prev.text
            char = right if han_left else left
            if not char.isascii() or not char.isalnum() or (len(token) == 1 and char.isalpha()):
                return False
        else:
            return False
        h = self.height
        overlap = min(a[2][1], b[2][1]) - max(a[0][1], b[0][1])
        if overlap < h * 0.4 or not -0.55 * h <= b[0][0] - a[1][0] <= h:
            return False
        midpoint = (a[1][0] + b[0][0]) / 2
        i = bisect_left(self.centers, midpoint - 0.38 * h)
        return i < len(self.centers) and self.centers[i] <= midpoint + 0.38 * h


class InkSpacing:
    def __init__(self, gray: np.ndarray[Any, np.dtype[np.uint8]]) -> None:
        self.gray = gray
        # Overlapping or malformed TSV rows must not repeatedly scan the entire image.
        self.remaining = gray.size

    def line(self, words: list[RawObservation], polygon: list[tuple[float, float]]) -> InkGaps | None:
        x, y = map(int, polygon[0])
        right, bottom = map(int, polygon[2])
        h = bottom - y
        if (
            len(words) < 2
            or not 14 <= h <= 256
            or not 0 <= x < right <= self.gray.shape[1]
            or not 0 <= y < bottom <= self.gray.shape[0]
            or right - x < 3 * h
        ):
            return None
        text = "".join(w.text for w in words)
        numbered = bool(_ORDINAL.fullmatch(words[0].text))
        if ":" in text or "：" in text or not _HAN.search(text) or not re.search("[A-Za-z0-9]", text):
            return None
        area = h * (right - x)
        if area > self.remaining:
            return None
        self.remaining -= area
        region = self.gray[y:bottom, x:right]
        if np.mean(region > 200) < 0.5:
            return None
        ink = np.flatnonzero(region.min(axis=0) < 150)
        gaps = np.diff(ink) - 1
        positions = np.flatnonzero((gaps >= h * 0.32) & (gaps <= h * 0.85))
        centers = tuple(map(float, x + ink[positions] + 1 + gaps[positions] / 2))
        return InkGaps(h, centers, numbered) if centers else None


LATIN_SPACING_VERSION = "latin-word-gaps-v1"
_LATIN_RUN = re.compile("[A-Za-z]{2}")
_INFIX = frozenset(("-", "–", "—", "/", "&"))


def latin_spacing(engine: str, languages: str, layout: str = "page") -> bool:
    return engine == "E09" and "eng" in languages.split("+") and layout in ("page", "line")


def _horizontal_gap(left: RawObservation, right: RawObservation) -> bool:
    """A visible space on a common baseline. Short dashes sit inside a taller line box."""
    a, b = left.polygon, right.polygon
    if not a or not b or a[1][0] <= a[0][0] or b[1][0] <= b[0][0]:
        return False
    ha, hb = a[2][1] - a[0][1], b[2][1] - b[0][1]
    h = max(ha, hb)
    gap = b[0][0] - a[1][0]
    overlap = min(a[2][1], b[2][1]) - max(a[0][1], b[0][1])
    return h >= 8 and min(ha, hb) > 0 and 0.26 * h <= gap <= 1.25 * h and overlap >= 0.55 * min(ha, hb)


def latin_boundaries(words: list[RawObservation]) -> set[int]:
    """Space only distinct words. Keep numbers, currency, signs and glued identifiers intact."""
    if (
        len(words) < 2
        or not any(_LATIN_RUN.search(w.text) for w in words)
        or any(_HAN.search(w.text) for w in words)
    ):
        return set()
    spaces: set[int] = set()
    for i in range(1, len(words)):
        a, b = words[i - 1], words[i]
        if not _horizontal_gap(a, b):
            continue
        left, right = a.text[-1], b.text[0]
        if b.text in _INFIX:
            # Never detach an isolated sign from an amount. A separator needs whitespace on both sides.
            if i + 1 < len(words) and left.isalnum() and _horizontal_gap(b, words[i + 1]):
                after = words[i + 1].text
                if after[0].isalpha() or (
                    after[0].isdigit() and (left.isdigit() or b.text not in {"-", "–", "—"})
                ):
                    spaces.update((i, i + 1))
            continue
        if a.text in _INFIX:
            continue
        if left in ".,:" and right.isdigit() and (len(a.text) < 2 or a.text[-2].isdigit()):
            continue
        after_punctuation = left in ":;.,!?%)]" and (
            right.isalnum() or right in "$£€¥([+" or (right == "-" and len(b.text) > 1)
        )
        before_group = left.isalnum() and right in "([" and len(b.text) > 1
        before_price = left.isalpha() and right in "$£€¥" and len(b.text) > 1
        if after_punctuation or before_group or before_price:
            spaces.add(i)
    return spaces
