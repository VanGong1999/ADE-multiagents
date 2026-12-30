"""Table and cell atoms from ruled-table geometry (FR-18.3 input, FR-32.2 row identity).

A line belongs to a cell only when its box lies inside the cell (small tolerance for anti-aliasing). A
line that crosses cell boundaries (row-level OCR reading across the rules) is split only along measured
word boxes: when every word of the line is natively localised inside exactly one cell and the words
cover all of the line's visible text, the line is replaced by one segment per cell, each the exact text
span from its first to its last word. Otherwise nothing is guessed: the cells it touches are marked
``conflict`` and the table records how many lines straddled. A cell is ``empty`` only when the
independent ink map has nothing inside it; without an ink map an empty cell is ``unread``. Geometry
comes from rule detection on the render, so it is ``estimated`` with an explicit error bound."""

from __future__ import annotations

import re
from dataclasses import dataclass
from math import ceil
from typing import Any

from omniocr.domain.ir import Atom, Candidate, DocumentRevision, PageIR
from omniocr.domain.table_grid import GridCell, TableGrid
from omniocr.grounding.visual_elements import CellSpec, table_atoms

TOLERANCE_PX = 4
ERROR_BOUND_PX = 3.0
Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class TableReport:
    page_index: int
    table_id: str
    rows: int
    cols: int
    cells: int
    lines_in_cells: int
    straddling_lines: int
    irregular: bool
    split_lines: int = 0

    def to_json(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _bbox(a: Atom) -> Box | None:
    if not a.polygon:
        return None
    xs = [p[0] for p in a.polygon]
    ys = [p[1] for p in a.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _inside(inner: Box, outer: Box, tol: float) -> bool:
    return (
        inner[0] >= outer[0] - tol
        and inner[1] >= outer[1] - tol
        and inner[2] <= outer[2] + tol
        and inner[3] <= outer[3] + tol
    )


def _overlaps(a: Box, b: Box) -> bool:
    return (
        min(a[2], b[2]) - max(a[0], b[0]) > TOLERANCE_PX and min(a[3], b[3]) - max(a[1], b[1]) > TOLERANCE_PX
    )


def _ink_inside(cell: Box, ink: list[Box]) -> bool:
    inner = (cell[0] + TOLERANCE_PX, cell[1] + TOLERANCE_PX, cell[2] - TOLERANCE_PX, cell[3] - TOLERANCE_PX)
    return any(_inside(b, inner, 0) for b in ink)


def _rounded_row_fit(box: Box, cell: Box, ink: list[Box]) -> bool:
    """Allow half a pixel of rounding at one horizontal rule with independent interior ink."""
    x, y, right, bottom = box
    left, top, end, base = cell
    if not left <= x < right <= end or bottom - y < 10 * (TOLERANCE_PX + 0.5):
        return False
    if not _inside(box, cell, TOLERANCE_PX + 0.5) or (y < top and bottom > base):
        return False
    # A single compact mark must sit inside both the measured line and the cell,
    # away from rules. Never stretch the line box or infer a digit.
    inner = (left + TOLERANCE_PX, top + TOLERANCE_PX, end - TOLERANCE_PX, base - TOLERANCE_PX)
    hits = [b for b in ink if _inside(b, box, 0) and _inside(b, inner, 0)]
    if len(hits) != 1:
        return False
    mark = hits[0]
    return mark[2] - mark[0] >= (right - x) * 0.6 and mark[3] - mark[1] >= (bottom - y) * 0.25


def _split_by_words(
    line: Atom, words: list[Atom], cells: list[Any], text: str
) -> list[tuple[Any, Atom, list[Atom]]] | None:
    """Per-cell segments of a straddling line from its measured word boxes, or None when any word is
    unmeasured, outside every cell, or the words do not cover the line's visible text."""
    if len(words) < 2 or line.text_span is None:
        return None
    homes: dict[tuple[int, int], tuple[Any, list[Atom]]] = {}
    for w in sorted(words, key=lambda w: (w.text_span or (0, 0))[0]):
        box = _bbox(w)
        if box is None or w.localization != "native" or w.text_span is None:
            return None
        home = [c for c in cells if _inside(box, c.box, TOLERANCE_PX)]
        if len(home) != 1:
            return None
        homes.setdefault((home[0].row, home[0].col), (home[0], []))[1].append(w)
    if len(homes) < 2:
        return None
    out: list[tuple[Any, Atom, list[Atom]]] = []
    for k, (cell, ws) in enumerate(sorted(homes.values(), key=lambda v: (v[1][0].text_span or (0, 0))[0])):
        start, end = (ws[0].text_span or (0, 0))[0], (ws[-1].text_span or (0, 0))[1]
        boxes = [b for b in (_bbox(w) for w in ws) if b is not None]
        x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x1, y1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        seg = line.model_copy(
            update={
                "atom_id": f"{line.atom_id}-s{k}",
                "text": text[start:end],
                "text_span": (start, end),
                "polygon": [(x0, y0), (x1, y0), (x1, y1), (x0, y1)],
                "localization": "native",
                "attributes": {**line.attributes, "split_from": line.atom_id, "split_by": "word_boxes"},
            }
        )
        out.append((cell, seg, ws))
    covered = sum(len("".join(seg.text.split())) for _, seg, _ in out)
    if covered != len("".join(line.text.split())):
        return None
    return out


def _bottom_amount(line: Atom, box: Box, cell: GridCell, grid: TableGrid) -> bool:
    """Measured detector padding can extend just beyond the last horizontal rule.
    Never relax an interior boundary or invent a box for an unlocalized line.
    """
    left, top, right, bottom = cell.box
    height = bottom - top
    return (
        not grid.irregular
        and cell.row_span == cell.col_span == 1
        and bottom == grid.box[3]
        and height > 0
        and line.localization == "native"
        and line.granularity == "line"
        and bool(line.candidate_ids)
        and left <= box[0] < box[2] <= right
        and top <= box[1] <= top + height * 0.25
        and 0 < box[3] - bottom <= min(12, height * 0.15, (box[3] - box[1]) * 0.15)
        and len(line.text) <= 32
        and re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\.[0-9]{2}", line.text) is not None
    )


def _reading_pair(lines: list[Atom], candidates: dict[str, Candidate]) -> tuple[Box, Box] | None:
    if len(lines) != 2:
        return None
    whole, part = sorted(lines, key=lambda a: bool(a.attributes.get("split_from")))
    if (
        whole.attributes.get("split_from")
        or not part.attributes.get("split_from")
        or part.attributes.get("split_by") != "word_boxes"
        or any(a.localization != "native" or not a.candidate_ids or not a.text_span for a in lines)
        or not set(whole.candidate_ids).isdisjoint(part.candidate_ids)
    ):
        return None
    primary = candidates.get(whole.candidate_ids[0])
    row = candidates.get(part.candidate_ids[0])
    if (
        not primary
        or not row
        or primary.engine_id != "E04"
        or row.engine_id != "E09"
        or primary.text != whole.text
        or part.text not in row.text
        or any(
            c.page_index != whole.page_index or c.localization != "native" or c.granularity != "line"
            for c in (primary, row)
        )
    ):
        return None
    inner, outer = _bbox(part), _bbox(whole)
    if not inner or not outer or not _inside(inner, outer, 1.0):
        return None
    return inner, outer


def _compact_integer(
    lines: list[Atom],
    candidates: dict[str, Candidate],
    cell: Box,
    ink: list[Box] | None,
    table: Box | None = None,
) -> str | None:
    """Offer a measured word for quantity review without rewriting either line or the cell."""
    if not ink or len(lines) != 2:
        return None
    whole, part = sorted(lines, key=lambda a: bool(a.attributes.get("split_from")))
    if not re.fullmatch(r"[0-9]{1,6}", part.text) or not re.fullmatch(
        part.text + r"(?:[A-Za-z][)）])?", whole.text
    ):
        return None
    pair = _reading_pair(lines, candidates)
    if not pair:
        return None
    inner, outer = pair
    if not _inside(outer, cell, TOLERANCE_PX) or inner[3] - inner[1] < 10:
        return None
    # The connected grid itself spans the full table, including this cell.
    marks = [
        b
        for b in ink
        if not (table and _inside(table, b, TOLERANCE_PX))
        and min(b[2], cell[2]) > max(b[0], cell[0])
        and min(b[3], cell[3]) > max(b[1], cell[1])
    ]
    if len(marks) != 1:
        return None
    mark = marks[0]
    # The ink detector pads a word horizontally. Both ends and the baseline
    # must still agree with the measured word, with no ink in another position.
    if (
        not _inside(mark, cell, -TOLERANCE_PX)
        or not _inside(mark, outer, 1)
        or not _inside(inner, mark, 1)
        or not _inside(mark, inner, TOLERANCE_PX)
    ):
        return None
    if inner[2] - inner[0] < 0.45 * (outer[2] - outer[0]) or inner[3] - inner[1] < 0.35 * (
        outer[3] - outer[1]
    ):
        return None
    return part.text


def _same_cell_reading(lines: list[Atom], candidates: dict[str, Candidate]) -> bool:
    """A measured word segment can repeat an intact line even if other columns disagree."""
    if len(lines) != 2 or not lines[0].text.strip() or lines[0].text != lines[1].text:
        return False
    pair = _reading_pair(lines, candidates)
    if not pair:
        return False
    inner, outer = pair
    # Reject a coincident annotation or superscript inside a larger line.
    return inner[2] - inner[0] >= 0.6 * (outer[2] - outer[0]) and inner[3] - inner[1] >= 0.35 * (
        outer[3] - outer[1]
    )


def _page_tables(
    page: PageIR,
    grids: list[TableGrid],
    ink: list[Box] | None,
    text: str = "",
    candidates: dict[str, Candidate] | None = None,
) -> tuple[list[Atom], dict[str, str], list[TableReport], dict[str, list[Atom]]]:
    if candidates is None:
        candidates = {}
    lines = [(a, _bbox(a)) for a in page.atoms if a.kind == "line"]
    words_of: dict[str, list[Atom]] = {}
    for a in page.atoms:
        if a.kind == "word" and a.parent_id:
            words_of.setdefault(a.parent_id, []).append(a)
    # Only the synthesized page container can own an independent ruled grid.
    # A paragraph or transient table transcription is an observation, not a container.
    block = next(
        (
            a
            for a in page.atoms
            if a.kind == "block"
            and not a.attributes.get("text_unit")
            and not a.attributes.get("table_stream")
        ),
        None,
    )
    taken: set[str] = set()
    new_atoms: list[Atom] = []
    reparent: dict[str, str] = {}
    replaced: dict[str, list[Atom]] = {}
    reports: list[TableReport] = []
    for k, g in enumerate(grids):
        tid = f"p{page.page_index}-tbl{k}"
        tbox: Box = tuple(float(v) for v in g.box)  # type: ignore[assignment]
        members: dict[tuple[int, int], list[Atom]] = {}
        conflict: set[tuple[int, int]] = set()
        edge: dict[tuple[int, int], list[tuple[Atom, Box]]] = {}
        paired: set[tuple[int, int]] = set()
        straddling = 0
        split = 0
        for a, box in lines:
            if box is None or a.atom_id in taken or not _overlaps(box, tbox):
                continue
            home = [c for c in g.cells if _inside(box, c.box, TOLERANCE_PX)]
            if (
                not home
                and ink
                and not g.irregular
                and a.localization == "native"
                and a.atom_id not in words_of
            ):
                rounded = [
                    c for c in g.cells if c.row_span == c.col_span == 1 and _rounded_row_fit(box, c.box, ink)
                ]
                if len(rounded) == 1:
                    home = rounded
            if home:
                members.setdefault((home[0].row, home[0].col), []).append(a)
                taken.add(a.atom_id)
                continue
            touched = [c for c in g.cells if _overlaps(box, c.box)]
            segments = _split_by_words(a, words_of.get(a.atom_id, []), g.cells, text) if touched else None
            if segments:
                split += 1
                taken.add(a.atom_id)
                replaced[a.atom_id] = []
                for cell, seg, ws in segments:
                    members.setdefault((cell.row, cell.col), []).append(seg)
                    replaced[a.atom_id].append(seg)
                    for w in ws:
                        reparent[w.atom_id] = seg.atom_id
                continue
            if len(grids) == 1 and len(touched) == 1 and _bottom_amount(a, box, touched[0], g):
                c = touched[0]
                edge.setdefault((c.row, c.col), []).append((a, box))
            if touched:
                straddling += 1
                conflict |= {(c.row, c.col) for c in touched}
        # Require two independent, adjacent amounts on the same baseline. Keep
        # both in conflict for review, even after attaching their original lines.
        for (r, col), values in edge.items():
            left_key, right_key = (r, col), (r, col + 1)
            other = edge.get(right_key, [])
            if len(values) != 1 or len(other) != 1 or left_key in members or right_key in members:
                continue
            (a, ab), (b, bb) = values[0], other[0]
            if set(a.candidate_ids).isdisjoint(b.candidate_ids) and max(
                abs(ab[i] - bb[i]) for i in (1, 3)
            ) <= 0.1 * min(ab[3] - ab[1], bb[3] - bb[1]):
                paired.update((left_key, right_key))
        for key in paired:
            members[key] = [edge[key][0][0]]
        specs = []
        repeated: set[tuple[int, int]] = set()
        integers: dict[tuple[int, int], str] = {}
        for c in g.cells:
            mine = sorted(members.get((c.row, c.col), []), key=lambda a: a.reading_order)
            empty = not mine and not c.interior_ink and ink is not None and not _ink_inside(c.box, ink)
            # Only the cell projection is deduplicated. Keep both child lines, spans and candidates.
            if not g.irregular and (c.row, c.col) not in conflict and c.row_span == c.col_span == 1:
                if _same_cell_reading(mine, candidates):
                    repeated.add((c.row, c.col))
                    mine = mine[:1]
                elif number := _compact_integer(mine, candidates, c.box, ink, tbox):
                    integers[c.row, c.col] = number
            specs.append(
                CellSpec(
                    c.row,
                    c.col,
                    tuple(float(v) for v in c.box),  # type: ignore[arg-type]
                    " ".join(a.text for a in mine),
                    c.row_span,
                    c.col_span,
                    empty_verified=empty,
                )
            )
        atoms = table_atoms(page.page_index, tid, tbox, specs, localization="estimated")
        first = min((a.reading_order for v in members.values() for a in v), default=0)
        table = atoms[0].model_copy(
            update={
                "parent_id": block.atom_id if block is not None else None,
                "reading_order": first,
                "error_bound_px": ERROR_BOUND_PX,
                "attributes": {
                    **atoms[0].attributes,
                    "source": "cv_ruled_tables",
                    "irregular": g.irregular,
                    "straddling_lines": straddling,
                    "split_lines": split,
                },
            }
        )
        cells = []
        for cell in atoms[1:]:
            key = (int(cell.attributes["row"] or 0), int(cell.attributes["col"] or 0))
            attrs = dict(cell.attributes)
            if key in paired:
                attrs["edge_evidence"] = "paired_bottom_amounts"
            if key in repeated:
                attrs["overlapping_readings"] = True
            if key in integers:
                attrs["measured_integer"] = integers[key]
            if key in conflict:
                attrs["content"] = "conflict"
            cells.append(cell.model_copy(update={"error_bound_px": ERROR_BOUND_PX, "attributes": attrs}))
            for a in members.get(key, []):
                reparent[a.atom_id] = cell.atom_id
        new_atoms += [table, *cells]
        reports.append(
            TableReport(
                page.page_index,
                tid,
                int(table.attributes["rows"] or 0),
                int(table.attributes["cols"] or 0),
                len(cells),
                sum(len(v) for v in members.values()),
                straddling,
                g.irregular,
                split,
            )
        )
    return new_atoms, reparent, reports, replaced


def _order_table_lines(atoms: list[Atom], structure: list[Atom]) -> None:
    """Read regular tables by row/column, including merged headers with different baselines.
    Only permute line slots owned by the table. Keep immutable stream offsets and IDs."""
    regular = {a.atom_id for a in structure if a.kind == "table" and not a.attributes.get("irregular")}
    # An unresolved row must not scramble the rest of a regular table.
    # It remains in the block as a hard boundary between sortable runs.
    divided = {a.atom_id for a in structure if a.atom_id in regular and a.attributes.get("straddling_lines")}
    cells = {a.atom_id: a for a in structure if a.kind == "cell" and a.parent_id in regular}
    slots: dict[tuple[str, int], list[int]] = {}
    previous = None
    run = 0
    for i, line in enumerate(atoms):
        if line.kind != "line":
            continue
        cell = cells.get(line.parent_id or "")
        table = cell.parent_id if cell else None
        if table and table in divided and table != previous:
            run += 1
        previous = table
        if table:
            slots.setdefault((table, run if table in divided else 0), []).append(i)

    def order(line: Atom) -> tuple[int, int]:
        attrs = cells[line.parent_id or ""].attributes
        return int(attrs["row"] or 0), int(attrs["col"] or 0)

    for indexes in slots.values():
        lines = sorted((atoms[i] for i in indexes), key=order)
        for i, line in zip(indexes, lines, strict=True):
            atoms[i] = line.model_copy(update={"reading_order": atoms[i].reading_order})

    # Split segments inherit their parent's ordinal. Duplicate ranks would let
    # consumers sorting by (reading_order, atom_id) scramble a 10+ column row.
    if any(a.kind == "table" and a.attributes.get("split_lines") for a in structure):
        starts: dict[str, int] = {}
        parents = {a.atom_id: a.parent_id for a in structure if a.kind == "cell"}
        ordinal = 0
        for i, line in enumerate(atoms):
            if line.kind != "line":
                continue
            if table := parents.get(line.parent_id or ""):
                starts.setdefault(table, ordinal)
            atoms[i] = line.model_copy(update={"reading_order": ordinal})
            ordinal += 1
        for i, atom in enumerate(structure):
            if atom.atom_id in starts:
                structure[i] = atom.model_copy(update={"reading_order": starts[atom.atom_id]})


def attach_tables(
    rev: DocumentRevision,
    grids: dict[int, list[TableGrid]],
    ink: dict[int, list[Box]] | None = None,
) -> tuple[DocumentRevision, list[TableReport]]:
    pages: list[PageIR] = []
    reports: list[TableReport] = []
    candidates = {c.candidate_id: c for c in rev.candidates if c.granularity == "line"} if grids else {}
    for page in rev.pages:
        page_grids = grids.get(page.page_index) or []
        if not page_grids:
            pages.append(page)
            continue
        new_atoms, reparent, rep, replaced = _page_tables(
            page, page_grids, None if ink is None else ink.get(page.page_index), rev.text, candidates
        )
        atoms: list[Atom] = []
        for a in page.atoms:
            if a.atom_id in replaced:
                atoms += [
                    s.model_copy(update={"parent_id": reparent[s.atom_id]}) for s in replaced[a.atom_id]
                ]
            elif a.atom_id in reparent:
                atoms.append(a.model_copy(update={"parent_id": reparent[a.atom_id]}))
            else:
                atoms.append(a)
        _order_table_lines(atoms, new_atoms)
        pages.append(page.model_copy(update={"atoms": atoms + new_atoms}))
        reports += rep
    return rev.model_copy(update={"pages": pages}), reports


def attach_provider_tables(
    rev: DocumentRevision, recog: dict[str, Any], reports: list[TableReport], compare: bool
) -> DocumentRevision:
    """Preserve provider grids without copying a table rectangle onto its cells.

    A ruled grid remains the geometry source when present. Only identical topology and close
    table boundaries can link readings. Disagreement retains both candidates for review.
    """
    if not any(v.get("table_cells") for pg in recog["engines"].values() for v in pg.values()):
        return rev
    candidates = {c.candidate_id: c for c in rev.candidates}
    pages = []
    for page in rev.pages:
        idx = page.page_index
        atoms = page.atoms.copy()
        groups: dict[str, dict[tuple[int, int, int, int], str]] = {}
        for entry in recog["engines"].get(str(idx), {}).values():
            if entry.get("status") != "ok":
                continue
            for parent, cid, r, c, rs, cs in entry.get("table_cells", []):
                groups.setdefault(parent, {})[(r, c, rs, cs)] = cid
            if compare:
                break
        for ordinal, (parent, grid) in enumerate(groups.items()):
            block = candidates[parent]
            if not block.polygon or block.page_index != idx:
                continue
            # Bind verbatim cells to the observed table stream only when the full
            # row-major transcription agrees. Never attribute the parent box to a cell.
            stream = next(
                (a for a in atoms if a.attributes.get("table_stream") and a.candidate_ids == [parent]), None
            )
            spans: dict[str, tuple[int, int]] = {}
            ordered = [cid for _, cid in sorted(grid.items())]
            if stream and stream.text_span and stream.text == "\n".join(candidates[c].text for c in ordered):
                cursor = stream.text_span[0]
                for cid in ordered:
                    end = cursor + len(candidates[cid].text)
                    if cursor < end:
                        spans[cid] = (cursor, end)
                    cursor = end + 1
            xs, ys = zip(*block.polygon, strict=True)
            box = (min(xs), min(ys), max(xs), max(ys))
            tables = [
                (i, b)
                for i, a in enumerate(atoms)
                if a.kind == "table" and (b := _bbox(a)) and _overlaps(b, box)
            ]
            if tables:
                if len(tables) != 1:
                    continue
                i, b = tables[0]
                table = atoms[i]
                tolerance = max(4, ceil(0.025 * min(b[2] - b[0], b[3] - b[1])))
                if not (_inside(box, b, tolerance) and _inside(b, box, tolerance)):
                    continue
                keys = ("row", "col", "row_span", "col_span")
                local = {
                    tuple(a.attributes[k] for k in keys): j
                    for j, a in enumerate(atoms)
                    if a.kind == "cell" and a.parent_id == table.atom_id
                }
                aligned = local.keys() == grid.keys()
                atoms[i] = table.model_copy(
                    update={
                        "candidate_ids": [*table.candidate_ids, parent],
                        "attributes": {**table.attributes, "grid_agreement": aligned},
                    }
                )
                if not aligned:
                    continue
                for position, cid in grid.items():
                    j = local[position]
                    a = atoms[j]
                    text = candidates[cid].text
                    attrs = dict(a.attributes)
                    # Only the independent ruled grid localizes these cells. No new native boxes.
                    if a.text and text != a.text:
                        attrs["content"] = "conflict"
                    elif not a.text and text:
                        attrs["content"] = (
                            "conflict" if attrs.get("content") in {"conflict", "empty"} else "text"
                        )
                    atoms[j] = a.model_copy(
                        update={
                            "text": a.text if attrs.get("content") == "conflict" else a.text or text,
                            "candidate_ids": [*a.candidate_ids, cid],
                            "text_span": a.text_span
                            or (spans.get(cid) if attrs.get("content") == "text" else None),
                            "attributes": attrs,
                        }
                    )
                # Retain the original stream on ambiguous grids and conflicts.
                # Removing it before matching loses evidence on early exits.
                if (
                    stream
                    and spans
                    and all(
                        atoms[local[pos]].text_span == spans[cid]
                        and atoms[local[pos]].attributes.get("content") == "text"
                        for pos, cid in grid.items()
                        if cid in spans
                    )
                ):
                    atoms.remove(stream)
                continue
            if stream and spans:
                atoms.remove(stream)
            tid = f"p{idx}-provider-table-{ordinal}"
            rows = max(r + rs for r, c, rs, cs in grid)
            cols = max(c + cs for r, c, rs, cs in grid)
            order = (
                stream.reading_order
                if stream
                else sum(1 for a in atoms if a.is_text_unit and (ab := _bbox(a)) and ab[3] <= box[1])
            )
            atoms.append(
                Atom(
                    atom_id=tid,
                    parent_id=None,
                    page_index=idx,
                    kind="table",
                    reading_order=order,
                    polygon=block.polygon,
                    localization=block.localization,
                    granularity="block",
                    candidate_ids=[parent],
                    attributes={"rows": rows, "cols": cols, "structure_source": block.engine_id},
                )
            )
            for j, ((r, c, rs, cs), cid) in enumerate(sorted(grid.items())):
                val = candidates[cid].text
                atoms.append(
                    Atom(
                        atom_id=f"{tid}-r{r}c{c}",
                        parent_id=tid,
                        page_index=idx,
                        kind="cell",
                        reading_order=j,
                        granularity="cell",
                        candidate_ids=[cid],
                        text=val,
                        text_span=spans.get(cid),
                        attributes={
                            "row": r,
                            "col": c,
                            "row_span": rs,
                            "col_span": cs,
                            "content": "text" if val else "unread",
                        },
                    )
                )
            reports.append(TableReport(idx, tid, rows, cols, len(grid), 0, 0, False))
        pages.append(page.model_copy(update={"atoms": atoms}))
    return rev.model_copy(update={"pages": pages})
