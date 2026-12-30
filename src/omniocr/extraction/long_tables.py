"""Long tables: row source identity across pages and row-level metrics (FR-32.2).

A logical table is a chain of physical tables joined by accepted continuation decisions (FR-18.4); a
data row's identity is its physical (table, row) plus its ordinal in the logical table, so two rows with
identical values stay two rows. Header-band rows (including headers repeated on continuation pages) are
never data. A continuation segment whose first data row has an empty first column while other cells hold
text is flagged as a row broken across the page break; it is kept as its own source row and reported,
never silently glued to the previous one. Items whose evidence spans several source rows are flagged as
a possible wrong merge. ``row_metrics`` scores predicted rows against ground truth by multiset matching
in document order: missing, duplicated, inserted, and order errors (rows outside the longest increasing
subsequence of matched positions)."""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import DocumentRevision
from omniocr.relations.continuation import find_continuations
from omniocr.relations.table_header import TableModel, resolve_all


@dataclass(frozen=True)
class RowRef:
    table_id: str
    row: int
    page_index: int
    logical_table: str
    ordinal: int
    broken_from_previous: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id,
            "row": self.row,
            "page_index": self.page_index,
            "logical_table": self.logical_table,
            "ordinal": self.ordinal,
            "broken_from_previous": self.broken_from_previous,
        }


@dataclass
class LogicalTable:
    table_id: str  # the first physical table of the chain
    segments: list[str]
    rows: list[RowRef] = field(default_factory=list)
    continuation_reasons: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class TableIndex:
    models: dict[str, TableModel]
    tables: list[LogicalTable]
    cell_row: dict[str, RowRef]  # cell atom id (and its line atoms) -> source row
    header_cells: set[str]

    def rows_of(self, atom_ids: set[str] | frozenset[str]) -> list[RowRef]:
        found = {self.cell_row[a] for a in atom_ids if a in self.cell_row}
        return sorted(found, key=lambda r: (r.logical_table, r.ordinal))


def index_tables(rev: DocumentRevision) -> TableIndex:
    models = resolve_all(rev.pages)
    by_id = {m.table_id: m for m in models}
    decisions = find_continuations(rev, models)
    nxt = {d.src: d.dst for d in decisions if d.linked}
    has_prev = set(nxt.values())
    refused = {d.dst: d.reasons for d in decisions if not d.linked}
    tables: list[LogicalTable] = []
    cell_row: dict[str, RowRef] = {}
    header_cells: set[str] = set()
    line_of: dict[str, list[str]] = {}
    for p in rev.pages:
        for a in p.atoms:
            if a.kind == "line" and a.parent_id:
                line_of.setdefault(a.parent_id, []).append(a.atom_id)
    for m in models:
        if m.table_id in has_prev:
            continue
        chain = [m.table_id]
        while chain[-1] in nxt and len(chain) < 1000:
            chain.append(nxt[chain[-1]])
        lt = LogicalTable(m.table_id, chain)
        for seg_ix, tid in enumerate(chain):
            tm = by_id[tid]
            rows: dict[int, list[Any]] = {}
            for c in tm.cells.values():
                if c.role == "header":
                    header_cells.add(c.atom_id)
                    header_cells.update(line_of.get(c.atom_id, []))
                else:
                    rows.setdefault(c.row, []).append(c)
            for i, r in enumerate(sorted(rows)):
                cells = rows[r]
                first = next((c for c in cells if c.col == 0), None)
                broken = (
                    seg_ix > 0
                    and i == 0
                    and (first is None or not first.text.strip())
                    and any(c.text.strip() for c in cells)
                )
                ref = RowRef(tid, r, tm.page_index, lt.table_id, len(lt.rows), broken)
                lt.rows.append(ref)
                for c in cells:
                    cell_row[c.atom_id] = ref
                    for line_id in line_of.get(c.atom_id, []):
                        cell_row[line_id] = ref
        if m.table_id in refused:  # why this table did not continue the previous page's table
            lt.continuation_reasons[m.table_id] = refused[m.table_id]
        tables.append(lt)
    # Exact matches may cite a word instead of its split parent line. Preserve that finer
    # citation while inheriting row and header membership from the actual parent.
    for p in rev.pages:
        for word in p.atoms:
            if word.kind != "word" or not word.parent_id:
                continue
            if word.parent_id in header_cells:
                header_cells.add(word.atom_id)
            elif word.parent_id in cell_row:
                cell_row[word.atom_id] = cell_row[word.parent_id]
    return TableIndex(by_id, tables, cell_row, header_cells)


def item_row_flags(index: TableIndex, atom_ids: frozenset[str]) -> tuple[list[RowRef], list[str]]:
    rows = index.rows_of(atom_ids)
    reasons = []
    if len(rows) > 1:
        reasons.append("ITEM_SPANS_ROWS")
    if any(r.broken_from_previous for r in rows):
        reasons.append("ROW_BROKEN_ACROSS_PAGES")
    if atom_ids & index.header_cells:
        reasons.append("ITEM_CITES_HEADER")
    return rows, reasons


def _lis_len(seq: list[int]) -> int:
    tails: list[int] = []
    for x in seq:
        i = bisect_left(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return len(tails)


def row_metrics(predicted: list[tuple[Any, ...]], truth: list[tuple[Any, ...]]) -> dict[str, Any]:
    """Rows are value tuples in document order. Each truth row matches at most one prediction (first
    unused occurrence of an equal tuple, in order); extra predictions of a value present in truth are
    duplicates, predictions of values absent from truth are insertions."""
    slots: dict[tuple[Any, ...], list[int]] = {}
    for i, t in enumerate(truth):
        slots.setdefault(t, []).append(i)
    used: dict[tuple[Any, ...], int] = {}
    matched_pos: list[int] = []
    duplicates = inserted = 0
    for p in predicted:
        avail = slots.get(p)
        if avail is None:
            inserted += 1
            continue
        k = used.get(p, 0)
        if k < len(avail):
            matched_pos.append(avail[k])
            used[p] = k + 1
        else:
            duplicates += 1
    matched = len(matched_pos)
    order_errors = matched - _lis_len(matched_pos)
    return {
        "truth_rows": len(truth),
        "predicted_rows": len(predicted),
        "matched": matched,
        "missing": len(truth) - matched,
        "duplicates": duplicates,
        "inserted": inserted,
        "order_errors": order_errors,
        "row_recall": None if not truth else round(matched / len(truth), 6),
        "row_precision": None if not predicted else round(matched / len(predicted), 6),
    }
