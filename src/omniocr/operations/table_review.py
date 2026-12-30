"""Compare independently transcribed values only at identical physical grid positions."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from omniocr.domain.transcript import transcript_atoms
from omniocr.relations.table_header import NUMERIC, grouped_headings

Atom = dict[str, Any]
Position = tuple[int, int, int, int]
MAX_CELLS = 4096
MAX_GRID = 16384
MAX_DIFFS = 24
MAX_CONTEXT = 12
_LABEL_PARENS = str.maketrans("（）", "()")


def _grid(table: Atom, cells: list[Atom]) -> dict[Position, Atom] | None:
    attrs = table.get("attributes", {})
    rows, cols = attrs.get("rows"), attrs.get("cols")
    if (
        attrs.get("source") != "cv_ruled_tables"
        or attrs.get("irregular")
        or attrs.get("straddling_lines")
        or type(rows) is not int
        or type(cols) is not int
        or min(rows, cols) < 1
        or rows * cols > MAX_GRID
    ):
        return None
    occupied = set()
    grid = {}
    for cell in cells:
        a = cell["attributes"]
        r, c, rs, cs = a.get("row"), a.get("col"), a.get("row_span"), a.get("col_span")
        if (
            not cell.get("polygon")
            or any(type(n) is not int for n in (r, c, rs, cs))
            or min(r, c) < 0
            or min(rs, cs) < 1
            or r + rs > rows
            or c + cs > cols
        ):
            return None
        for i in range(r, r + rs):
            for j in range(c, c + cs):
                if (i, j) in occupied:
                    return None
                occupied.add((i, j))
        grid[r, c, rs, cs] = cell
    return grid if len(occupied) == rows * cols else None


def _values(units: list[Atom]) -> dict[str, str]:
    # The caller already verified every unit against its page's OCR candidates.
    parts: dict[str, list[str]] = defaultdict(list)
    for unit in units:
        key = unit["atom_id"] if unit["kind"] == "cell" else unit.get("parent_id")
        if key:
            parts[key].append(unit["text"])
    return {k: " ".join(v) for k, v in parts.items()}


def _verified(cell: Atom, values: dict[str, str]) -> bool:
    return bool(
        cell["attributes"].get("content") == "text"
        and (cell.get("text") or "").strip()
        and values.get(cell["atom_id"]) == cell["text"]
    )


def _numeric(text: str) -> bool:
    return any(c.isdecimal() for c in text) and bool(NUMERIC.fullmatch(text))


ContextIndex = tuple[dict[int, list[Position]], dict[int, Position], dict[int, Position]]


def _context_index(
    readings: dict[Position, tuple[str | None, str | None]],
) -> tuple[ContextIndex, int]:
    """Index physical label differences, never copy a neighbour's value or infer conversions."""
    columns: dict[int, list[Position]] = defaultdict(list)
    rows: dict[int, Position] = {}
    units: dict[int, Position] = {}
    unit_cols = set()
    label_cols = set()
    band = max((rs for r, _, rs, _ in readings if r == 0), default=1)
    # A numeric top row may be data, not a header. Still check the first
    # column of headerless tables when it contains row labels.
    if band in (1, 2) and any(
        grouped_headings({p: pair[i] or "" for p, pair in readings.items()}) for i in (0, 1)
    ):
        band = 2
    elif any(_numeric(t) for (r, _, _, _), pair in readings.items() if r == 0 for t in pair if t):
        band = 0
    for (r, c, _, cs), pair in readings.items():
        if r >= band or cs != 1:
            continue
        labels = {t.strip().casefold() for t in pair if t}
        if labels & {"单位", "计量单位", "unit", "units", "uom"}:
            unit_cols.add(c)
        if labels & {
            "项目",
            "名称",
            "品名",
            "项目名称",
            "商品名称",
            "指标",
            "item",
            "name",
            "description",
            "项目item",
        }:
            label_cols.add(c)
    if not label_cols:
        label_cols.add(0)
    for pos, (x, y) in sorted(readings.items()):
        # Keep the literal mismatch in diffs, but bracket width alone
        # does not change which unit a number belongs to.
        if x == y or (x and y and x.translate(_LABEL_PARENS) == y.translate(_LABEL_PARENS)):
            continue
        r, c, rs, cs = pos
        if r < band:
            for col in range(c, c + cs):
                columns[col].append(pos)
        elif cs == 1 and c in unit_cols:
            for row in range(r, r + rs):
                units[row] = pos
        elif cs == 1 and c in label_cols and any(t and not _numeric(t) for t in (x, y)):
            for row in range(r, r + rs):
                rows.setdefault(row, pos)
    return (columns, rows, units), band


def _context_sources(index: ContextIndex, pos: Position) -> list[tuple[str, Position]]:
    r, c, rs, cs = pos
    columns, rows, units = index
    # A differing group label must not hide a differing leaf heading.
    headings = sorted({p for col in range(c, c + cs) for p in columns.get(col, []) if p[0] < r})
    sources = [("column", heading) for heading in headings[:4]]
    for kind, labels, start, span in (
        ("row", rows, r, rs),
        ("unit", units, r, rs),
    ):
        for i in range(start, start + span):
            if i in labels and labels[i] != pos:
                sources.append((kind, labels[i]))
                break
    return sources


