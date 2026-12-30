"""Cross-page table continuation (FR-18.4). Only ``continues`` edges are proposed; physical tables stay.

A candidate pair is the last table on page p and the first table on page p+1. Positive evidence: the
first ends in the lower part of its page and the second starts in the upper part, the column count and
relative column widths match, and either the header paths repeat or the second table has no header and
a continuation cue (续 / continued) sits right above it. Negative evidence blocks the edge: a unit
conflict on any column, a different column layout, or a non-continuation title above the second table
that differs from the first table's title. Every decision lists its features and reasons.

OCR misreads header cells; a repeated header that differs only by unread columns and at most one misread
column (with at least half the columns equal) still counts, but only when the explicit cue is present
and the measured column widths match. Without a cue the header must repeat exactly."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import Atom, DocumentRevision
from omniocr.relations.table_header import TableModel

CONT_CUE = re.compile(
    r"(?:^|[（(\s])续(?:表|页)?(?=$|[）)\s:：])|接上页|\bcontinued\b|\bcont\.", re.IGNORECASE
)
END_FRAC = 0.55
START_FRAC = 0.45
WIDTH_TOL = 0.03
MAX_HEADER_CONFLICTS = 1


@dataclass
class ContinuationDecision:
    src: str
    dst: str
    linked: bool
    features: dict[str, Any] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)


def _box(a: Atom) -> tuple[float, float, float, float]:
    xs = [p[0] for p in a.polygon or []]
    ys = [p[1] for p in a.polygon or []]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)


def _widths(cells: list[Atom], ncols: int) -> list[float] | None:
    if ncols <= 0:
        return None
    w: dict[int, float] = {}
    for c in cells:
        if int(c.attributes.get("col_span") or 1) == 1:
            x0, _, x1, _ = _box(c)
            col = int(c.attributes.get("col") or 0)
            if x1 <= x0 or not 0 <= col < ncols:
                return None
            w.setdefault(col, x1 - x0)
    if len(w) != ncols:
        return None
    total = sum(w.values()) or 1.0
    return [w[k] / total for k in range(ncols)]


def _header_agreement(ma: TableModel, mb: TableModel) -> tuple[int, int, int]:
    """Per leaf column: equal header paths, both read but different, or unread (empty) on either side."""
    agree = conflict = unread = 0
    for k in range(ma.cols):
        pa, pb = ma.columns.get(k, ()), mb.columns.get(k, ())
        if not pa or not pb:
            unread += 1
        elif pa == pb:
            agree += 1
        else:
            conflict += 1
    return agree, conflict, unread


def _title_above(page_atoms: list[Atom], table: Atom) -> str | None:
    tb = _box(table)
    best: tuple[float, str] | None = None
    for a in page_atoms:
        if not a.is_text_unit or not a.polygon or a.attributes.get("superseded_by"):
            continue
        if a.parent_id and a.parent_id.startswith(table.atom_id):
            continue
        b = _box(a)
        gap = tb[1] - b[3]
        if 0 <= gap <= 60 and (best is None or gap < best[0]):
            best = (gap, a.text)
    return best[1] if best else None


def find_continuations(rev: DocumentRevision, models: list[TableModel]) -> list[ContinuationDecision]:
    by_id = {m.table_id: m for m in models}
    pages = {p.page_index: p for p in rev.pages}
    tables_on: dict[int, list[Atom]] = {}
    cells_of: dict[str, list[Atom]] = {}
    for p in rev.pages:
        for a in p.atoms:
            if a.kind == "table" and a.atom_id in by_id:
                tables_on.setdefault(p.page_index, []).append(a)
            elif a.kind == "cell" and a.parent_id:
                cells_of.setdefault(a.parent_id, []).append(a)
    out: list[ContinuationDecision] = []
    for idx in sorted(tables_on):
        nxt = tables_on.get(idx + 1)
        if not nxt:
            continue
        a = max(tables_on[idx], key=lambda t: _box(t)[3])
        b = min(nxt, key=lambda t: _box(t)[1])
        ma, mb = by_id[a.atom_id], by_id[b.atom_id]
        d = ContinuationDecision(a.atom_id, b.atom_id, False)
        ha = float(pages[idx].height_px or 0)
        hb = float(pages[idx + 1].height_px or 0)
        if ha and hb:
            d.features["a_bottom_frac"] = round(_box(a)[3] / ha, 3)
            d.features["b_top_frac"] = round(_box(b)[1] / hb, 3)
            if d.features["a_bottom_frac"] < END_FRAC:
                d.reasons.append("FIRST_ENDS_HIGH")
            if d.features["b_top_frac"] > START_FRAC:
                d.reasons.append("SECOND_STARTS_LOW")
        else:
            d.reasons.append("PAGE_SIZE_UNKNOWN")
        d.features["cols"] = [ma.cols, mb.cols]
        if ma.cols != mb.cols:
            d.reasons.append("COLUMN_COUNT_DIFFERS")
        wa, wb = _widths(cells_of.get(a.atom_id, []), ma.cols), _widths(cells_of.get(b.atom_id, []), mb.cols)
        if wa is not None and wb is not None and len(wa) == len(wb):
            dev = max(abs(x - y) for x, y in zip(wa, wb, strict=True))
            d.features["width_deviation"] = round(dev, 4)
            if dev > WIDTH_TOL:
                d.reasons.append("COLUMN_WIDTHS_DIFFER")
        for k in set(ma.units) & set(mb.units):
            if ma.units[k] != mb.units[k]:
                d.reasons.append(f"UNIT_CONFLICT:{k}")
        if ma.header_rows and mb.header_rows:
            # OCR tolerance must not hide a dropped unit or a changed qualifier.
            for col in sorted(set(ma.units) ^ set(mb.units)):
                d.reasons.append(f"UNIT_CONFLICT:{col}")
            for col in sorted(set(ma.columns) & set(mb.columns)):
                left, right = ma.columns[col], mb.columns[col]
                if re.findall(r"\d+", " ".join(left)) != re.findall(r"\d+", " ".join(right)):
                    d.reasons.append(f"HEADER_NUMBER_CONFLICT:{col}")
                if left != right and any(re.search(r"[（(]", label) for label in (*left, *right)):
                    d.reasons.append(f"QUALIFIER_CONFLICT:{col}")
        same_header = mb.header_rows > 0 and ma.columns == mb.columns
        title_b = _title_above(pages[idx + 1].atoms, b)
        title_a = _title_above(pages[idx].atoms, a)
        cue = bool(title_b and CONT_CUE.search(title_b))
        d.features.update(repeated_header=same_header, continuation_cue=cue)
        noisy_header = False
        if mb.header_rows > 0 and not same_header and ma.header_rows > 0 and ma.cols == mb.cols:
            agree, conflict, unread = _header_agreement(ma, mb)
            d.features.update(header_agree=agree, header_conflict=conflict, header_unread=unread)
            noisy_header = (
                cue
                and "COLUMN_WIDTHS_DIFFER" not in d.reasons
                and "width_deviation" in d.features
                and conflict <= MAX_HEADER_CONFLICTS
                and agree >= max(2, (ma.cols + 1) // 2)
            )
            d.features["header_ocr_tolerant"] = noisy_header
        if mb.header_rows > 0 and not same_header and not noisy_header:
            d.reasons.append("HEADER_DIFFERS")
        if not same_header and not cue:
            d.reasons.append("NO_HEADER_OR_CUE")
        if title_b and not cue and title_a is not None and title_b != title_a:
            d.reasons.append("DIFFERENT_TITLE")
        d.linked = not d.reasons
        out.append(d)
    return out
