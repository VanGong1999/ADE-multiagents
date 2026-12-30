"""Table header resolution (FR-18.3).

Cells are placed on an occupancy grid; spans outside the table, overlapping cells and holes are reported
as problems, never repaired by guessing. The header band is the rows covered by the cells that start in
row 0 (a two-row header shows up as row-0 cells spanning two rows); an explicit header row count
overrides that. Split column groups can also have a second row of leaf headings.
Each leaf column's header path is the header texts covering it from top to bottom. A
unit written in a header (``金额（元）``, ``Amount (USD)``, ``单位：万元``) binds to every data cell under it.
A stub column (row headers) is recognised only when its data cells are text, not numbers. A data cell
whose column has no header text is ``unknown`` rather than assigned to a neighbour's header."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import Atom

UNIT = re.compile(r"(?:单位[:：]\s*(?P<a>[^\s)）]+))|[（(](?P<b>[^()（）]{1,8})[)）]\s*$")
NUMERIC = re.compile(r"^[\s¥$€£+\-]*[\d,，.]+%?\s*$")
UNIT_WORDS = {
    "元",
    "万元",
    "亿元",
    "千元",
    "美元",
    "USD",
    "CNY",
    "RMB",
    "EUR",
    "%",
    "kg",
    "吨",
    "个",
    "件",
    "台",
}


@dataclass(frozen=True)
class CellInfo:
    atom_id: str
    row: int
    col: int
    row_span: int
    col_span: int
    text: str
    role: str  # header | stub | data | unknown
    header_path: tuple[str, ...] = ()
    row_path: tuple[str, ...] = ()
    unit: str | None = None


@dataclass
class TableModel:
    table_id: str
    page_index: int
    rows: int
    cols: int
    header_rows: int
    stub_cols: int
    columns: dict[int, tuple[str, ...]]
    units: dict[int, str]
    cells: dict[str, CellInfo]
    problems: list[dict[str, Any]] = field(default_factory=list)

    def data_rows(self) -> list[int]:
        return sorted({c.row for c in self.cells.values() if c.role in ("data", "unknown", "stub")})

    def to_json(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "page_index": self.page_index,
            "rows": self.rows,
            "cols": self.cols,
            "header_rows": self.header_rows,
            "stub_cols": self.stub_cols,
            "columns": {str(k): list(v) for k, v in self.columns.items()},
            "units": {str(k): v for k, v in self.units.items()},
            "problems": self.problems,
        }


def unit_of(text: str) -> str | None:
    m = UNIT.search(text)
    if not m:
        return None
    u = (m.group("a") or m.group("b") or "").strip()
    return u if u in UNIT_WORDS or m.group("a") else None


def _strip_unit(text: str) -> str:
    # Parentheses also contain role names or currencies outside the known list.
    # Keep such qualifiers verbatim instead of silently erasing distinctions.
    if not unit_of(text):
        return text.strip()
    return UNIT.sub("", text).strip() or text.strip()


def _looks_like_data(row0: list[Atom], row1: list[Atom], pos: Any) -> bool:
    """Row 0 is data when it has numeric cells and row 1 has numbers in exactly the same columns."""

    def numeric_cols(row: list[Atom]) -> set[int]:
        return {pos(c)[1] for c in row if c.text.strip() and NUMERIC.match(c.text)}

    n0 = numeric_cols(row0)
    return bool(n0) and bool(row1) and n0 == numeric_cols(row1)


def grouped_headings(readings: dict[tuple[int, int, int, int], str]) -> bool:
    """Two levels even without vertical merges. Require child labels above numeric observations."""
    parents = [(c, cs, text.strip()) for (r, c, _, cs), text in readings.items() if r == 0]
    groups = [(c, cs) for c, cs, text in parents if cs > 1 and text]
    if len(parents) < 2 or not groups:
        return False
    # Only accept numeric group headings as calendar years. A single row
    # of quantities followed by names is not a time series.
    if any(
        NUMERIC.fullmatch(t) and (cs == 1 or not re.fullmatch(r"(?:19|20)[0-9]{2}", t))
        for _, cs, t in parents
    ):
        return False
    children = {c: t.strip() for (r, c, rs, cs), t in readings.items() if r == 1 and rs == cs == 1}
    if any(NUMERIC.fullmatch(t.strip()) for (r, _, _, _), t in readings.items() if r == 1):
        return False
    values = {
        c for (r, c, _, cs), t in readings.items() if r == 2 and cs == 1 and NUMERIC.fullmatch(t.strip())
    }
    for start, width in groups:
        labels = [children.get(i, "") for i in range(start, start + width)]
        if not all(labels) or len(set(labels)) < 2 or not values.intersection(range(start, start + width)):
            return False
    return True


def resolve(table: Atom, cells: list[Atom], header_rows: int | None = None) -> TableModel:
    extent = [
        (
            int(c.attributes.get("row") or 0) + int(c.attributes.get("row_span") or 1),
            int(c.attributes.get("col") or 0) + int(c.attributes.get("col_span") or 1),
        )
        for c in cells
    ]
    nr = int(table.attributes.get("rows") or max((r for r, _ in extent), default=0))
    nc = int(table.attributes.get("cols") or max((k for _, k in extent), default=0))
    problems: list[dict[str, Any]] = []
    grid: dict[tuple[int, int], Atom] = {}
    for c in cells:
        r, k = int(c.attributes.get("row") or 0), int(c.attributes.get("col") or 0)
        rs, cs = int(c.attributes.get("row_span") or 1), int(c.attributes.get("col_span") or 1)
        if rs < 1 or cs < 1 or r < 0 or k < 0 or r + rs > nr or k + cs > nc:
            problems.append({"code": "SPAN_OUT_OF_BOUNDS", "atom_id": c.atom_id})
            continue
        for rr in range(r, r + rs):
            for kk in range(k, k + cs):
                if (rr, kk) in grid:
                    problems.append(
                        {"code": "CELL_OVERLAP", "atom_id": c.atom_id, "with": grid[(rr, kk)].atom_id}
                    )
                else:
                    grid[(rr, kk)] = c
    holes = [(r, k) for r in range(nr) for k in range(nc) if (r, k) not in grid]
    if holes:
        problems.append({"code": "GRID_HOLES", "count": len(holes), "first": list(holes[0])})

    def pos(c: Atom) -> tuple[int, int, int, int]:
        return (
            int(c.attributes.get("row") or 0),
            int(c.attributes.get("col") or 0),
            int(c.attributes.get("row_span") or 1),
            int(c.attributes.get("col_span") or 1),
        )

    if header_rows is None:
        row0 = [c for c in cells if pos(c)[0] == 0]
        header_rows = max((pos(c)[2] for c in row0), default=0)
        texts0 = [c.text for c in row0 if c.text.strip()]
        if not problems and header_rows in (1, 2) and grouped_headings({pos(c): c.text for c in cells}):
            header_rows = 2
        elif not texts0:
            header_rows = 0  # an empty first row names nothing
        elif all(NUMERIC.match(t) for t in texts0):
            header_rows = 0  # a first row of numbers is data, not a header
        elif header_rows == 1 and _looks_like_data(row0, [c for c in cells if pos(c)[0] == 1], pos):
            header_rows = 0
    header_rows = max(0, min(header_rows, nr))
    columns: dict[int, tuple[str, ...]] = {}
    units: dict[int, str] = {}
    for k in range(nc):
        labels: list[str] = []
        unit = None
        for r in range(header_rows):
            hc = grid.get((r, k))
            if hc is None or not hc.text.strip():
                continue
            label = _strip_unit(hc.text)
            if not labels or labels[-1] != label:
                labels.append(label)
            unit = unit_of(hc.text) or unit
        columns[k] = tuple(labels)
        if unit:
            units[k] = unit
    data_cells = [c for c in cells if pos(c)[0] >= header_rows]
    stub_cols = 0
    first_col = [c for c in data_cells if pos(c)[1] == 0 and c.text.strip()]
    texty = sum(1 for c in first_col if not NUMERIC.match(c.text))
    if len(first_col) >= 2 and texty >= 0.8 * len(first_col) and not columns.get(0):
        stub_cols = 1
    info: dict[str, CellInfo] = {}
    for c in cells:
        r, k, rs, cs = pos(c)
        if r < header_rows:
            info[c.atom_id] = CellInfo(c.atom_id, r, k, rs, cs, c.text, "header", columns.get(k, ())[: r + 1])
            continue
        if k < stub_cols:
            info[c.atom_id] = CellInfo(c.atom_id, r, k, rs, cs, c.text, "stub")
            continue
        paths = [columns.get(kk, ()) for kk in range(k, k + cs)]
        path = paths[0] if all(p == paths[0] for p in paths) else ()
        row_path = tuple(
            grid[(r, s)].text for s in range(stub_cols) if (r, s) in grid and grid[(r, s)].text.strip()
        )
        covered_units = {units.get(kk) for kk in range(k, k + cs)}
        if len(covered_units) != 1:
            path = ()
        role = "data" if path else "unknown"
        info[c.atom_id] = CellInfo(
            c.atom_id, r, k, rs, cs, c.text, role, path, row_path, units.get(k) if path else None
        )
    return TableModel(
        table.atom_id, table.page_index, nr, nc, header_rows, stub_cols, columns, units, info, problems
    )


def resolve_all(rev_pages: list[Any]) -> list[TableModel]:
    out: list[TableModel] = []
    for page in rev_pages:
        by_parent: dict[str, list[Atom]] = {}
        tables = []
        lines: dict[str, list[Atom]] = {}
        for a in page.atoms:
            if a.kind == "line" and a.parent_id:
                lines.setdefault(a.parent_id, []).append(a)
        for a in page.atoms:
            if a.kind == "table":
                tables.append(a)
            elif a.kind == "cell" and a.parent_id:
                if not a.text.strip() and a.atom_id in lines:
                    joined = " ".join(x.text for x in sorted(lines[a.atom_id], key=lambda x: x.reading_order))
                    a = a.model_copy(update={"text": joined})
                by_parent.setdefault(a.parent_id, []).append(a)
        for t in tables:
            out.append(resolve(t, by_parent.get(t.atom_id, [])))
    return out
