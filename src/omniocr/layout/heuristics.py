"""Auxiliary layout from recognized lines (source ``heuristic``; FR-04 says CV/heuristics are helpers only).

* header/footer: lines in the top/bottom band whose normalized text repeats on other pages, or a
  page-number pattern in the bottom band;
* paragraphs: consecutive lines in the same column with a small vertical gap;
* a line without polygon becomes an unlocalized region, never a guessed box."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from omniocr.layout.graph import Box, LayoutRegion, RegionGraph, merge_sources, xy_cut_order

_PAGE_NO = re.compile(
    r"^\s*(第\s*\d+\s*页(\s*/\s*共\s*\d+\s*页)?|-?\s*\d{1,4}\s*-?|page\s+\d+(\s+of\s+\d+)?|\d+\s*/\s*\d+)\s*$",
    re.I,
)
_DIGITS = re.compile(r"\d+")
BAND = 0.08


@dataclass(frozen=True)
class LineIn:
    atom_id: str
    text: str
    box: Box | None


def _norm(t: str) -> str:
    return _DIGITS.sub("#", re.sub(r"\s+", "", t))


def page_layouts(pages: Sequence[tuple[int, float, list[LineIn]]]) -> list[RegionGraph]:
    """``pages`` = (page_index, page_height_px, lines). Returns one graph per page."""
    band_texts: Counter[str] = Counter()
    for _, h, lines in pages:
        seen = {
            _norm(ln.text)
            for ln in lines
            if ln.box is not None and (ln.box[3] <= BAND * h or ln.box[1] >= (1 - BAND) * h)
        }
        band_texts.update(seen)
    graphs = []
    for idx, h, lines in pages:
        regions: list[LayoutRegion] = []
        body: list[LineIn] = []
        for ln in lines:
            if ln.box is None:
                regions.append(
                    LayoutRegion(
                        f"p{idx}-u{len(regions)}", idx, "unknown", None, "heuristic", atom_ids=[ln.atom_id]
                    )
                )
                continue
            top, bottom = ln.box[3] <= BAND * h, ln.box[1] >= (1 - BAND) * h
            repeated = band_texts[_norm(ln.text)] >= 2 and len(pages) >= 2
            if bottom and _PAGE_NO.match(ln.text):
                kind = "page_number"
            elif (top or bottom) and repeated:
                kind = "header" if top else "footer"
            else:
                body.append(ln)
                continue
            regions.append(
                LayoutRegion(
                    f"p{idx}-{kind}{len(regions)}", idx, kind, ln.box, "heuristic", atom_ids=[ln.atom_id]
                )
            )
        regions.extend(_paragraphs(idx, body))
        g = merge_sources(idx, regions)
        order = xy_cut_order(g.regions)
        g.edges = list(zip(order, order[1:], strict=False))
        graphs.append(g)
    return graphs


def _paragraphs(idx: int, lines: list[LineIn]) -> list[LayoutRegion]:
    out: list[LayoutRegion] = []
    cur: list[LineIn] = []

    def flush() -> None:
        if not cur:
            return
        boxes = [ln.box for ln in cur if ln.box is not None]
        box = (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )
        out.append(
            LayoutRegion(
                f"p{idx}-para{len(out)}",
                idx,
                "paragraph" if len(cur) > 1 else "line",
                box,
                "heuristic",
                atom_ids=[ln.atom_id for ln in cur],
            )
        )
        cur.clear()

    for ln in sorted(lines, key=lambda x: (x.box[1] if x.box else 0.0, x.box[0] if x.box else 0.0)):
        assert ln.box is not None
        if cur:
            prev = cur[-1].box
            assert prev is not None
            h = max(1.0, prev[3] - prev[1])
            same_col = abs(ln.box[0] - prev[0]) <= 2 * h
            if not same_col or ln.box[1] - prev[3] > 0.8 * h:
                flush()
        cur.append(ln)
    flush()
    return out
