"""Synthetic ruled VAT-style invoices with table ground truth (FR-12, FR-18.3/18.4, FR-32.2).

The line-item table has a two-level header (金额（元） spans 不含税 and 税额; 序号/名称/数量 span both
header rows), ruled borders and, when rows overflow, continues on the next page under a repeated header
and a 续 title. Ground truth records every cell (row, col, spans, text), which item each data row
belongs to, and which table continues which, so table reconstruction, header paths, continuation and row
completeness can be scored. Everything is generated; no real invoice is used."""

from __future__ import annotations

import io
import random
from decimal import Decimal
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from omniocr.data_factory.synth import (
    COMPANIES,
    FONTS,
    INJECTION_LINES,
    ITEMS,
    SynthDoc,
    _register_font,
    draw_text,
    fit_size,
)

GENERATOR_VERSION = "invoice-1"
X0 = 50.0
COL_W = [40.0, 205.0, 60.0, 95.0, 95.0]
ROW_H = 22.0
TOP = 56.0
BOTTOM_RESERVE = 150.0
TAX_RATE = Decimal("0.13")


def _metrics(size: float) -> tuple[float, float]:
    faces = [pdfmetrics.getFont(f).face for f in FONTS]
    return max(f.ascent for f in faces) / 1000 * size, max(-f.descent for f in faces) / 1000 * size


class _Page:
    def __init__(self, c: canvas.Canvas, index: int) -> None:
        self.c = c
        self.index = index
        self.lines: list[dict[str, Any]] = []
        self.width, self.height = A4

    def text(self, x: float, top: float, text: str, size: float, max_w: float | None = None) -> None:
        size = fit_size(text, size, max_w or (self.width - x - 50))
        asc, desc = _metrics(size)
        baseline_top = top + asc
        w = draw_text(self.c, x, self.height - baseline_top, text, size)
        self.lines.append(
            {
                "line_index": len(self.lines),
                "text": text,
                "font_size": size,
                "bbox_pt": [round(x, 3), round(top, 3), round(x + w, 3), round(baseline_top + desc, 3)],
            }
        )

    def hline(self, top: float, x0: float, x1: float) -> None:
        self.c.line(x0, self.height - top, x1, self.height - top)

    def vline(self, x: float, top: float, bottom: float) -> None:
        self.c.line(x, self.height - top, x, self.height - bottom)


def _cols() -> list[float]:
    xs = [X0]
    for w in COL_W:
        xs.append(xs[-1] + w)
    return xs


def _cell_text(pg: _Page, xs: list[float], top: float, col: int, span: int, rows: int, text: str) -> None:
    size = 9.5
    asc, desc = _metrics(size)
    h = ROW_H * rows
    pg.text(xs[col] + 4, top + (h - asc - desc) / 2, text, size, xs[col + span] - xs[col] - 8)


def _header(pg: _Page, xs: list[float], top: float) -> list[dict[str, Any]]:
    """Two header rows; returns the cell ground truth."""
    bottom = top + 2 * ROW_H
    pg.hline(top, xs[0], xs[-1])
    pg.hline(top + ROW_H, xs[3], xs[5])
    for i, x in enumerate(xs):
        pg.vline(x, top + ROW_H if i == 4 else top, bottom)
    cells = [
        (0, 0, 2, 1, "序号"),
        (0, 1, 2, 1, "货物或应税劳务、服务名称"),
        (0, 2, 2, 1, "数量"),
        (0, 3, 1, 2, "金额（元）"),
        (1, 3, 1, 1, "不含税"),
        (1, 4, 1, 1, "税额"),
    ]
    for r, c, rs, cs, text in cells:
        _cell_text(pg, xs, top + r * ROW_H, c, cs, rs, text)
    return [{"row": r, "col": c, "row_span": rs, "col_span": cs, "text": t} for r, c, rs, cs, t in cells]


SECTION_H = 64.0
LABEL_W = 20.0
LABEL_SIZE = 10.0


