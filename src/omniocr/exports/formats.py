"""Additional pinned-revision export formats (FR-11): TXT, sanitized HTML, multi-sheet XLSX and JSONL chunks.

All renderers read the same revision bundle and keep physical page numbers, dispositions and provenance.
XLSX is written as plain OOXML: every cell is an inline string carrying the ``quotePrefix`` style, so no
cell is ever stored as a formula and spreadsheet apps show leading ``= + - @`` verbatim as text. JSONL is a
strict transcription (text exactly as recognised, one chunk per line or table) and carries its own hash."""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import zipfile
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from omniocr.domain.ir import DocumentRevision
from omniocr.domain.transcript import is_transcript_text, plain_units, transcript_atoms
from omniocr.grounding.crossing_lines import crossing_lines
from omniocr.operations.classify import sections

_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
MAX_SHEETS = 200
MAX_XLSX_GRID_CELLS = 1_000_000
SHEET_CELL_CHARS = 32767


def _lines(page: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(
        (a for a in transcript_atoms(page["atoms"]) if is_transcript_text(a)),
        key=lambda a: a["reading_order"],
    )


def _tables(page: dict[str, Any]) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    atoms = transcript_atoms(page["atoms"])
    cells: dict[str, list[dict[str, Any]]] = {}
    for atom in atoms:
        if atom["kind"] == "cell":
            cells.setdefault(atom["parent_id"], []).append(atom)
    tables = sorted((a for a in atoms if a["kind"] == "table"), key=lambda a: a["reading_order"])
    return [(table, cells.get(table["atom_id"], [])) for table in tables]


class TableShapeError(ValueError):
    """A structural export would misrepresent this grid."""


class ExportGrid:
    def __init__(self, cells: list[dict[str, Any]]) -> None:
        self.anchors: dict[tuple[int, int], tuple[int, int, str]] = {}
        self.covered: set[tuple[int, int]] = set()
        self.height = self.width = 0
        for cell in cells:
            attrs = cell["attributes"]
            if attrs.get("row") is None or attrs.get("col") is None:
                raise TableShapeError("table cell position unavailable")
            row, col = int(attrs["row"]), int(attrs["col"])
            rs = 1 if attrs.get("row_span") is None else int(attrs["row_span"])
            cs = 1 if attrs.get("col_span") is None else int(attrs["col_span"])
            if min(row, col) < 0 or min(rs, cs) < 1:
                raise TableShapeError("invalid table cell coordinates or span")
            self.height = max(self.height, row + rs)
            self.width = max(self.width, col + cs)
            if self.height * self.width > 1_000_000:
                raise ValueError("table exceeds one million output grid positions")
            for r in range(row, row + rs):
                for c in range(col, col + cs):
                    if (r, c) in self.covered:
                        raise TableShapeError("overlapping table cells")
                    self.covered.add((r, c))
            self.anchors[row, col] = (rs, cs, cell.get("text") or "")

    def rows(self) -> list[list[str]]:
        rows = [[""] * self.width for _ in range(self.height)]
        for (r, c), (_, _, value) in self.anchors.items():
            rows[r][c] = value
        return rows

    def html(self) -> str:
        rows = []
        for r in range(self.height):
            cells = []
            for c in range(self.width):
                anchor = self.anchors.get((r, c))
                if anchor is None and (r, c) in self.covered:
                    continue
                rs, cs, value = anchor or (1, 1, "")
                rowspan = f' rowspan="{rs}"' if rs > 1 else ""
                colspan = f' colspan="{cs}"' if cs > 1 else ""
                cells.append(f"<td{rowspan}{colspan}>{html.escape(value)}</td>")
            rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table>" + "".join(rows) + "</table>"

    def merges(self) -> list[str]:
        return [
            f"{_col(c)}{r + 1}:{_col(c + cs - 1)}{r + rs}"
            for (r, c), (rs, cs, _) in self.anchors.items()
            if rs > 1 or cs > 1
        ]


# ---------------------------------------------------------------- TXT


def render_txt(bundle: dict[str, Any]) -> bytes:
    doc = bundle["document"]
    out = []
    for p in doc["pages"]:
        out.append(f"=== page {p['page_index'] + 1} ({p['outcome']}) ===")
        out += [a["text"] for a in plain_units(transcript_atoms(p["atoms"]))]
    return ("\n".join(out) + "\n").encode()


# ---------------------------------------------------------------- HTML


def render_html(bundle: dict[str, Any]) -> bytes:
    """Static, script-free HTML. Every text node is escaped and no attribute carries document content."""
    doc = bundle["document"]
    e = html.escape
    out = [
        "<!DOCTYPE html>",
        '<html><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'\">",
        f"<title>{e(doc['document_id'])} r{int(doc['revision'])}</title></head><body>",
    ]
    if bundle.get("fields"):
        out.append(
            '<table class="fields"><thead><tr><th>field</th><th>value</th><th>disposition</th>'
            "<th>page</th></tr></thead><tbody>"
        )
        for f in bundle["fields"]:
            ev = f["evidence"][0] if f["evidence"] else None
            page = str(ev["page_index"] + 1) if ev else ""
            out.append(
                f"<tr><td>{e(f['name'])}</td><td>{e(f['raw'] or '')}</td>"
                f"<td>{e(str(f['disposition']))}</td><td>{page}</td></tr>"
            )
        out.append("</tbody></table>")
    for p in doc["pages"]:
        out.append(f"<section><h2>Page {int(p['page_index']) + 1} ({e(str(p['outcome']))})</h2>")
        out += [f"<p>{e(a['text'])}</p>" for a in _lines(p)]
        for _, cells in _tables(p):
            out.append(ExportGrid(cells).html())
        out.append("</section>")
    out.append("</body></html>")
    return "\n".join(out).encode()


# ---------------------------------------------------------------- XLSX


def _cell_xml(ref: str, value: str, style: int = 1) -> str:
    v = _XML_BAD.sub("\ufffd", value)[:SHEET_CELL_CHARS]
    return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{xml_escape(v)}</t></is></c>'


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_xml(rows: list[list[str]], merges: list[str]) -> str:
    cols = ""
    if rows and rows[0]:
        # Sample a bounded prefix without transposing a potentially tall grid.
        widths = [20] * len(rows[0])
        for sample in rows[:200]:
            for column, value in enumerate(sample):
                widths[column] = max(widths[column], min(60, len(value[:60].encode("utf-8")) + 3))
        cols = (
            "<cols>"
            + "".join(
                f'<col min="{i}" max="{i}" width="{width}" customWidth="1"/>'
                for i, width in enumerate(widths, 1)
            )
            + "</cols>"
        )
    body = "".join(
        f'<row r="{r + 1}">'
        + "".join(_cell_xml(f"{_col(c)}{r + 1}", v) for c, v in enumerate(row))
        + "</row>"
        for r, row in enumerate(rows)
    )
    merged = ""
    if merges:
        refs = "".join(f'<mergeCell ref="{ref}"/>' for ref in merges)
        merged = f'<mergeCells count="{len(merges)}">{refs}</mergeCells>'
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{cols}<sheetData>{body}</sheetData>{merged}</worksheet>"
    )