def _difference(x: str, y: str) -> int:
    return next((i for i, (u, v) in enumerate(zip(x, y, strict=False)) if u != v), min(len(x), len(y)))


def _excerpt(cell: Atom, mismatch: int) -> dict[str, Any]:
    text = cell["text"]
    start = max(0, min(mismatch - 40, len(text) - 120))
    return {
        "atom_id": cell["atom_id"],
        "table_id": cell["parent_id"],
        "text": text[start : start + 120],
        "start": start,
        "clipped": len(text) > 120,
        "trailing": start + 120 < len(text),
        "localization": cell.get("localization", "unavailable"),
    }


def table_review(a: Atom, b: Atom, left: list[Atom], right: list[Atom]) -> dict[str, Any] | None:
    groups: dict[tuple[tuple[float, ...], ...], list[tuple[int, Atom, list[Atom]]]] = defaultdict(list)
    unpaired = 0
    for side, page in enumerate((a, b)):
        remaining = MAX_CELLS
        atoms = transcript_atoms(page.get("atoms", []))
        children: dict[str, list[Atom]] = defaultdict(list)
        for atom in atoms:
            if atom["kind"] == "cell":
                children[atom["parent_id"]].append(atom)
        for table in atoms:
            if table["kind"] != "table":
                continue
            cells = children.get(table["atom_id"], [])
            if not table.get("polygon") or not cells:
                unpaired += 1
                continue
            remaining -= len(cells)
            if remaining < 0:
                # Beyond the cap we cannot even establish table uniqueness.
                return dict(
                    matched=0,
                    changed=0,
                    unverified=0,
                    unpaired=sum(
                        t["kind"] == "table" for pg in (a, b) for t in transcript_atoms(pg.get("atoms", []))
                    ),
                    diffs=[],
                )
            polygon = tuple(tuple(point) for point in table["polygon"])
            groups[polygon].append((side, table, cells))
    if not groups and not unpaired:
        return None
    values, others = _values(left), _values(right)
    matched = changed = unverified = 0
    diffs: list[dict[str, Any]] = []
    context_count = 0
    context_diffs: list[dict[str, Any]] = []
    same_render = bool(a.get("render_sha256")) and a["render_sha256"] == b.get("render_sha256")
    for group in groups.values():
        if not same_render or len(group) != 2 or group[0][0] == group[1][0]:
            unpaired += len(group)
            continue
        first, second = (_grid(t, cells) for _, t, cells in group)
        if (
            not first
            or not second
            or first.keys() != second.keys()
            or any(cell["polygon"] != second[key]["polygon"] for key, cell in first.items())
        ):
            unpaired += 2
            continue
        readings = {
            pos: (
                x["text"] if _verified(x, values) else None,
                second[pos]["text"] if _verified(second[pos], others) else None,
            )
            for pos, x in first.items()
        }
        index, band = _context_index(readings)
        for position, x in sorted(first.items()):
            y = second[position]
            left_text, right_text = readings[position]
            if left_text is None or right_text is None:
                unverified += 1
            elif left_text == right_text:
                sources = _context_sources(index, position) if _numeric(left_text) else []
                if not sources:
                    matched += 1
                    continue
                unverified += 1
                context_count += 1
                if len(context_diffs) < MAX_CONTEXT:
                    context = []
                    for kind, key in sources:
                        u, v = readings[key]
                        offset = _difference(u or "", v or "")
                        context.append(
                            dict(
                                kind=kind,
                                row=key[0],
                                col=key[1],
                                base=_excerpt(first[key], offset) if u else None,
                                other=_excerpt(second[key], offset) if v else None,
                            )
                        )
                    path = []
                    if 1 < band <= 4 and position[0] >= band and position[3] == 1:
                        for key in sorted(readings):
                            hr, hc, _, width = key
                            if hr >= band:
                                break
                            if hc <= position[1] < hc + width:
                                u, v = readings[key]
                                path.append(
                                    dict(
                                        row=hr,
                                        col=hc,
                                        base=_excerpt(first[key], 0) if u else None,
                                        other=_excerpt(second[key], 0) if v else None,
                                    )
                                )
                    context_diffs.append(
                        dict(
                            row=position[0],
                            col=position[1],
                            row_span=position[2],
                            col_span=position[3],
                            base=_excerpt(x, 0),
                            other=_excerpt(y, 0),
                            sources=context,
                            **({"header_path": path} if len(path) > 1 else {}),
                        )
                    )
            else:
                changed += 1
                if len(diffs) < MAX_DIFFS:
                    r, c, rs, cs = position
                    mismatch = _difference(left_text, right_text)
                    diffs.append(
                        {
                            "row": r,
                            "col": c,
                            "row_span": rs,
                            "col_span": cs,
                            "base": _excerpt(x, mismatch),
                            "other": _excerpt(y, mismatch),
                        }
                    )
    result: dict[str, Any] = dict(
        matched=matched, changed=changed, unverified=unverified, unpaired=unpaired, diffs=diffs
    )
    if context_count:
        result.update(context_count=context_count, context_diffs=context_diffs)
    return result