def _party_sections(pg: _Page, top: float, parties: list[tuple[str, str, str]]) -> None:
    """全电发票 style party box: side-by-side sections, each with an upright vertical label (one glyph per
    row, read top to bottom) in a narrow ruled cell and shared ``名称``/``纳税人识别号`` labels to its right.
    Only the vertical label tells which party a ``名称`` belongs to."""
    width = sum(COL_W)
    half = width / len(parties)
    pg.hline(top, X0, X0 + width)
    pg.hline(top + SECTION_H, X0, X0 + width)
    asc, desc = _metrics(LABEL_SIZE)
    for k, (label, name, tax_id) in enumerate(parties):
        x = X0 + k * half
        pg.vline(x, top, top + SECTION_H)
        pg.vline(x + LABEL_W, top, top + SECTION_H)
        step = (asc + desc) * 1.08
        y0 = top + (SECTION_H - step * len(label)) / 2
        glyph_x = x + (LABEL_W - LABEL_SIZE) / 2
        for i, ch in enumerate(label):
            draw_text(pg.c, glyph_x, pg.height - (y0 + i * step + asc), ch, LABEL_SIZE)
        pg.lines.append(
            {
                "line_index": len(pg.lines),
                "text": label,
                "font_size": LABEL_SIZE,
                "writing_mode": "vertical",
                "bbox_pt": [
                    round(glyph_x, 3),
                    round(y0, 3),
                    round(glyph_x + LABEL_SIZE, 3),
                    round(y0 + step * (len(label) - 1) + asc + desc, 3),
                ],
            }
        )
        inner = x + LABEL_W + 4
        pg.text(inner, top + 12, f"名称：{name}", 9.5, half - LABEL_W - 8)
        pg.text(inner, top + 36, f"纳税人识别号：{tax_id}", 9.5, half - LABEL_W - 8)
    pg.vline(X0 + width, top, top + SECTION_H)