REVIEW_COLUMNS = (
    "source_raw",
    "source_normalized",
    "review_decision",
    "decision_id",
    "source_page_number",
    "source_atom_id",
)


def review_cells(field: dict[str, Any]) -> list[str]:
    review = field.get("review") or {}
    refs = review.get("source_evidence", field.get("evidence", []))
    source = refs[0] if refs else {}
    return [
        review.get("source_raw", field["raw"]) or "",
        review.get("source_normalized", field["normalized"]) or "",
        review.get("decision", ""),
        review.get("decision_id", ""),
        str(source["page_index"] + 1) if source else "",
        source.get("atom_id", ""),
    ]


def crossing_rows(conflict: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> list[list[str]]:
    """Keep addresses and source lines identical across the single and batch workbooks."""
    rows = []
    for hit in conflict["lines"]:
        refs = [by_id[cid]["attributes"] for cid in hit["cells"]]
        addresses = ", ".join(f"{_col(int(a['col']))}{int(a['row']) + 1}" for a in refs)
        line = by_id[hit["line_id"]]
        if max(len(x.encode("utf-16-le")) for x in (addresses, line["text"])) > 2 * SHEET_CELL_CHARS:
            raise ValueError("unassigned line exceeds Excel text limit")
        rows.append([addresses, line["text"], hit["line_id"], "check_source"])
    if conflict["incomplete"]:
        rows.append(["", "", "", "incomplete_check_page"])
    return rows


def page_issues(bundle: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep page failures separate from transcription and field review decisions."""
    issues = []
    for page in bundle["document"]["pages"]:
        if page.get("outcome") not in {"failed", "partial", "skipped"}:
            continue
        code = (page.get("failure_reason") or "").partition(":")[0]
        issues.append(
            {
                "page_number": page["page_index"] + 1,
                "outcome": page["outcome"],
                "reason": code if re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", code) else None,
            }
        )
    return issues


def _xlsx_sheets(bundle: dict[str, Any]) -> list[tuple[str, list[list[str]], list[str]]]:
    fields = [["field", "raw", "normalized", "disposition", "page_number", "atom_id", "reasons"]]
    reviewed = any(f.get("review") for f in bundle["fields"])
    if reviewed:
        fields[0].extend(REVIEW_COLUMNS)
    for f in bundle["fields"]:
        ev = f["evidence"][0] if f["evidence"] else {}
        fields.append(
            [
                f["name"],
                f["raw"] or "",
                f["normalized"] or "",
                str(f["disposition"]),
                str(ev["page_index"] + 1) if ev else "",
                ev.get("atom_id", ""),
                ";".join(f.get("reasons") or []),
                *(review_cells(f) if reviewed else []),
            ]
        )
    sheets: list[tuple[str, list[list[str]], list[str]]] = [("fields", fields, [])]
    review = [["sheet", "cell", "status", "atom_id"]]
    unresolved = [["sheet", "page_number", "overlapping_cells", "unassigned_text", "line_id", "status"]]
    positions = 0
    for p in bundle["document"]["pages"]:
        crossings = crossing_lines(p)
        by_id = {a["atom_id"]: a for a in p["atoms"]} if crossings else {}
        for i, (table, cells) in enumerate(_tables(p)):
            if len(sheets) >= MAX_SHEETS:
                raise ValueError(f"more than {MAX_SHEETS} sheets")
            grid = ExportGrid(cells)
            if grid.width > 16384:
                raise ValueError("table exceeds the XLSX column limit")
            positions += grid.width * grid.height
            if positions > MAX_XLSX_GRID_CELLS:
                raise ValueError("workbook grid exceeds cell limit")
            title = f"p{p['page_index'] + 1}_t{i + 1}"
            for cell in cells:
                attrs = cell["attributes"]
                status = attrs.get("content") or ("text" if cell.get("text") else "unread")
                if status not in ("text", "empty"):
                    ref = f"{_col(int(attrs['col']))}{int(attrs['row']) + 1}"
                    review.append([title, ref, status, cell["atom_id"]])
            if conflict := crossings.get(table["atom_id"]):
                page = str(p["page_index"] + 1)
                unresolved.extend([title, page, *row] for row in crossing_rows(conflict, by_id))
            sheets.append((title, grid.rows(), grid.merges()))
    if len(sheets) > 1 and not bundle["fields"]:
        # Keep the named fields tab for readers, but open a table-only document on its data.
        sheets.append(sheets.pop(0))
    if len(review) > 1:
        if len(sheets) >= MAX_SHEETS:
            raise ValueError(f"more than {MAX_SHEETS} sheets")
        sheets.append(("cell_review", review, []))
    if len(unresolved) > 1:
        if len(sheets) >= MAX_SHEETS or len(unresolved) > 1_048_576:
            raise ValueError("unassigned lines exceed workbook limits")
        sheets.append(("unassigned_lines", unresolved, []))
    if issues := page_issues(bundle):
        if len(sheets) >= MAX_SHEETS:
            raise ValueError("page issues exceed workbook sheet limit")
        rows = [["physical_page", "outcome", "reason_code"]]
        rows.extend([str(p["page_number"]), p["outcome"], p["reason"] or ""] for p in issues)
        sheets.insert(0, ("page_issues", rows, []))
    return sheets


def xlsx_sheets(bundle: dict[str, Any]) -> list[tuple[str, list[list[str]]]]:
    return [(name, rows) for name, rows, _ in _xlsx_sheets(bundle)]


def render_xlsx(bundle: dict[str, Any]) -> bytes:
    return package_xlsx([(name, _sheet_xml(rows, merges)) for name, rows, merges in _xlsx_sheets(bundle)])


def package_xlsx(sheets: list[tuple[str, str]], custom_styles: str | None = None) -> bytes:
    """Package trusted sheet definitions with deterministic entry names and timestamps."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ct = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    ]
    ct += [
        f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(len(sheets))
    ]
    ct.append("</Types>")
    wb = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets>'
        + "".join(
            f'<sheet name="{xml_escape(n)}" sheetId="{i + 1}" r:id="rId{i + 1}"/>'
            for i, (n, _) in enumerate(sheets)
        )
        + "</sheets></workbook>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="rId{i + 1}" Type="{rel}/worksheet" Target="worksheets/sheet{i + 1}.xml"/>'
            for i in range(len(sheets))
        )
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="{rel}/styles" Target="styles.xml"/>'
        + "</Relationships>"
    )
    styles = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="{ns}">'
        '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" '
        'quotePrefix="1" applyNumberFormat="1"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        "</styleSheet>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    )
    parts = {
        "[Content_Types].xml": "".join(ct),
        "_rels/.rels": root_rels,
        "xl/workbook.xml": wb,
        "xl/_rels/workbook.xml.rels": wb_rels,
        "xl/styles.xml": custom_styles or styles,
    }
    for i, (_, sheet_xml) in enumerate(sheets):
        parts[f"xl/worksheets/sheet{i + 1}.xml"] = sheet_xml
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data.encode())
    return buf.getvalue()


