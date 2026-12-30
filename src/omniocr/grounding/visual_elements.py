"""FR-14.8: structured visual elements each carry their own evidence.

Tables → per-cell atoms (row/col/span, own polygon); checkboxes → state with fill ratio and bound
label (ambiguous → ``unknown``); formulas, captions/legends, stamps and signatures → own atoms.
Chart data values are only emitted when a data point has its own text evidence; otherwise the
value stays ``None`` with a reason — a value is never read off bar heights or pixel positions.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Literal

from omniocr.domain.geometry import Point
from omniocr.domain.ir import Atom, Localization
from omniocr.domain.states import QualityDisposition

CHECKED_MIN = 0.12
UNCHECKED_MAX = 0.04


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[Point]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


@dataclass(frozen=True)
class CellSpec:
    row: int
    col: int
    box: tuple[float, float, float, float]
    text: str = ""
    row_span: int = 1
    col_span: int = 1
    empty_verified: bool = False  # true blank cell vs. unread cell


def table_atoms(
    page_index: int,
    table_id: str,
    box: tuple[float, float, float, float],
    cells: list[CellSpec],
    localization: Localization = "native",
) -> list[Atom]:
    seen: set[tuple[int, int]] = set()
    out = [
        Atom(
            atom_id=table_id,
            parent_id=None,
            page_index=page_index,
            kind="table",
            reading_order=0,
            polygon=_rect(*box),
            localization=localization,
            granularity="block",
            attributes={
                "rows": max((c.row + c.row_span for c in cells), default=0),
                "cols": max((c.col + c.col_span for c in cells), default=0),
            },
        )
    ]
    for i, c in enumerate(sorted(cells, key=lambda c: (c.row, c.col))):
        if (c.row, c.col) in seen:
            raise ValueError(f"duplicate cell r{c.row}c{c.col}")
        seen.add((c.row, c.col))
        x0, y0, x1, y1 = c.box
        if not (box[0] - 1 <= x0 < x1 <= box[2] + 1 and box[1] - 1 <= y0 < y1 <= box[3] + 1):
            raise ValueError(f"cell r{c.row}c{c.col} outside table")
        out.append(
            Atom(
                atom_id=f"{table_id}-r{c.row}c{c.col}",
                parent_id=table_id,
                page_index=page_index,
                kind="cell",
                reading_order=i,
                text=c.text,
                polygon=_rect(*c.box),
                localization=localization,
                granularity="cell",
                attributes={
                    "row": c.row,
                    "col": c.col,
                    "row_span": c.row_span,
                    "col_span": c.col_span,
                    "content": "text" if c.text else ("empty" if c.empty_verified else "unread"),
                },
            )
        )
    return out


def checkbox_atom(
    page_index: int,
    atom_id: str,
    box: tuple[float, float, float, float],
    fill_ratio: float | None,
    label_atom_id: str | None,
    localization: Localization = "native",
) -> Atom:
    if fill_ratio is None:
        state = "unknown"
    elif fill_ratio >= CHECKED_MIN:
        state = "checked"
    elif fill_ratio <= UNCHECKED_MAX:
        state = "unchecked"
    else:
        state = "unknown"
    return Atom(
        atom_id=atom_id,
        parent_id=None,
        page_index=page_index,
        kind="checkbox",
        reading_order=0,
        polygon=_rect(*box),
        localization=localization,
        granularity="block",
        disposition=QualityDisposition.NEEDS_REVIEW if state == "unknown" else QualityDisposition.PROVISIONAL,
        attributes={"state": state, "fill_ratio": fill_ratio, "label_atom_id": label_atom_id},
    )


def region_atom(
    page_index: int,
    atom_id: str,
    kind: Literal["formula", "caption", "stamp", "signature", "figure"],
    box: tuple[float, float, float, float],
    text: str = "",
    localization: Localization = "native",
    parent_id: str | None = None,
    **attributes: str | int | float | bool | None,
) -> Atom:
    return Atom(
        atom_id=atom_id,
        parent_id=parent_id,
        page_index=page_index,
        kind=kind,
        reading_order=0,
        text=text,
        polygon=_rect(*box),
        localization=localization,
        granularity="block",
        attributes=dict(attributes),
    )


@dataclass(frozen=True)
class ChartPoint:
    series: str
    category: str
    value: float | None
    evidence_atom_id: str | None
    reason: str | None = None
    raw_label: str | None = None
    unit: str | None = None


@dataclass
class Chart:
    figure: Atom
    caption: Atom | None
    legend: list[Atom] = field(default_factory=list)
    points: list[ChartPoint] = field(default_factory=list)


def chart_point(series: str, category: str, label_atom: Atom | None) -> ChartPoint:
    """A value exists only if a visible data label was read; never inferred from geometry."""
    if label_atom is None or not label_atom.text.strip() or label_atom.polygon is None:
        return ChartPoint(series, category, None, None, "no_visible_data_label")
    raw = label_atom.text
    text = raw.strip().replace("−", "-").replace("％", "%")
    match = re.fullmatch(
        r"([+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*(%)?", text
    )
    if match:
        value = float(match[1].replace(",", ""))
        if math.isfinite(value):
            return ChartPoint(series, category, value, label_atom.atom_id, raw_label=raw, unit=match[2])
    return ChartPoint(series, category, None, label_atom.atom_id, "label_not_numeric", raw)
