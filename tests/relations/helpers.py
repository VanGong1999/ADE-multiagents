"""Hand-placed synthetic revisions for relation tests."""

from __future__ import annotations

from typing import Any

from omniocr.domain.ir import Atom, DocumentRevision, PageIR
from omniocr.domain.states import PageOutcome


def box(x0: float, y0: float, x1: float, y1: float) -> list[tuple[float, float]]:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def line(pi: int, i: int, text: str, x0: float, y0: float, w: float | None = None, h: float = 20) -> Atom:
    return Atom(
        atom_id=f"p{pi}-l{i}",
        parent_id=f"p{pi}-b0",
        page_index=pi,
        kind="line",
        reading_order=i,
        text=text,
        polygon=box(x0, y0, x0 + (w if w is not None else 12 * max(1, len(text))), y0 + h),
        localization="native",
        granularity="line",
    )


def table(
    pi: int,
    k: int,
    x0: float,
    y0: float,
    widths: list[float],
    cells: list[dict[str, Any]],
    row_h: float = 30,
) -> list[Atom]:
    """``cells``: {row, col, row_span, col_span, text}; positions come from ``widths`` and ``row_h``."""
    tid = f"p{pi}-tbl{k}"
    nr = max(c["row"] + c.get("row_span", 1) for c in cells)
    xs = [x0]
    for w in widths:
        xs.append(xs[-1] + w)
    out = [
        Atom(
            atom_id=tid,
            parent_id=f"p{pi}-b0",
            page_index=pi,
            kind="table",
            reading_order=500 + k,
            polygon=box(x0, y0, xs[-1], y0 + nr * row_h),
            localization="estimated",
            granularity="block",
            attributes={"rows": nr, "cols": len(widths)},
        )
    ]
    for c in cells:
        r, col, rs, cs = c["row"], c["col"], c.get("row_span", 1), c.get("col_span", 1)
        cid = f"{tid}-r{r}c{col}"
        poly = box(xs[col], y0 + r * row_h, xs[col + cs], y0 + (r + rs) * row_h)
        out.append(
            Atom(
                atom_id=cid,
                parent_id=tid,
                page_index=pi,
                kind="cell",
                reading_order=600 + r * 100 + col,
                text=c["text"],
                polygon=poly,
                localization="estimated",
                granularity="cell",
                attributes={"row": r, "col": col, "row_span": rs, "col_span": cs},
            )
        )
        if c["text"]:
            out.append(
                Atom(
                    atom_id=f"{cid}-l0",
                    parent_id=cid,
                    page_index=pi,
                    kind="line",
                    reading_order=0,
                    text=c["text"],
                    polygon=box(xs[col] + 2, y0 + r * row_h + 2, xs[col + cs] - 2, y0 + (r + rs) * row_h - 2),
                    localization="native",
                    granularity="line",
                )
            )
    return out


def rev(
    pages: list[list[Atom]], height: int = 1000, labels: dict[int, str] | None = None
) -> DocumentRevision:
    out = []
    text = ""
    for pi, atoms in enumerate(pages):
        spanned = []
        for a in atoms:
            if a.text:
                spanned.append(a.model_copy(update={"text_span": (len(text), len(text) + len(a.text))}))
                text += a.text + "\n"
            else:
                spanned.append(a)
        atoms = spanned
        block = Atom(
            atom_id=f"p{pi}-b0",
            parent_id=None,
            page_index=pi,
            kind="block",
            reading_order=0,
            granularity="block",
        )
        out.append(
            PageIR(
                page_index=pi,
                width_px=800,
                height_px=height,
                render_dpi=200,
                render_artifact_id=f"art{pi}",
                render_sha256=None,
                outcome=PageOutcome.OK,
                atoms=[block, *atoms],
                printed_label=(labels or {}).get(pi),
            )
        )
    return DocumentRevision(
        document_id="doc_rel", revision=1, source_sha256="0" * 64, text_stream_id="ts", text=text, pages=out
    )


HEADER = [
    {"row": 0, "col": 0, "row_span": 2, "text": "序号"},
    {"row": 0, "col": 1, "row_span": 2, "text": "名称"},
    {"row": 0, "col": 2, "col_span": 2, "text": "金额（元）"},
    {"row": 1, "col": 2, "text": "不含税"},
    {"row": 1, "col": 3, "text": "税额"},
]


def body(start: int, n: int, first: int = 1) -> list[dict[str, Any]]:
    cells = []
    for i in range(n):
        r = start + i
        cells += [
            {"row": r, "col": 0, "text": str(first + i)},
            {"row": r, "col": 1, "text": f"货物{first + i}"},
            {"row": r, "col": 2, "text": f"{100 + i}.00"},
            {"row": r, "col": 3, "text": f"{13 + i}.00"},
        ]
    return cells