# ---------------------------------------------------------------- JSONL chunks


def _bbox(poly: list[Any] | None) -> list[float] | None:
    if not poly:
        return None
    xs = [float(p[0]) for p in poly]
    ys = [float(p[1]) for p in poly]
    return [min(xs), min(ys), max(xs), max(ys)]


def render_jsonl(bundle: dict[str, Any]) -> bytes:
    doc = bundle["document"]
    rev = DocumentRevision.model_validate(doc)
    engines = {c.candidate_id: c.engine_id for c in rev.candidates}
    heads, _ = sections(rev)
    stack: list[dict[str, Any]] = []
    head_at = {h["atom_id"]: h for h in heads}
    out = []
    for p in doc["pages"]:
        page_offset = 0
        crossings = crossing_lines(p)
        tables = {t["atom_id"]: cells for t, cells in _tables(p)}
        atoms = (a for a in transcript_atoms(p["atoms"]) if is_transcript_text(a) or a["kind"] == "table")
        for atom in sorted(atoms, key=lambda a: a["reading_order"]):
            heading = head_at.get(atom["atom_id"])
            if heading:
                while stack and stack[-1]["level"] >= heading["level"]:
                    stack.pop()
                stack.append(heading)
            chunk: dict[str, Any] = {
                "mode": "strict_transcription",
                "doc_id": doc["document_id"],
                "revision": doc["revision"],
                "chunk_id": atom["atom_id"],
                "index_key": f"{rev.document_id}/r{rev.revision}/{atom['atom_id']}",
                "source_sha256": rev.source_sha256,
                "candidate_ids": atom.get("candidate_ids", []),
                "engines": sorted({engines[c] for c in atom.get("candidate_ids", []) if c in engines}),
                "requires_review": atom.get("disposition") != "accepted",
                "kind": atom["kind"],
                "page_index": p["page_index"],
                "page_number": p["page_index"] + 1,
                "reading_order": atom["reading_order"],
                "region": {"bbox": _bbox(atom.get("polygon")), "localization": atom.get("localization")},
                "heading_ancestry": [h["title"] for h in stack],
                "source_span": atom.get("text_span"),
                "text_stream_id": doc["text_stream_id"],
                "disposition": atom.get("disposition"),
            }
            if is_transcript_text(atom):
                text = atom["text"]
                chunk.update(text=text, span=[page_offset, page_offset + len(text)])
                page_offset += len(text) + 1
            else:
                cells = tables[atom["atom_id"]]
                if conflict := crossings.get(atom["atom_id"]):
                    chunk.update(unassigned_lines=conflict, requires_review=True)
                chunk["requires_review"] = (
                    chunk["requires_review"]
                    or atom.get("attributes", {}).get("grid_agreement") is False
                    or not cells
                    or any(
                        c.get("disposition") != "accepted"
                        or c["attributes"].get("content") in {"unread", "conflict"}
                        for c in cells
                    )
                )
                chunk["engines"] = sorted(
                    set(chunk["engines"])
                    | {engines[cid] for c in cells for cid in c.get("candidate_ids", []) if cid in engines}
                )
                chunk["cells"] = [
                    {
                        "atom_id": cell["atom_id"],
                        "text": cell.get("text"),
                        "content": cell["attributes"].get("content"),
                        "region": {
                            "bbox": _bbox(cell.get("polygon")),
                            "localization": cell.get("localization"),
                        },
                        "candidate_ids": cell.get("candidate_ids", []),
                        **{k: cell["attributes"].get(k) for k in ("row", "col", "row_span", "col_span")},
                    }
                    for cell in cells
                ]
                try:
                    grid = ExportGrid(cells).rows()
                except TableShapeError as exc:
                    chunk.update(rows=None, span=None, structure_warning=str(exc), requires_review=True)
                    text = json.dumps(chunk["cells"], ensure_ascii=False, sort_keys=True)
                else:
                    chunk.update(rows=grid, span=None)
                    text = json.dumps(grid, ensure_ascii=False)
            chunk["text"] = text
            chunk["text_sha256"] = hashlib.sha256(text.encode()).hexdigest()
            out.append(chunk)
    return "".join(json.dumps(c, ensure_ascii=False, sort_keys=True) + "\n" for c in out).encode()
