"""Deterministic development receipts. Expected fields are never passed to an engine."""

from __future__ import annotations

import io
from decimal import ROUND_HALF_UP, Decimal

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from omniocr.data_factory.invoice import _Page
from omniocr.data_factory.synth import SynthDoc, _register_font


def purchase_receipt(
    seed: int = 0,
    *,
    conflict: bool = False,
    missing_rate: bool = False,
    duplicate: bool = False,
    swap: bool = False,
    english: bool = False,
) -> SynthDoc:
    _register_font()
    order = ["name", "quantity", "unit_price", "amount"]
    headers = ["Item", "Qty", "Unit Price", "Amount"] if english else ["品名", "数量", "单价", "行金额"]
    if swap:
        for seq in (order, headers):
            seq[2], seq[3] = seq[3], seq[2]
    rows = []
    for i, name in enumerate(["Keyboard", "Mouse", "Cable"] if english else ["键盘", "鼠标", "数据线"]):
        unit = Decimal(2000 + i * 1050 + seed * 5) / 100
        qty = i + 2
        rows.append(dict(name=name, quantity=str(qty), unit_price=f"{unit:.2f}", amount=f"{unit * qty:.2f}"))
    if duplicate:
        rows.append(rows[0].copy())
    subtotal = sum((Decimal(row["amount"]) for row in rows), Decimal(0))
    tax = (subtotal * Decimal("0.06")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    fields = {
        "merchant": "Sample Devices" if english else "示例电子商行",
        "receipt_no": f"CG-{seed + 30001}",
        "address": "10 Oak Road Suite 380" if english else "示例路十八号三楼",
        "subtotal": str(subtotal),
        "tax_rate": None if missing_rate else "6%",
        "tax_amount": str(tax),
        "total": str(subtotal if conflict else subtotal + tax),
    }
    labels = (
        ["Merchant", "Receipt No", "Address", "Subtotal", "Tax Rate", "Tax", "Total"]
        if english
        else ["商户", "收据编号", "地址", "小计", "税率", "税额", "含税合计"]
    )
    data = io.BytesIO()
    canvas_ = canvas.Canvas(data, pagesize=A4, invariant=1)
    pg = _Page(canvas_, 0)
    pg.text(50, 36, "Purchase receipt" if english else "设备采购收据", 19)

    def value(i: int, y: float) -> None:
        val = list(fields.values())[i]
        if val is not None:
            pg.text(50, y, labels[i] + (": " if english else "：") + val, 14)

    for i in range(3):
        value(i, 86 + 33 * i)
    xs = [50, 225, 307, 424, 545]
    base = 212
    matrix = [headers] + [[row[k] for k in order] for row in rows]
    for j, line in enumerate(matrix):
        y = base + 36 * j
        pg.hline(y, xs[0], xs[-1])
        for i, text in enumerate(line):
            pg.text(xs[i] + 9, y + 9, text, 13, xs[i + 1] - xs[i] - 16)
    bottom = base + 36 * len(matrix)
    pg.hline(bottom, xs[0], xs[-1])
    for x in xs:
        pg.vline(x, base, bottom)
    for i in range(3, 7):
        value(i, bottom + 36 + (i - 3) * 36)
    canvas_.showPage()
    canvas_.save()
    return SynthDoc(
        data.getvalue(),
        dict(fields=fields, line_items=rows, conflict=conflict, lines=pg.lines, split="development"),
    )
