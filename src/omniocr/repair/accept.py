"""Acceptance of repair output (FR-15.4).

Old and new candidates are both kept. A repair attempt is accepted into the draft only on evidence:
a missing region must now be covered by localized, non-empty new lines inside the ROI; a conflict
attempt must come from an independent lineage (the arbitration then decides, and a numeric
disagreement still goes to review). A higher self-reported score alone never replaces anything, and
without calibration everything stays provisional."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from omniocr.extraction.normalize import NUMBER_TOKEN, QUANTITY_QUALIFIERS, nfkc
from omniocr.fusion.arbitrate import risk_flags
from omniocr.fusion.coverage import MIN_COVER, covered_fraction
from omniocr.repair.invoice import COMPLETE, FRAGMENT

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class NewLine:
    candidate_id: str
    text: str
    box: Box | None
    lineage: str | None


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reason: str
    evidence_change: dict[str, object]


def _inside(b: Box, roi: Box, slack: float) -> bool:
    return (
        b[0] >= roi[0] - slack
        and b[1] >= roi[1] - slack
        and b[2] <= roi[2] + slack
        and b[3] <= roi[3] + slack
    )


def _preserves_numeric_row(original: str, reread: str) -> bool:
    """Match the observed fragment without truncating a longer number, sign or currency token."""
    start = reread.find(original)
    spans = [(m.start(), m.end()) for m in NUMBER_TOKEN.finditer(reread)]
    while start >= 0:
        end = start + len(original)
        splits_number = any(left < start < right or left < end < right for left, right in spans)
        new_qualifier = start > 0 and original[0].isdigit() and reread[start - 1] in QUANTITY_QUALIFIERS
        if not splits_number and not new_qualifier:
            return True
        start = reread.find(original, start + 1)
    return False


def accept_missing_region(
    gap: Box,
    crop: Box,
    lines: Sequence[NewLine],
    slack: float = 2.0,
    row_chars: int = 0,
    protected_rows: Sequence[tuple[Box, str]] = (),
) -> Verdict:
    """``row_chars`` > 0 means the region is a whole row re-read that will replace the row's lines, so
    it must also keep at least as many characters as they had."""
    usable = [ln for ln in lines if ln.text.strip() and ln.box is not None and _inside(ln.box, crop, slack)]
    if not lines:
        return Verdict(False, "empty_result", {"covered_before": 0.0, "covered_after": 0.0})
    if not usable:
        return Verdict(False, "no_localized_text_in_roi", {"covered_before": 0.0, "covered_after": 0.0})
    flagged = [ln.candidate_id for ln in usable if risk_flags(ln.text)]
    cov = covered_fraction(gap, [ln.box for ln in usable if ln.box is not None])
    change = {"covered_before": 0.0, "covered_after": round(cov, 4), "risk_flagged": flagged}
    if cov < MIN_COVER:
        return Verdict(False, "no_improvement", change)
    if row_chars:
        chars = sum(len("".join(ln.text.split())) for ln in usable)
        change |= {"row_chars_before": row_chars, "row_chars_after": chars}
        if chars <= row_chars:
            return Verdict(False, "row_not_extended", change)
        for box, text in protected_rows:
            literal = "".join(nfkc(text).split())
            if not any(ch.isdigit() for ch in literal):
                continue
            if not any(
                ln.box
                and _overlaps_row(box, ln.box)
                and _preserves_numeric_row(literal, "".join(nfkc(ln.text).split()))
                for ln in usable
            ):
                return Verdict(False, "existing_row_value_changed", change)
    return Verdict(True, "gap_covered", change)


def _overlaps_row(old: Box, new: Box) -> bool:
    return min(old[2], new[2]) > max(old[0], new[0]) and min(old[3], new[3]) - max(
        old[1], new[1]
    ) >= 0.5 * min(old[3] - old[1], new[3] - new[1])


def _literal_cell_rows(cell: Box, recognized: Sequence[tuple[Box, str]], slack: float) -> list[str]:
    rows: list[list[tuple[Box, str]]] = []
    for box, text in sorted(recognized, key=lambda item: (item[0][1], item[0][0])):
        if not _inside(box, cell, slack):
            continue
        for row in rows:
            ref = row[0][0]
            overlap = min(box[3], ref[3]) - max(box[1], ref[1])
            if overlap >= 0.5 * min(box[3] - box[1], ref[3] - ref[1]):
                row.append((box, text))
                break
        else:
            rows.append([(box, text)])
    texts = ["".join("".join(t.split()) for _, t in sorted(row, key=lambda item: item[0][0])) for row in rows]
    return texts


def accept_table_cells(
    cells: Sequence[Box],
    filled_before: int,
    boxes: Sequence[Box],
    slack: float = 4.0,
    protected: Sequence[tuple[Box, str]] = (),
    recognized: Sequence[tuple[Box, str]] = (),
    recognized_lines: Sequence[tuple[Box, str]] = (),
) -> Verdict:
    """Require more localized filled cells and preservation of existing protected key/value text.

    Extra boxes alone cannot justify erasing a previously observed label or changing its value.
    Whitespace between OCR tokens is ignored for this preservation check; glyphs remain literal.
    """
    filled = sum(1 for c in cells if any(_inside(b, c, slack) for b in boxes))
    change: dict[str, object] = {"cells": len(cells), "filled_before": filled_before, "filled_after": filled}
    if not boxes:
        return Verdict(False, "empty_result", change)
    if filled <= filled_before:
        return Verdict(False, "no_improvement", change)
    changed = []
    for i, (cell, text) in enumerate(protected):
        observed = _literal_cell_rows(cell, recognized, slack)
        if not observed:
            observed = _literal_cell_rows(cell, recognized_lines, slack)
        literal = "".join(text.split())
        if literal == "".join(observed):
            continue
        # An unchanged label/value line may share a cell with a newly recovered second line.
        if not ((":" in text or "：" in text) and literal in observed):
            changed.append(i)
    if changed:
        change["changed_protected_cells"] = changed
        return Verdict(False, "existing_cell_text_changed", change)
    return Verdict(True, "cells_filled", change)


def accept_conflict_evidence(old_lineages: set[str | None], lines: Sequence[NewLine]) -> Verdict:
    usable = [ln for ln in lines if ln.text.strip()]
    if not usable:
        return Verdict(False, "empty_result", {})
    lineages = {ln.lineage for ln in usable}
    if None in lineages or lineages & old_lineages:
        return Verdict(False, "not_independent", {"lineages": sorted(str(x) for x in lineages)})
    return Verdict(True, "independent_evidence_added", {"lineages": sorted(str(x) for x in lineages)})


def accept_vertical_stack(glyphs: int, crop: Box, lines: Sequence[NewLine], slack: float = 2.0) -> Verdict:
    """A restacked column is accepted only as one localized line inside the column whose character
    count matches the glyphs the worker found (at most one lost or merged), never as several pieces."""
    usable = [ln for ln in lines if ln.text.strip() and ln.box is not None and _inside(ln.box, crop, slack)]
    chars = [len("".join(ln.text.split())) for ln in usable]
    change: dict[str, object] = {"glyphs": glyphs, "lines": len(usable), "chars": chars}
    if not lines:
        return Verdict(False, "empty_result", change)
    if len(usable) != 1:
        return Verdict(False, "not_one_localized_line", change)
    if not glyphs or not glyphs - 1 <= chars[0] <= glyphs:
        return Verdict(False, "glyph_count_mismatch", change)
    change["risk_flagged"] = [ln.candidate_id for ln in usable if risk_flags(ln.text)]
    return Verdict(True, "column_read", change)


def accept_invoice_label(
    region: Box, original: str, gap: Box, crop: Box, lines: Sequence[NewLine]
) -> Verdict:
    """Only restore the label. Identifier and leading zeros must survive literally."""
    refused = Verdict(False, "invoice_label_unverified", {})
    if len(lines) != 1:
        return refused
    line = lines[0]
    if not line.box or not _inside(line.box, crop, 2.0) or not _overlaps_row(region, line.box):
        return refused
    before = FRAGMENT.fullmatch(original.strip())
    after = COMPLETE.fullmatch(line.text.strip())
    if not before or not after or risk_flags(line.text):
        return refused
    if before[1] != after[1]:
        return Verdict(False, "existing_row_value_changed", {})
    coverage = covered_fraction(region, [line.box])
    if coverage < 0.8 or covered_fraction(gap, [line.box]) < MIN_COVER:
        return refused
    return Verdict(
        True, "invoice_label_restored", {"row_coverage": round(coverage, 4), "digits_unchanged": True}
    )


def accept_party_line(region: Box, crop: Box, lines: Sequence[NewLine], missing: Sequence[str]) -> Verdict:
    """A missing company must be directly legible on one isolated, localized new line."""
    refused = Verdict(False, "party_line_unverified", {})
    if len(lines) != 1:
        return refused
    line = lines[0]
    if not line.box or not _inside(line.box, crop, 1) or not _overlaps_row(region, line.box):
        return refused
    hit = re.fullmatch(
        r"(甲方|乙方) *[：:] *([\u4e00-\u9fff]{2,32}(?:有限责任公司|有限公司|公司|合作社))", line.text.strip()
    )
    if not hit or risk_flags(line.text):
        return refused
    role = "party_a" if hit[1] == "甲方" else "party_b"
    if role not in missing or any(
        word in hit[2]
        for word in ("甲方", "乙方", "应当", "应向", "同意", "负责", "委托", "须向", "联系人", "地址", "授权")
    ):
        return refused
    coverage = covered_fraction(region, [line.box])
    if coverage < 0.85 or covered_fraction(line.box, [region]) < 0.8:
        return refused
    return Verdict(
        True,
        "party_line_restored",
        {"row_coverage": round(coverage, 4), "role": role, "reread_chars": len(line.text.strip())},
    )
