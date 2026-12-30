"""Table structure: cells from a ruled grid, text assignment, cross-page linkage and exports (FR-04 P1).

Cells keep (row, col, rowspan, colspan, content, polygon, confidence, source). Missing content stays
``None`` - no cell is filled in. Span detection is unverified unless a source asserts it. HTML is the
structural export (escaped); Markdown only for simple tables, otherwise it degrades with a warning."""

from __future__ import annotations

import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

Box = tuple[float, float, float, float]


@dataclass
class Cell:
    row: int
    col: int
    box: Box | None
    content: str | None = None
    rowspan: int = 1
    colspan: int = 1
    confidence: float | None = None
    source: str = "cv_aux"
    atom_ids: list[str] = field(default_factory=list)


@dataclass
class Table:
    table_id: str
    page_index: int
    cells: list[Cell]
    spans: str = "unverified"
    continues_from: str | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def n_rows(self) -> int:
        return 1 + max((c.row + c.rowspan - 1 for c in self.cells), default=-1)

    @property
    def n_cols(self) -> int:
        return 1 + max((c.col + c.colspan - 1 for c in self.cells), default=-1)

    def row(self, r: int) -> list[str | None]:
        cells = sorted((c for c in self.cells if c.row == r), key=lambda c: c.col)
        return [c.content for c in cells]


def from_grid(table_id: str, page_index: int, grid_cells: Sequence[Mapping[str, Any]]) -> Table:
    cells = [
        Cell(
            int(g["row"]),
            int(g["col"]),
            (float(g["box"][0]), float(g["box"][1]), float(g["box"][2]), float(g["box"][3])),
        )
        for g in grid_cells
    ]
    return Table(table_id, page_index, cells)


def assign_text(table: Table, lines: Sequence[tuple[str, str, Box]], min_overlap: float = 0.6) -> list[str]:
    """Assign each (atom_id, text, box) to the cell holding most of its area. Returns atom ids that
    straddle cells (left unassigned and reported, not split)."""
    straddling: list[str] = []
    for atom_id, text, b in lines:
        area = max(1e-9, (b[2] - b[0]) * (b[3] - b[1]))
        best, frac = None, 0.0
        for c in table.cells:
            if c.box is None:
                continue
            ix = max(0.0, min(b[2], c.box[2]) - max(b[0], c.box[0]))
            iy = max(0.0, min(b[3], c.box[3]) - max(b[1], c.box[1]))
            f = ix * iy / area
            if f > frac:
                best, frac = c, f
        if best is None or frac < min_overlap:
            if frac > 0:
                straddling.append(atom_id)
            continue
        best.content = text if best.content is None else f"{best.content} {text}"
        best.atom_ids.append(atom_id)
    if straddling:
        table.warnings.append(f"straddling_text:{len(straddling)}")
    return straddling


def link_continuations(tables: Sequence[Table]) -> None:
    """Table on page n+1 continues the last table on page n when column counts match and either the
    header row repeats verbatim or the new table has no header-like first row."""
    by_page: dict[int, list[Table]] = {}
    for t in tables:
        by_page.setdefault(t.page_index, []).append(t)
    for p, ts in by_page.items():
        prev = by_page.get(p - 1)
        if not prev or not ts:
            continue
        a, b = prev[-1], ts[0]
        if a.n_cols != b.n_cols or a.n_cols == 0:
            continue
        if b.row(0) == a.row(0):
            b.continues_from = a.table_id
            b.warnings.append("repeated_header_row")
        elif _numericish(b.row(0)) and not _numericish(a.row(0)):
            b.continues_from = a.table_id


def _numericish(row: list[str | None]) -> bool:
    vals = [v for v in row if v]
    return bool(vals) and sum(any(ch.isdigit() for ch in v) for v in vals) / len(vals) >= 0.5


def to_html(t: Table) -> str:
    rows = []
    for r in range(t.n_rows):
        tds = []
        for c in sorted((c for c in t.cells if c.row == r), key=lambda c: c.col):
            attrs = ""
            if c.rowspan > 1:
                attrs += f' rowspan="{c.rowspan}"'
            if c.colspan > 1:
                attrs += f' colspan="{c.colspan}"'
            tds.append(f"<td{attrs}>{html.escape(c.content or '')}</td>")
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return f'<table data-table-id="{html.escape(t.table_id)}">' + "".join(rows) + "</table>"


def to_markdown(t: Table) -> tuple[str | None, list[str]]:
    """Simple tables only; spans, multi-line cells or pipes degrade to HTML with a warning."""
    if any(c.rowspan > 1 or c.colspan > 1 for c in t.cells):
        return None, ["markdown_degraded:spans"]
    if any(c.content and ("\n" in c.content or "|" in c.content) for c in t.cells):
        return None, ["markdown_degraded:cell_content"]
    lines = []
    for r in range(t.n_rows):
        lines.append("| " + " | ".join(v or "" for v in t.row(r)) + " |")
        if r == 0:
            lines.append("|" + "---|" * t.n_cols)
    return "\n".join(lines), []
