"""Layout-aware context with pinned atom IDs and structural chunks (FR-17.2, FR-32.2).

Every unit carries the ID of an existing atom; models may cite only these IDs. Citation markers inside
document text are neutralised so text cannot forge a citation. Chunks break at page boundaries when they
can; a table split across chunks repeats its header band (all header rows, marked as repeated) in the
next chunk."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from itertools import groupby

from omniocr.domain.geometry import polygon_bbox
from omniocr.domain.ir import Atom, DocumentRevision
from omniocr.relations.table_header import TableModel, resolve_all

OPEN, CLOSE = "⟦", "⟧"
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
MAX_UNIT_CHARS = 2000


def clean(text: str) -> str:
    t = _CTRL.sub(" ", text).replace(OPEN, "[").replace(CLOSE, "]")
    return t[:MAX_UNIT_CHARS]


@dataclass(frozen=True)
class Unit:
    atom_id: str
    page_index: int
    kind: str  # line | cell
    text: str
    table_id: str | None = None
    row: int | None = None
    col: int | None = None
    col_span: int = 1
    header: bool = False  # in the table's header band (FR-18.3), including repeated headers

    form_header_id: str | None = None
    overlapping_title: str | None = None
    side_key: str | None = None
    side_count: int = 0
    measured_integer: str | None = field(default=None, kw_only=True)

    def render(self, handle: str, repeated: bool = False) -> str:
        where = f" [table {self.table_id} r{self.row} c{self.col}]" if self.table_id else ""
        rep = " (repeated header)" if repeated else ""
        return f"{OPEN}{handle}{CLOSE}{where}{rep} {clean(self.text)}"


@dataclass
class Chunk:
    index: int
    units: list[Unit]
    repeated: list[Unit] = field(default_factory=list)

    @property
    def pages(self) -> tuple[int, ...]:
        return tuple(sorted({u.page_index for u in self.units}))

    @property
    def atom_ids(self) -> set[str]:
        return {u.atom_id for u in self.units} | {u.atom_id for u in self.repeated}

    def entries(self) -> list[tuple[str, Unit, bool]]:
        return self._handles()

    def _handles(self) -> list[tuple[str, Unit, bool]]:
        """Short citation handles (L1, L2, ...) local to this chunk. Models copy long atom IDs unreliably;
        a handle resolves only to an atom in this chunk, so a miscopied citation is still rejected."""
        both = [(u, True) for u in self.repeated] + [(u, False) for u in self.units]
        return [(f"L{i + 1}", u, rep) for i, (u, rep) in enumerate(both)]

    @property
    def citations(self) -> dict[str, str]:
        """Citation → atom ID for every form a reply may cite: the handle or the atom ID itself."""
        out = {u.atom_id: u.atom_id for u in self.repeated + self.units}
        out.update({h: u.atom_id for h, u, _ in self._handles()})
        return out

    def render(self) -> str:
        out: list[str] = []
        page: int | None = None
        for h, u, rep in self._handles():
            if not rep and u.page_index != page:
                page = u.page_index
                out.append(f"--- page {page + 1} ---")
            out.append(u.render(h, repeated=rep))
        return "\n".join(out)

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.render().encode()).hexdigest()


def _ordered(rev: DocumentRevision, positions: dict[str, tuple[int, int]]) -> list[Atom]:
    """Atoms in document order: page, then top-level reading order, then each subtree in order."""
    out: list[Atom] = []
    for page in sorted(rev.pages, key=lambda p: p.page_index):
        children: dict[str | None, list[Atom]] = {}
        for a in page.atoms:
            children.setdefault(a.parent_id, []).append(a)
        for kids in children.values():
            # Providers may emit cells column-first. Only trust complete grids,
            # and keep the original order for mixed or malformed subtrees.
            if all(a.atom_id in positions for a in kids):
                kids.sort(key=lambda a: positions[a.atom_id])
            else:
                kids.sort(key=lambda a: (a.reading_order, a.atom_id))

        stack: list[tuple[str | None, int]] = [(None, 0)]
        while stack:
            parent, i = stack.pop()
            kids = children.get(parent, [])
            if i >= len(kids) or len(stack) > 8:
                continue
            a = kids[i]
            out.append(a)
            stack.append((parent, i + 1))
            stack.append((a.atom_id, 0))
    return out


def overlapping_title(lines: list[Atom]) -> str | None:
    """Keep an intact header reading when a different candidate split across the same pixels."""
    if len(lines) != 2:
        return None
    whole, fragment = sorted(lines, key=lambda a: bool(a.attributes.get("split_from")))
    if (
        whole.attributes.get("split_from")
        or not fragment.attributes.get("split_from")
        or fragment.attributes.get("split_by") != "word_boxes"
        or not re.fullmatch(r"[A-Za-z]{1,4}", fragment.text)
        or not whole.candidate_ids
        or not fragment.candidate_ids
        or not set(whole.candidate_ids).isdisjoint(fragment.candidate_ids)
        or not whole.polygon
        or not fragment.polygon
        or any(a.attributes.get("superseded_by") for a in lines)
    ):
        return None
    main, part = polygon_bbox(whole.polygon), polygon_bbox(fragment.polygon)
    if (
        main.iou(part) >= 0.4
        and main.xmin <= part.xmin
        and main.ymin <= part.ymin
        and main.xmax >= part.xmax
        and main.ymax >= part.ymax
    ):
        return whole.text
    return None


def _complete_grid(model: TableModel, atoms: dict[str, Atom]) -> bool:
    attrs = atoms[model.table_id].attributes
    if (
        model.problems
        or attrs.get("irregular")
        or attrs.get("grid_agreement") is False
        or attrs.get("straddling_lines")
        or attrs.get("superseded_by")
    ):
        return False
    for c in model.cells.values():
        cell = atoms[c.atom_id]
        if (
            c.row_span != 1
            or "row" not in cell.attributes
            or "col" not in cell.attributes
            or cell.attributes.get("content") == "conflict"
            or cell.attributes.get("superseded_by")
            or not c.text.strip()
        ):
            return False
    return True


def side_headers(model: TableModel, atoms: dict[str, Atom]) -> dict[str, str]:
    """One or two adjacent key/value pairs per row on a consistent physical grid."""
    if not 2 <= model.rows <= 8 or len(model.cells) > 16 or not _complete_grid(model, atoms):
        return {}
    pairs: dict[str, str] = {}
    pattern = None
    for row in range(model.rows):
        cells = sorted((c for c in model.cells.values() if c.row == row), key=lambda c: c.col)
        spans = [(c.col, c.col_span) for c in cells]
        if len(cells) not in (2, 4) or (pattern is not None and pattern != spans):
            return {}
        pattern = spans
        for left, right in zip(cells[::2], cells[1::2], strict=True):
            pairs[right.atom_id] = left.atom_id
    return pairs


def form_headers(model: TableModel, atoms: dict[str, Atom]) -> dict[str, str]:
    """Pair a single data row with an exact header grid, including matching merged spans."""
    if model.rows != 2 or model.header_rows != 1 or not _complete_grid(model, atoms):
        return {}
    headers: dict[tuple[int, int], str] = {}
    values: dict[tuple[int, int], str] = {}
    for c in model.cells.values():
        (headers if c.row == 0 else values)[c.col, c.col_span] = c.atom_id
    if headers.keys() != values.keys():
        return {}
    return {value: headers[key] for key, value in values.items()}


def units_of(rev: DocumentRevision) -> list[Unit]:
    units: list[Unit] = []
    idx = rev.atom_index()
    models = resolve_all(rev.pages)
    positions = {}
    forms = {}
    sides: dict[str, tuple[str, int]] = {}
    for model in models:
        forms.update(form_headers(model, idx))
        pairs = side_headers(model, idx)
        sides.update({value: (key, len(pairs)) for value, key in pairs.items()})
        attrs = idx[model.table_id].attributes
        if not model.problems and not attrs.get("irregular") and attrs.get("grid_agreement") is not False:
            positions.update({c.atom_id: (c.row, c.col) for c in model.cells.values()})
    ordered = _ordered(rev, positions)
    header_cells = {c.atom_id for m in models for c in m.cells.values() if c.role == "header"}
    cell_lines: dict[str, list[Atom]] = {}
    ordered = [a for a in ordered if not a.attributes.get("superseded_by")]
    for a in ordered:
        if a.is_text_unit and a.parent_id and idx[a.parent_id].kind == "cell":
            cell_lines.setdefault(a.parent_id, []).append(a)
    for a in ordered:
        parent = idx.get(a.parent_id) if a.parent_id else None
        if a.kind == "cell":
            r, c = a.attributes.get("row"), a.attributes.get("col")
            lines = cell_lines.get(a.atom_id, [])
            text = a.text or " ".join(line.text for line in lines)
            if text.strip():
                units.append(
                    Unit(
                        a.atom_id,
                        a.page_index,
                        "cell",
                        text,
                        a.parent_id,
                        int(r or 0),
                        int(c or 0),
                        int(a.attributes.get("col_span") or 1),
                        a.atom_id in header_cells,
                        forms.get(a.atom_id),
                        overlapping_title(lines) if a.atom_id in header_cells else None,
                        *sides.get(a.atom_id, (None, 0)),
                        measured_integer=str(a.attributes["measured_integer"])
                        if a.attributes.get("measured_integer")
                        else None,
                    )
                )
        elif a.is_text_unit and (parent is None or parent.kind != "cell") and a.text.strip():
            units.append(Unit(a.atom_id, a.page_index, "line", a.text))
    return units


WIDEST_HANDLE = "L99999"


def _group(u: Unit) -> tuple[int, str | None, str | int | None]:
    if u.table_id is None:
        return u.page_index, None, u.atom_id
    return u.page_index, u.table_id, "header" if u.header else u.row


def chunk(units: list[Unit], max_chars: int = 8000) -> list[Chunk]:
    """Pack complete header bands and rows. An indivisible oversized row plus
    its headers stays isolated for the caller's hard request-budget check."""
    if max_chars < MAX_UNIT_CHARS + 200:
        raise ValueError("max_chars must leave room for the longest unit")
    chunks: list[Chunk] = []
    cur: list[Unit] = []
    rep: list[Unit] = []
    size = 0
    headers: dict[str, list[Unit]] = {}
    for _, members in groupby(units, key=_group):
        group = list(members)
        first = group[0]
        n = sum(len(u.render(WIDEST_HANDLE)) + 1 for u in group)
        marker = len(f"--- page {first.page_index + 1} ---\n")
        new_page = not cur or first.page_index != cur[-1].page_index
        if cur and (
            size + n + (marker if new_page else 0) > max_chars or (new_page and size > max_chars * 0.6)
        ):
            chunks.append(Chunk(len(chunks), cur, rep))
            cur, rep, size = [], [], 0
            new_page = True
            if first.table_id is not None and not first.header:
                rep = list(headers.get(first.table_id, []))
                size = sum(len(h.render(WIDEST_HANDLE, True)) + 1 for h in rep)
        if first.table_id is not None and first.header:
            headers.setdefault(first.table_id, []).extend(group)
        cur.extend(group)
        size += n + (marker if new_page else 0)
    if cur:
        chunks.append(Chunk(len(chunks), cur, rep))
    return chunks
