"""Diagnosers (FR-15.1): each diagnosis names regions, reason codes, evidence, severity and a
suggested action cascade. Inputs are the verify output and the draft revision - never model prose."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import ceil
from typing import Any, Literal

from omniocr.domain.amount import AMOUNT_ALERTS, DIGIT_ALERT, PREFIX_ALERT
from omniocr.domain.ir import Atom, DocumentRevision, PageIR
from omniocr.domain.regional import context_margin
from omniocr.domain.scan_recovery import LINE_METHODS
from omniocr.domain.scan_recovery import METHOD as RECOVERY_METHOD
from omniocr.extraction.normalize import DATE_TOKEN, NUMBER_TOKEN, nfkc
from omniocr.repair.amount import amount_target
from omniocr.repair.contract_format import FORMAT_ERRORS, format_source
from omniocr.repair.invoice import incomplete_header
from omniocr.repair.name import literal_name

Box = tuple[float, float, float, float]
Kind = Literal[
    "price_band",
    "date_band",
    "cny_words",
    "amount_digit",
    "invoice_label",
    "party_line",
    "format_line",
    "name_line",
    "missing_region",
    "critical_conflict",
    "page_engine_failed",
    "unreadable",
    "table_unread",
    "vertical_stack",
]
UNFILLED = ("unread", "conflict")
Severity = Literal["high", "medium", "low"]


@dataclass
class Diagnosis:
    diagnosis_id: str
    kind: Kind
    page_index: int
    region: Box | None
    reason_codes: list[str]
    evidence: dict[str, Any]
    severity: Severity
    atom_ids: list[str] = field(default_factory=list)
    critical_field: bool = False

    def to_json(self) -> dict[str, Any]:
        return {**self.__dict__, "region": list(self.region) if self.region else None}


def _bbox(poly: Sequence[tuple[float, float]]) -> Box:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    return min(xs), min(ys), max(xs), max(ys)


def merge_row_gaps(gaps: Sequence[Box]) -> list[Box]:
    """Union gap boxes that sit on the same text row and are close horizontally, so one ROI covers a
    whole missed line instead of one call per word."""
    boxes = sorted(gaps, key=lambda b: (b[1], b[0]))
    changed = True
    while changed:
        changed = False
        out: list[Box] = []
        for b in boxes:
            for i, m in enumerate(out):
                h = min(b[3] - b[1], m[3] - m[1])
                v_overlap = min(b[3], m[3]) - max(b[1], m[1])
                h_gap = max(b[0], m[0]) - min(b[2], m[2])
                if h > 0 and v_overlap >= 0.5 * h and h_gap <= 2 * max(b[3] - b[1], m[3] - m[1]):
                    out[i] = (min(b[0], m[0]), min(b[1], m[1]), max(b[2], m[2]), max(b[3], m[3]))
                    changed = True
                    break
            else:
                out.append(b)
        boxes = out
    return sorted(boxes, key=lambda b: (b[1], b[0]))


def _row_lines(g: Box, lines: Sequence[tuple[str, Box, str]]) -> list[tuple[str, Box, str]]:
    """Lines on the gap's text row that end or start within one row height of it: a gap there is a
    character the engine dropped from that line, so the line is re-read together with it."""
    h = g[3] - g[1]
    return [
        ln
        for ln in lines
        if min(g[3], ln[1][3]) - max(g[1], ln[1][1]) >= 0.5 * min(h, ln[1][3] - ln[1][1])
        and max(g[0], ln[1][0]) - min(g[2], ln[1][2]) <= h
    ]


def _mostly_inside(g: Box, t: Box) -> bool:
    w = min(g[2], t[2]) - max(g[0], t[0])
    h = min(g[3], t[3]) - max(g[1], t[1])
    area = (g[2] - g[0]) * (g[3] - g[1])
    return w > 0 and h > 0 and area > 0 and w * h >= 0.5 * area


def _numeric_literal(text: str) -> bool:
    value = nfkc(text).strip()
    return bool(NUMBER_TOKEN.fullmatch(value) or DATE_TOKEN.fullmatch(value))


def _cited_cells(page: PageIR, critical_atoms: set[str]) -> set[str]:
    atoms = {a.atom_id: a for a in page.atoms}
    cited_cells: set[str] = set()
    for atom_id in critical_atoms:
        atom = atoms.get(atom_id)
        while atom is not None and atom.kind != "cell":
            atom = atoms.get(atom.parent_id or "")
        if atom:
            cited_cells.add(atom.atom_id)
    return cited_cells


def _table_diagnoses(rev: DocumentRevision, critical_atoms: set[str]) -> list[Diagnosis]:
    """A ruled table whose cells hold ink but no read text (or text read across the rules) is repaired
    as one region; coverage gaps inside it are absorbed so the table is not re-read twice."""
    out: list[Diagnosis] = []
    for page in rev.pages:
        cited_cells = _cited_cells(page, critical_atoms)
        cells: dict[str, list[Any]] = {}
        for a in page.atoms:
            if a.kind == "cell" and a.parent_id and a.polygon:
                cells.setdefault(a.parent_id, []).append(a)
        for t in page.atoms:
            if t.kind != "table" or not t.polygon:
                continue
            mine = cells.get(t.atom_id, [])
            unfilled = [c for c in mine if c.attributes.get("content") in UNFILLED]
            if not unfilled:
                continue
            out.append(
                Diagnosis(
                    f"dg-{t.atom_id}",
                    "table_unread",
                    page.page_index,
                    _bbox(t.polygon),
                    [f"TABLE_CELLS_UNREAD:{len(unfilled)}"],
                    {
                        "cells": [list(_bbox(c.polygon)) for c in mine],
                        "filled": sum(1 for c in mine if c.attributes.get("content") == "text"),
                        "protected_cells": [
                            {"box": list(_bbox(c.polygon)), "text": c.text}
                            for c in mine
                            if c.text
                            and (
                                ":" in c.text
                                or "：" in c.text
                                or (
                                    c.attributes.get("content") == "text"
                                    and c.atom_id in cited_cells
                                    and _numeric_literal(c.text)
                                )
                            )
                        ],
                    },
                    "medium",
                    [t.atom_id],
                )
            )
    return out


VSTACK_MAX_CHARS = 2  # a line-engine fragment of a vertical label: one or two upright glyphs
VSTACK_MIN_CHARS = 3  # outside a ruled cell; inside one, two fragments sharing the cell suffice
VSTACK_PITCH = 2.0  # vertical gap between fragments, in glyph widths (one glyph lost to a neighbour line)
VSTACK_MARGIN = 1.2  # region margin above/below in glyph widths, for end glyphs the engine dropped


def _cjk(text: str) -> bool:
    return all(ord(c) >= 0x2E80 for c in text)


def _vertical_stacks(rev: DocumentRevision) -> list[Diagnosis]:
    """Columns of one- or two-glyph CJK lines stacked tightly on the same x - how a horizontal-line
    engine shreds a vertical label such as 购买方信息. Inside a ruled table all fragments must share one
    cell (values stacked down a data column sit in different cells). The ROI worker re-checks the ink
    before anything is recognized; this only proposes the region."""
    out: list[Diagnosis] = []
    for page in rev.pages:
        idx = {a.atom_id: a for a in page.atoms}
        frags = []
        for a in page.atoms:
            t = "".join((a.text or "").split())
            if a.kind != "line" or not a.polygon or not 1 <= len(t) <= VSTACK_MAX_CHARS or not _cjk(t):
                continue
            b = _bbox(a.polygon)
            if b[2] - b[0] <= 0 or b[2] - b[0] > 1.5 * (b[3] - b[1]):
                continue
            parent = idx.get(a.parent_id or "")
            frags.append((a.atom_id, b, len(t), parent.atom_id if parent and parent.kind == "cell" else None))
        frags.sort(key=lambda f: (f[1][1], f[1][0]))
        groups: list[list[tuple[str, Box, int, str | None]]] = []
        for f in frags:
            for g in groups:
                last = g[-1][1]
                w = max(f[1][2] - f[1][0], last[2] - last[0])
                overlap = min(f[1][2], last[2]) - max(f[1][0], last[0])
                if (
                    f[3] == g[-1][3]
                    and overlap >= 0.5 * min(f[1][2] - f[1][0], last[2] - last[0])
                    and 0 <= f[1][1] - last[3] + 0.25 * w <= VSTACK_PITCH * w
                ):
                    g.append(f)
                    break
            else:
                groups.append([f])
        for k, g in enumerate(groups):
            chars = sum(f[2] for f in g)
            cell = g[0][3]
            if len(g) < 2 or chars < (2 if cell is not None else VSTACK_MIN_CHARS):
                continue
            w = max(f[1][2] - f[1][0] for f in g)
            region = (  # engines box the glyph body; strokes reach further, so a glyph width each side
                min(f[1][0] for f in g) - w,
                min(f[1][1] for f in g) - VSTACK_MARGIN * w,
                max(f[1][2] for f in g) + w,
                max(f[1][3] for f in g) + VSTACK_MARGIN * w,
            )
            cell_poly = idx[cell].polygon if cell is not None else None
            if cell_poly:  # the label fills its cell top to bottom; glyphs the engine dropped are in it
                c = _bbox(cell_poly)
                region = (max(region[0], c[0] + 3), c[1] + 3, min(region[2], c[2] - 3), c[3] - 3)
            out.append(
                Diagnosis(
                    f"dg-p{page.page_index}-vstack{k}",
                    "vertical_stack",
                    page.page_index,
                    region,
                    ["VERTICAL_STACK"],
                    {"fragments": len(g), "chars": chars, "cell": cell},
                    "medium",
                    [f[0] for f in g],
                )
            )
    return out


def _vertical_cell_fallbacks(rev: DocumentRevision) -> list[Diagnosis]:
    """A missed label cannot be discovered exclusively from the OCR fragments it failed to produce.

    Tall unread/conflicted ruled cells supply a bounded candidate independently of transcription.
    VSTACK still has to verify the actual ink forms a tight glyph column before an engine is called.
    Ordinary table rows are excluded. Cell bounds also protect glyphs clipped by a fragment detector.
    """
    out: list[Diagnosis] = []
    for page in rev.pages:
        for cell in page.atoms:
            if cell.kind != "cell" or cell.attributes.get("content") not in UNFILLED or not cell.polygon:
                continue
            x0, y0, x1, y1 = _bbox(cell.polygon)
            if x1 - x0 <= 4 or y1 - y0 < 2.5 * (x1 - x0):
                continue
            out.append(
                Diagnosis(
                    f"dg-{cell.atom_id}-vcell",
                    "vertical_stack",
                    page.page_index,
                    (x0 + 2, y0 + 2, x1 - 2, y1 - 2),
                    ["VERTICAL_CELL_CANDIDATE"],
                    {"cell": cell.atom_id, "source": "ruled_cell_geometry"},
                    "medium",
                    [cell.atom_id],
                )
            )
    return out


def diagnose(
    rev: DocumentRevision,
    verification: dict[str, Any],
    recog: dict[str, Any],
    fields: Sequence[dict[str, Any]],
    *,
    pending_split: bool = False,
    invoice_template: bool = False,
    purchase_template: bool = False,
    cny_pages: frozenset[int] = frozenset(),
) -> list[Diagnosis]:
    out: list[Diagnosis] = []
    critical_atoms = {
        ev.get("atom_id")
        for f in fields
        if f.get("critical")
        for ev in f.get("evidence", [])
        if ev.get("atom_id")
    }
    amount_refs = {
        (ev["page_index"], ev["atom_id"])
        for f in fields
        if AMOUNT_ALERTS.intersection(f.get("reasons", []))
        for ev in f.get("evidence", [])
    }
    if cny_pages:
        targets = {
            (c["citation"]["page_index"], c["citation"]["atom_id"])
            for f in fields
            if (c := f.get("cny_check"))
            and not c.get("continuation")
            and c["status"] == "unreadable"
            and c["computed"] is None
            and "ending_raw" not in c
        }
        for page in rev.pages:
            if page.page_index not in cny_pages:
                continue
            parents = {
                a.parent_id
                for a in page.atoms
                if a.kind == "word" and (page.page_index, a.atom_id) in targets
            }
            for line in page.atoms:
                if (
                    line.kind != "line"
                    or not line.polygon
                    or not line.candidate_ids
                    or (line.atom_id not in parents and (page.page_index, line.atom_id) not in targets)
                ):
                    continue
                if (
                    len(line.text) > 80
                    or "大写" not in line.text.replace(" ", "")
                    or "小写" in line.text.replace(" ", "")
                ):
                    continue
                out.append(
                    Diagnosis(
                        f"dg-{line.atom_id}-words",
                        "cny_words",
                        page.page_index,
                        _bbox(line.polygon),
                        ["CNY_WORDS_UNREADABLE"],
                        {"source_candidate_id": line.candidate_ids[0]},
                        "high",
                        [line.atom_id],
                        True,
                    )
                )
    if amount_refs or pending_split:
        for page in rev.pages:
            children: dict[str, list[Atom]] = {}
            for word in page.atoms:
                if word.kind == "word" and word.parent_id:
                    children.setdefault(word.parent_id, []).append(word)
            for line in page.atoms:
                prefix = line.attributes.get("amount_prefix_alert")
                if line.kind != "line" or not (prefix or line.attributes.get("amount_digit_alert")):
                    continue
                words = children.get(line.atom_id, [])
                if not pending_split and not any(
                    (page.page_index, a.atom_id) in amount_refs for a in (line, *words)
                ):
                    continue
                target = amount_target(line, words)
                if target:
                    out.append(
                        Diagnosis(
                            f"dg-{line.atom_id}-amount",
                            "amount_digit",
                            page.page_index,
                            target,
                            [PREFIX_ALERT if prefix else DIGIT_ALERT],
                            {"source_candidate_id": line.candidate_ids[0]},
                            "high",
                            [line.atom_id],
                            True,
                        )
                    )
    tables = _table_diagnoses(rev, {aid for aid in critical_atoms if aid})
    out += tables
    stacks = _vertical_stacks(rev)
    cells = _vertical_cell_fallbacks(rev)
    bounded_cells = {d.evidence["cell"] for d in cells}
    out += [d for d in stacks if d.evidence.get("cell") not in bounded_cells]
    out += cells
    table_boxes: dict[int, list[Box]] = {}
    for t in tables:
        if t.region is not None:
            table_boxes.setdefault(t.page_index, []).append(t.region)
    page_lines = {
        page.page_index: [
            (a.atom_id, _bbox(a.polygon), a.text or "")
            for a in page.atoms
            if a.kind == "line" and a.polygon and (a.text or "").strip()
        ]
        for page in rev.pages
    }
    for pidx, rep in sorted(verification.get("coverage", {}).items(), key=lambda kv: int(kv[0])):
        if rep.get("status") != "gaps":
            continue
        raw = [(float(g[0]), float(g[1]), float(g[2]), float(g[3])) for g in rep.get("gap_regions", [])]
        mine = table_boxes.get(int(pidx), [])
        raw = [g for g in raw if not any(_mostly_inside(g, t) for t in mine)]
        for i, g in enumerate(merge_row_gaps(raw)):
            row = _row_lines(g, page_lines.get(int(pidx), []))
            region = (
                min([g[0], *(b[0] for _, b, _ in row)]),
                min([g[1], *(b[1] for _, b, _ in row)]),
                max([g[2], *(b[2] for _, b, _ in row)]),
                max([g[3], *(b[3] for _, b, _ in row)]),
            )
            evidence: dict[str, Any] = {"sources": rep.get("sources", []), "merged_from": len(raw)}
            if row:
                evidence |= {
                    "gap": list(g),
                    "row_chars": sum(len("".join(t.split())) for _, _, t in row),
                }
            out.append(
                Diagnosis(
                    f"dg-p{pidx}-gap{i}",
                    "missing_region",
                    int(pidx),
                    region,
                    ["COVERAGE_GAP"] + (["ROW_TRUNCATED"] if row else []),
                    evidence,
                    "high",
                    [a for a, _, _ in row],
                )
            )
    for page in rev.pages:
        for a in page.atoms:
            if a.kind != "line":
                continue
            if a.disposition.value == "needs_review" and a.polygon:
                out.append(
                    Diagnosis(
                        f"dg-{a.atom_id}",
                        "critical_conflict",
                        page.page_index,
                        _bbox(a.polygon),
                        ["ATOM_NEEDS_REVIEW"],
                        {"candidate_ids": list(a.candidate_ids)},
                        "high" if a.atom_id in critical_atoms else "medium",
                        [a.atom_id],
                        a.atom_id in critical_atoms,
                    )
                )
            elif a.disposition.value == "unreadable":
                out.append(
                    Diagnosis(
                        f"dg-{a.atom_id}",
                        "unreadable",
                        page.page_index,
                        _bbox(a.polygon) if a.polygon else None,
                        ["UNREADABLE"],
                        {},
                        "low",
                        [a.atom_id],
                    )
                )
    for pidx, engines in recog.get("engines", {}).items():
        failed = sorted(e for e, v in engines.items() if v.get("status") != "ok")
        if failed and not any(v.get("status") == "ok" for v in engines.values()):
            out.append(
                Diagnosis(
                    f"dg-p{pidx}-engines",
                    "page_engine_failed",
                    int(pidx),
                    None,
                    [f"ENGINE_FAILED:{e}" for e in failed],
                    {"errors": {e: engines[e].get("error") for e in failed}},
                    "high",
                )
            )
    if purchase_template and not pending_split:
        out.extend(_party_gaps(rev, fields, cny_pages, out))
        out.extend(_name_lines(rev, fields, cny_pages, out))
        out.extend(_format_lines(rev, fields, cny_pages, out))
    if invoice_template and not pending_split:
        _identify_invoice_gap(rev, fields, out)
    return out


def _identify_invoice_gap(
    rev: DocumentRevision, fields: Sequence[dict[str, Any]], diagnoses: list[Diagnosis]
) -> None:
    """Refine a single left-edge gap. No extra call, no replacement of adjacent lines."""
    if not any(
        f.get("name") == "invoice_no"
        and f.get("raw") is None
        and f.get("normalized") is None
        and not f.get("alternatives")
        and not f.get("evidence")
        and "FIELD_NOT_FOUND" in f.get("reasons", [])
        for f in fields
    ):
        return
    line = incomplete_header(rev)
    if not line or not line.polygon:
        return
    affected = [d for d in diagnoses if line.atom_id in d.atom_ids]
    if len(affected) != 1:
        return
    row = affected[0]
    x, y, _, bottom = _bbox(line.polygon)
    gap = row.evidence.get("gap")
    if (
        row.kind == "missing_region"
        and row.atom_ids == [line.atom_id]
        and gap
        and 0 < x - gap[0] <= 2 * (bottom - y)
        and gap[2] <= x + 2
    ):
        row.kind = "invoice_label"
        row.reason_codes.append("INVOICE_LABEL_INCOMPLETE")
        row.evidence["source_candidate_id"] = line.candidate_ids[0]
        row.critical_field = True


def _party_gaps(
    rev: DocumentRevision,
    fields: Sequence[dict[str, Any]],
    chinese_pages: frozenset[int],
    other: list[Diagnosis],
) -> list[Diagnosis]:
    """Find collapsed OCR lines. Geometry only schedules a reread, never assigns a role."""
    missing = sorted(
        f["name"]
        for f in fields
        if f.get("name") in {"party_a", "party_b"}
        and f.get("raw") is None
        and f.get("normalized") is None
        and not f.get("alternatives")
        and not f.get("evidence")
        and "FIELD_NOT_FOUND" in f.get("reasons", [])
    )
    if not missing:
        return []
    occupied = {e.get("atom_id") for f in fields for e in f.get("evidence", [])}
    occupied.update(a for d in other for a in d.atom_ids)
    result: list[Diagnosis] = []
    for p in rev.pages:
        scan = p.deskew
        if not (
            p.page_index in chinese_pages
            and scan
            and scan.recovery_artifact_id
            and scan.recovery
            and scan.recovery.method in LINE_METHODS
            and scan.recovery.applied
            and (scan.angle_ccw or (scan.recovery.red_pixels and scan.recovery.length))
        ):
            continue
        protected = {w.parent_id for w in p.atoms if w.atom_id in occupied}
        cells = {a.atom_id for a in p.atoms if a.kind == "cell"}
        for a in p.atoms:
            if not (
                a.kind == "line"
                and a.polygon
                and a.disposition.value == "provisional"
                and len(a.candidate_ids) == 1
                and a.atom_id not in occupied
                and a.atom_id not in protected
                and re.fullmatch(r"[A-Za-z]{1,4}", a.text.strip())
            ):
                continue
            x, y, right, bottom = box = _bbox(a.polygon)
            height = bottom - y
            # More than three glyph widths per reported Latin character on
            # a line wide enough to contain a label and an organization name.
            if not (
                32 <= height <= 160 and max(7, len(a.text.strip()) * 3) * height <= right - x <= 48 * height
            ):
                continue
            if a.parent_id in cells:
                continue
            result.append(
                Diagnosis(
                    f"dg-{a.atom_id}-party",
                    "party_line",
                    p.page_index,
                    box,
                    ["COLLAPSED_CONTRACT_LINE"],
                    {
                        "source_candidate_id": a.candidate_ids[0],
                        "missing": missing,
                        "observed_chars": len(a.text.strip()),
                    },
                    "medium",
                    [a.atom_id],
                )
            )
            if len(result) >= 4:
                return result
    return result


def _name_lines(
    rev: DocumentRevision,
    fields: Sequence[dict[str, Any]],
    chinese_pages: frozenset[int],
    other: list[Diagnosis],
) -> list[Diagnosis]:
    """At most one existing unambiguous citation per role. Never infer names from a blank slot."""
    occupied = {atom for d in other for atom in d.atom_ids}
    result: list[Diagnosis] = []
    for f in fields:
        role = f.get("name")
        if (
            role not in {"party_a", "party_b", "signer"}
            or "LOW_SCORE_NAME" not in f.get("reasons", [])
            or f.get("alternatives")
            or len(f.get("evidence", [])) != 1
            or not f.get("raw")
            or f["raw"] != f.get("normalized")
        ):
            continue
        ref = f["evidence"][0]
        page = next((p for p in rev.pages if p.page_index == ref.get("page_index")), None)
        if (
            not page
            or page.page_index not in chinese_pages
            or not page.deskew
            or not page.deskew.recovery
            or page.deskew.recovery.method != RECOVERY_METHOD
        ):
            continue
        line = next((a for a in page.atoms if a.atom_id == ref.get("atom_id")), None)
        if (
            not line
            or line.kind != "line"
            or line.atom_id in occupied
            or not line.polygon
            or not line.text_span
            or len(line.candidate_ids) != 1
            or line.disposition.value != "provisional"
            or literal_name(line.text, role) != f["raw"]
        ):
            continue
        start = line.text_span[1] - len(f["raw"])
        if list(ref.get("text_span") or []) != [start, line.text_span[1]]:
            continue
        ranges = [
            [w.text_span[0] - start, w.text_span[1] - start]
            for w in page.atoms
            if w.kind == "word"
            and w.parent_id == line.atom_id
            and w.polygon
            and w.text_span
            and start <= w.text_span[0] < w.text_span[1] <= line.text_span[1]
            and (w.attributes.get("weak_word_v1") or w.attributes.get("weak_name_word_v2"))
        ]
        box = _bbox(line.polygon)
        if not ranges or not 32 <= box[3] - box[1] <= 160:
            continue
        result.append(
            Diagnosis(
                f"dg-{line.atom_id}-name",
                "name_line",
                page.page_index,
                box,
                ["LOW_SCORE_NAME"],
                {"role": role, "ranges": ranges, "source_candidate_id": line.candidate_ids[0]},
                "low",
                [line.atom_id],
            )
        )
        if len(result) >= 3:
            break
    return result


def _format_lines(
    rev: DocumentRevision,
    fields: Sequence[dict[str, Any]],
    chinese_pages: frozenset[int],
    other: list[Diagnosis],
) -> list[Diagnosis]:
    occupied = {atom for d in other for atom in d.atom_ids}
    result: list[Diagnosis] = []
    for f in fields:
        if f.get("name") not in FORMAT_ERRORS or len(f.get("evidence", [])) != 1:
            continue
        ref = f["evidence"][0]
        page = next((p for p in rev.pages if p.page_index == ref.get("page_index")), None)
        if not page or page.page_index not in chinese_pages:
            continue
        line = next((a for a in page.atoms if a.atom_id == ref.get("atom_id")), None)
        if (
            not line
            or line.kind != "line"
            or line.atom_id in occupied
            or not line.polygon
            or not line.text_span
            or len(line.candidate_ids) != 1
            or not format_source(f, line.text)
        ):
            continue
        end = line.text_span[1]
        if list(ref.get("text_span") or []) != [end - len(f["raw"]), end]:
            continue
        box = _bbox(line.polygon)
        if not 14 <= box[3] - box[1] <= 160:
            continue
        result.append(
            Diagnosis(
                f"dg-{line.atom_id}-format",
                "format_line",
                page.page_index,
                box,
                ["CONTRACT_FORMAT_REREAD"],
                {"field": f["name"], "source_candidate_id": line.candidate_ids[0]},
                "high" if f["name"] == "amount" else "medium",
                [line.atom_id],
                bool(f.get("critical")),
            )
        )
        if len(result) == len(FORMAT_ERRORS):
            break
    return result


def price_regions(
    rev: DocumentRevision, approved: set[int], price_ids: set[str], *, reader: str = "E09"
) -> list[Diagnosis]:
    return _contract_regions(rev, approved, price_ids, signing=False, reader=reader)


def date_regions(
    rev: DocumentRevision, approved: set[int], date_ids: set[str], *, reader: str = "E09"
) -> list[Diagnosis]:
    return _contract_regions(rev, approved, date_ids, signing=True, reader=reader)


def mobile_regions(
    rev: DocumentRevision, eligible: set[int], ids: set[str], *, signing: bool
) -> list[Diagnosis]:
    return _contract_regions(rev, eligible, ids, signing=signing, mobile=True)


def mobile_date_regions(
    rev: DocumentRevision, eligible: set[int], ids: set[str], field: dict[str, Any]
) -> list[Diagnosis]:
    """When the first reading conflicts, inspect one other cited day within the same page scope."""
    from omniocr.repair.date_band import regional_date

    selected = mobile_regions(rev, eligible, ids, signing=True)
    if not ids or not selected or len(selected) >= 8 or "FIELD_CONFLICT" not in field.get("reasons", []):
        return selected
    free = eligible - {d.page_index for d in selected}
    if not free:
        return selected
    by_id = {
        a.atom_id: a for page in rev.pages if page.page_index in free for a in page.atoms if a.kind == "line"
    }
    for alt in field.get("alternatives", [])[:10]:
        atom = by_id.get(alt.get("atom_id"))
        if not atom or not atom.text_span or not alt.get("value") or alt["value"] == field.get("normalized"):
            continue
        ref = alt.get("citation") or {}
        if (
            ref.get("atom_id") != atom.atom_id
            or ref.get("page_index") != atom.page_index
            or ref.get("document_id") != rev.document_id
            or ref.get("revision") != rev.revision
            or ref.get("text_stream_id") != rev.text_stream_id
            or ref.get("source_sha256") != rev.source_sha256
        ):
            continue
        span = ref.get("text_span")
        if (
            not isinstance(span, (list, tuple))
            or len(span) != 2
            or not all(type(i) is int for i in span)
            or not atom.text_span[0] <= span[0] < span[1] <= atom.text_span[1]
        ):
            continue
        read = regional_date([atom.text])
        if (
            read["status"] != "day"
            or read["normalized"] != alt["value"]
            or read["raw"] != alt.get("raw")
            or rev.text[slice(*span)] != read["raw"]
        ):
            continue
        extra = mobile_regions(rev, {atom.page_index}, {atom.atom_id}, signing=True)
        if extra and extra[0].atom_ids == [atom.atom_id]:
            return [*selected, *extra]
    return selected


def _fit_price_rows(page: PageIR, anchor: Atom, band: Box, original: dict[str, Any]) -> Box:
    """Move a fixed-size crop only to cover both printed rows and their aligned page boxes."""
    from omniocr.domain.geometry import polygon_bbox
    from omniocr.repair.mobile_band import _bounds, _same_column

    if (
        not re.search(r"[￥¥][0-9,，.．]{1,12}$", anchor.text.rstrip())
        or not anchor.parent_id
        or anchor.reading_order is None
    ):
        return band
    following = min(
        (
            a
            for a in page.atoms
            if a.kind == "line" and a.reading_order is not None and a.reading_order > anchor.reading_order
        ),
        key=lambda a: (a.reading_order, a.atom_id),
        default=None,
    )
    if (
        not following
        or following.parent_id != anchor.parent_id
        or following.localization != "native"
        or not re.match(r"[0-9,，.．]{1,15}元?[）)][（(]含税[）)]", following.text.lstrip())
    ):
        return band
    boxes = _bounds([anchor.polygon, following.polygon])
    if not boxes or not _same_column(*boxes):
        return band
    for row in (anchor, following):
        if not row.polygon:
            return band
        for key in row.candidate_ids:
            cand = original.get(key)
            if (
                not cand
                or cand.page_index != page.page_index
                or cand.localization != "native"
                or not (extra := _bounds([cand.polygon]))
                or polygon_bbox(row.polygon).iou(polygon_bbox(cand.polygon)) < 0.5
            ):
                continue
            boxes.extend(extra)
    upper, lower = min(box[1] for box in boxes), max(box[3] for box in boxes)
    if band[1] <= upper and lower <= band[3]:
        return band
    height = int(band[3] - band[1])
    if not page.height_px or upper < 0 or lower > page.height_px or ceil(lower) - int(upper) > height:
        return band
    start = min(page.height_px - height, max(0, (int(upper) + ceil(lower) - height) // 2))
    return (band[0], float(start), band[2], float(start + height))


def _contract_regions(
    rev: DocumentRevision,
    approved: set[int],
    field_ids: set[str],
    *,
    signing: bool,
    mobile: bool = False,
    reader: str = "E09",
) -> list[Diagnosis]:
    """Select a single band per pinned page from the original located OCR lines."""
    from omniocr.repair.date_band import date_cue
    from omniocr.repair.price_band import explicit_total_cue, price_cue

    ranked: list[tuple[int, Diagnosis]] = []
    if reader not in ("E09", "E10"):
        return []
    engines = {"E09", "E10"} if mobile else {reader}
    original = {
        c.candidate_id: c for c in rev.candidates if c.engine_id in engines and c.granularity == "line"
    }
    originals = set(original)
    for page in rev.pages:
        if page.page_index not in approved or not page.height_px or not page.width_px:
            continue
        anchors = field_ids | {
            a.parent_id for a in page.atoms if a.kind == "word" and a.atom_id in field_ids and a.parent_id
        }
        best: Diagnosis | None = None
        best_score = 0
        for atom in page.atoms:
            if (
                atom.kind != "line"
                or not atom.polygon
                or atom.localization != "native"
                or not atom.text_span
                or not originals.intersection(atom.candidate_ids)
            ):
                continue
            cue = date_cue(atom.text) if signing else price_cue(atom.text)
            if not cue:
                continue
            explicit = not signing and explicit_total_cue(atom.text)
            anchored = atom.atom_id in anchors
            if anchors and not anchored and not explicit and not signing:
                continue
            # Score selection only. Never attach an alternate region to a field as evidence.
            score = cue[0] + 32 * int(explicit) + 2 * int(anchored)
            if score <= best_score:
                continue
            _, top, _, bottom = _bbox(atom.polygon)
            if not 8 <= bottom - top <= 180:
                continue
            margin = context_margin(page.width_px, ceil(bottom) - int(top), page.render_dpi or 200)
            if margin is None:
                continue
            if mobile:
                from omniocr.repair.mobile_band import BASE_PIXELS

                margin = min(margin, BASE_PIXELS // page.width_px - (ceil(bottom) - int(top)))
                if margin < 0:
                    continue
            above = round(margin * 104 / 353)
            band = (
                0.0,
                max(0.0, float(int(top) - above)),
                float(page.width_px),
                min(float(page.height_px), float(ceil(bottom) + margin - above)),
            )
            if band[3] - band[1] >= page.height_px:
                continue
            if mobile and explicit:
                band = _fit_price_rows(page, atom, band, original)
            best = Diagnosis(
                f"dg-p{page.page_index}-date-band" if signing else f"dg-p{page.page_index}-price-band",
                "date_band" if signing else "price_band",
                page.page_index,
                band,
                ["CONTRACT_DATE_BAND" if signing else "CONTRACT_PRICE_BAND"],
                {
                    "term": cue[1],
                    "explicit_total": explicit,
                    "cue_priority": score,
                    **({"mobile_pdf400": True} if mobile else {}),
                },
                "high",
                [atom.atom_id],
                True,
            )
            best_score = score
        if best:
            ranked.append((best_score, best))
    # Do not expand the number of regions when the initial extractor provided an anchor.
    limit = min(len(field_ids), 8) if field_ids else 8
    ranked.sort(key=lambda row: (-row[0], row[1].page_index))
    return [diagnosis for _, diagnosis in ranked[:limit]]