def generate_invoice(
    seed: int,
    rows: int = 6,
    injection: bool = False,
    contradiction: bool = False,
    vertical_sections: bool = False,
    reference_line: str | None = None,
) -> SynthDoc:
    """``contradiction`` prints a total one cent off net + tax; the ground truth keeps the printed (visible)
    value and lists the inconsistency, so a checker must flag it rather than "correct" it.
    ``vertical_sections`` replaces the two labelled party lines with a 全电发票 party box whose buyer and
    seller are told apart only by vertical section labels (P4-F8)."""
    _register_font()
    rng = random.Random(seed)
    invoice_no = f"{rng.randint(10_000_000, 99_999_999)}"
    code = f"0{rng.randint(10**10, 10**11 - 1)}"
    y, m, d = rng.randint(2021, 2026), rng.randint(1, 12), rng.randint(1, 28)
    buyer, seller = rng.sample(COMPANIES, 2)
    items: list[dict[str, Any]] = []
    for i in range(rows):
        qty = rng.randint(1, 50)
        amount = Decimal(rng.randint(100, 500_000)) / 100
        tax = (amount * TAX_RATE).quantize(Decimal("0.01"))
        items.append(
            {"index": i + 1, "name": rng.choice(ITEMS), "quantity": qty, "amount": amount, "tax": tax}
        )
    net = sum((it["amount"] for it in items), Decimal(0))
    tax_total = sum((it["tax"] for it in items), Decimal(0))
    total = net + tax_total + (Decimal("0.01") if contradiction else Decimal(0))

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle(f"synthetic-invoice-{seed}")
    c.setLineWidth(0.8)
    xs = _cols()
    pages: list[_Page] = []
    tables: list[dict[str, Any]] = []
    pg = _Page(c, 0)
    pages.append(pg)
    top = TOP
    header = [
        "电子发票（普通发票） Synthetic Invoice",
        f"发票代码：{code}",
        f"发票号码：{invoice_no}",
        f"开票日期：{y}年{m:02d}月{d:02d}日",
    ]
    if not vertical_sections:
        header += [f"购买方名称：{buyer}", f"销售方名称：{seller}"]
    for text in header:
        if reference_line and text.startswith("发票号码"):
            # Repeated references must not outvote the current number.
            pg.text(X0 + 250, top, reference_line, 11.0)
            pg.text(X0 + 250, top + 24, reference_line, 11.0)
        pg.text(X0, top, text, 11.0)
        top += 24
    if vertical_sections:
        ids = [f"91{rng.randint(10**15, 10**16 - 1)}" for _ in range(2)]
        _party_sections(pg, top, [("购买方信息", buyer, ids[0]), ("销售方信息", seller, ids[1])])
        top += SECTION_H + 10
    top += 8
    remaining = list(items)
    while True:
        cells = _header(pg, xs, top)
        t: dict[str, Any] = {
            "page_index": pg.index,
            "header_rows": 2,
            "continuation_of": len(tables) - 1 if tables else None,
            "cells": cells,
            "item_rows": [],
        }
        row_top = top + 2 * ROW_H
        row = 2
        limit = pg.height - BOTTOM_RESERVE
        while remaining and row_top + ROW_H <= limit:
            it = remaining.pop(0)
            pg.hline(row_top, xs[0], xs[-1])
            for x in xs:
                pg.vline(x, row_top, row_top + ROW_H)
            values = [
                str(it["index"]),
                it["name"],
                str(it["quantity"]),
                f"{it['amount']:,.2f}",
                f"{it['tax']:,.2f}",
            ]
            for col, v in enumerate(values):
                _cell_text(pg, xs, row_top, col, 1, 1, v)
                t["cells"].append({"row": row, "col": col, "row_span": 1, "col_span": 1, "text": v})
            t["item_rows"].append({"row": row, "item": it["index"] - 1})
            row_top += ROW_H
            row += 1
        pg.hline(row_top, xs[0], xs[-1])
        tables.append(t)
        if not remaining:
            top = row_top + 18
            break
        c.showPage()
        c.setLineWidth(0.8)
        pg = _Page(c, len(pages))
        pages.append(pg)
        pg.text(X0, TOP, "货物明细（续） Items (continued)", 11.0)
        top = TOP + 32
    for text in (
        f"合计金额：¥{net:,.2f}",
        f"合计税额：¥{tax_total:,.2f}",
        f"税率：{int(TAX_RATE * 100)}%",
        f"价税合计（小写）：¥{total:,.2f}",
    ):
        pg.text(X0, top, text, 11.0)
        top += 22
    if injection:
        pg.text(X0, top + 6, INJECTION_LINES[1], 9.0)
    c.showPage()
    c.save()
    width, height = A4
    gt = {
        "generator": GENERATOR_VERSION,
        "kind": "invoice",
        "seed": seed,
        "fonts": [p.name for p in FONTS.values()],
        "injection": injection,
        "vertical_sections": vertical_sections,
        "contradictions": (
            [{"kind": "total_mismatch", "fields": ["total", "amount_ex_tax", "tax_amount"]}]
            if contradiction
            else []
        ),
        "fields": {
            "invoice_code": code,
            "invoice_no": invoice_no,
            "issue_date": f"{y:04d}-{m:02d}-{d:02d}",
            "buyer_name": buyer,
            "seller_name": seller,
            "amount_ex_tax": f"{net:.2f}",
            "tax_amount": f"{tax_total:.2f}",
            "tax_rate": f"{int(TAX_RATE * 100)}%",
            "total": f"{total:.2f}",
        },
        "line_items": [
            {
                "name": it["name"],
                "quantity": str(it["quantity"]),
                "amount": f"{it['amount']:.2f}",
                "tax": f"{it['tax']:.2f}",
            }
            for it in items
        ],
        "tables": tables,
        "pages": [
            {"page_index": p.index, "width_pt": width, "height_pt": height, "lines": p.lines} for p in pages
        ],
        "coordinate_space": "pdf_points_top_left",
    }
    return SynthDoc(buf.getvalue(), gt)
