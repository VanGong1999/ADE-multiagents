"""FR-14.4: align text from box-less engines (Markdown / plain text) to detected boxes.

* one-to-many: a segment may span up to ``MAX_SPAN`` consecutive boxes in reading order;
* duplicates: identical strings are disambiguated by reading-order monotonicity (DP);
* ambiguity is preserved: if an equally good alternative box set also fits between the neighbours,
  the segment is ``ambiguous`` and every alternative is returned — no box is picked arbitrarily;
* bounded: segment/box text is capped at ``MAX_CHARS`` and the DP is O(segments × boxes × MAX_SPAN).
"""

from __future__ import annotations

import difflib
import functools
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from omniocr.domain.geometry import Point, polygon_bbox

MAX_SPAN = 3
MAX_CHARS = 2000
MIN_SIM = 0.72
TIE_EPS = 0.02
MAX_CELLS = 250_000

Status = Literal["aligned", "ambiguous", "unmatched"]


@dataclass(frozen=True)
class DetBox:
    box_id: str
    polygon: list[Point]
    text: str
    reading_order: int


@dataclass(frozen=True)
class Alignment:
    segment_index: int
    segment: str
    status: Status
    box_ids: tuple[str, ...] = ()
    score: float = 0.0
    polygon: list[Point] | None = None
    alternatives: list[tuple[str, ...]] = field(default_factory=list)

    @property
    def localization(self) -> str:
        return "aligned" if self.status == "aligned" else "unavailable"


_MD = re.compile(r"(^#{1,6}\s+)|(\*\*|__|`|^\s*[-*+]\s+|^\s*\d+[.)]\s+|^\s*>\s?)", re.M)


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", _MD.sub("", s[:MAX_CHARS]))
    return re.sub(r"\s+", " ", s).strip().casefold()


def sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _union(polys: list[list[Point]]) -> list[Point]:
    pts = [p for poly in polys for p in poly]
    b = polygon_bbox(pts)
    return [(b.xmin, b.ymin), (b.xmax, b.ymin), (b.xmax, b.ymax), (b.xmin, b.ymax)]


def align(segments: list[str], boxes: list[DetBox]) -> list[Alignment]:
    segs = [norm(s) for s in segments]
    order = sorted(boxes, key=lambda b: b.reading_order)
    btxt = [norm(b.text) for b in order]
    n, m = len(segs), len(order)
    if n * m > MAX_CELLS:
        raise ValueError("alignment_too_large: align per page or region")

    @functools.cache
    def span_sim(i: int, j: int, k: int) -> float:
        return sim(segs[i], " ".join(btxt[j : j + k]))

    # best[i][j]: best total score aligning segments[:i] using boxes[:j]
    neg = float("-inf")
    best = [[neg] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    for j in range(m + 1):
        best[0][j] = 0.0
    for i in range(1, n + 1):
        for j in range(m + 1):
            if best[i - 1][j] > best[i][j]:  # segment i-1 unmatched
                best[i][j], back[i][j] = best[i - 1][j], (i - 1, j, 0)
            if j > 0 and best[i][j - 1] > best[i][j]:  # box j-1 skipped
                best[i][j], back[i][j] = best[i][j - 1], (i, j - 1, -1)
            for k in range(1, MAX_SPAN + 1):
                if j - k < 0 or best[i - 1][j - k] == neg:
                    continue
                s = span_sim(i - 1, j - k, k)
                if s >= MIN_SIM and best[i - 1][j - k] + s > best[i][j] + 1e-12:
                    best[i][j], back[i][j] = best[i - 1][j - k] + s, (i - 1, j - k, k)
    chosen: dict[int, tuple[int, int, float]] = {}
    i, j = n, m
    while i > 0 and back[i][j] is not None:
        pi, pj, k = back[i][j]  # type: ignore[misc]
        if k > 0:
            chosen[i - 1] = (pj, k, span_sim(i - 1, pj, k))
        i, j = pi, pj

    out: list[Alignment] = []
    for si in range(n):
        if si not in chosen:
            out.append(Alignment(si, segments[si], "unmatched"))
            continue
        j0, k, s = chosen[si]
        lo = max((chosen[p][0] + chosen[p][1] for p in range(si) if p in chosen), default=0)
        hi = min((chosen[q][0] for q in range(si + 1, n) if q in chosen), default=m)
        alts = []
        for jj in range(lo, hi):
            for kk in range(1, MAX_SPAN + 1):
                if jj + kk > hi or (jj, kk) == (j0, k):
                    continue
                if abs(span_sim(si, jj, kk) - s) <= TIE_EPS and span_sim(si, jj, kk) >= MIN_SIM:
                    alts.append(tuple(b.box_id for b in order[jj : jj + kk]))
        ids = tuple(b.box_id for b in order[j0 : j0 + k])
        if alts:
            out.append(Alignment(si, segments[si], "ambiguous", ids, s, None, [ids, *alts]))
        else:
            out.append(
                Alignment(
                    si, segments[si], "aligned", ids, s, _union([b.polygon for b in order[j0 : j0 + k]])
                )
            )
    return out
