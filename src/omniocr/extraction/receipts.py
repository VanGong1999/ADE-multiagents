"""Purchase receipt v1. Check printed amounts, never invent an absent amount from arithmetic."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any

from omniocr.extraction.grounding import GroundingContext
from omniocr.extraction.normalize import currency_conflict, nfkc, split_currency

HOLD = "RECEIPT_HOLD"
_ADJUSTMENT = re.compile(
    r"折扣|优惠|折让|运费|附加费|服务费|抹零|退款|返现|含税单价|"
    r"discount|shipping|service fee|tip\b|refund|tax included|surcharge",
    re.I,
)
_RATE = re.compile(r"([0-9]{1,3}(?:\.[0-9]{1,4})?)\s*%")
_CENT = Decimal("0.01")
Field = dict[str, Any]


def _hold(field: Field, reason: str) -> None:
    if not field.get("evidence"):
        return
    field.update(
        normalized=None, disposition="needs_review", reasons=sorted({*field["reasons"], reason, HOLD})
    )


def _complete(ctx: GroundingContext, f: Field) -> bool:
    """Citing only the first part of a value (e.g. an address without its suite) is unsafe."""
    if not (f.get("provenance") or {}).get("label"):
        return False
    for ev in f["evidence"]:
        line = ctx.atoms[ev["atom_id"]]
        if line.kind == "word" and line.parent_id:
            line = ctx.atoms[line.parent_id]
        if not line.text_span or not ev.get("text_span"):
            return False
        start, end = (i - line.text_span[0] for i in ev["text_span"])
        label = ctx.labels.nearest_before(line.text, start)
        before = line.text[label[1] + len(label[0]) if label else 0 : start].strip(" \t:：")
        tail = line.text[end:].strip()
        if before and not (f.get("unit") == "CNY" and before in {"¥", "￥", "人民币", "CNY"}):
            return False
        if tail and not any(
            tail.startswith(lab) and ctx.labels.standalone(tail, lab, 0) for lab in ctx.labels.ordered
        ):
            return False
    return True


def check_receipt(ctx: GroundingContext, fields: list[Field]) -> None:
    by = {f["path"]: f for f in fields}
    if not {"subtotal", "total", "tax_amount", "tax_rate"} <= by.keys():
        return
    values: dict[str, Decimal] = {}
    adjustment = any(_ADJUSTMENT.search(a.text) for a in ctx.atoms.values() if a.is_text_unit)
    rows: dict[str, set[str]] = {}
    for key, f in by.items():
        if key.startswith("line_items["):
            rows.setdefault(key.rsplit(".", 1)[0], set()).update((f.get("item") or {}).get("rows", []))
        if not f["evidence"]:
            continue
        if not _complete(ctx, f) or any(
            r not in {"CRITICAL_FIELD_REQUIRES_REVIEW", "DUPLICATE_BUSINESS_KEY"} for r in f["reasons"]
        ):
            _hold(f, "RECEIPT_SOURCE_UNCERTAIN")
            continue
        value = f["normalized"]
        if key == "tax_rate":
            rate = _RATE.fullmatch(nfkc(value or ""))
            if not rate or Decimal(rate[1]) > 100:
                _hold(f, "RECEIPT_RATE_INVALID")
            else:
                values[key] = Decimal(rate[1]) / 100
        elif f["type"] == "number":
            if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,4})?", value or ""):
                _hold(f, "RECEIPT_NUMBER_INVALID")
            else:
                values[key] = Decimal(value)

    # CNY is the template's expected currency. A number alone (or a yen
    # sign shared with JPY) does not establish the currency of a reading.
    for f in fields:
        if f.get("unit") != "CNY":
            continue
        _, markers = split_currency(f.get("raw") or "")
        if currency_conflict(markers, "CNY") or not any(
            m.upper() in {"人民币", "元", "CNY", "RMB"} for m in markers
        ):
            f["unit"] = None
            if f["path"] == "total" and f["evidence"]:
                f["reasons"] = sorted({*f["reasons"], "RECEIPT_CURRENCY_UNVERIFIED"})

    def compare(target: str, kind: str, inputs: list[str]) -> bool:
        field = by.get(target)
        if not field or not field["evidence"]:
            return False
        if any(k not in values for k in inputs):
            _hold(field, "RECEIPT_INPUT_MISSING")
            return False
        with localcontext() as context:
            context.prec = 42
            nums = [values[k] for k in inputs]
            total = sum(nums, Decimal(0)) if kind == "sum" else nums[0] * nums[1]
            expected = total.quantize(_CENT, rounding=ROUND_HALF_UP)
        field["derivation"] = {"kind": kind, "inputs": inputs, "computed": format(expected, "f")}
        if values.get(target) != expected:
            _hold(field, "DERIVATION_MISMATCH")
            return False
        return True

    if adjustment:
        for key in ("subtotal", "tax_amount", "total"):
            _hold(by[key], "RECEIPT_ADJUSTMENT")
        return
    valid_rows = True
    amounts = []
    for prefix, source_rows in rows.items():
        target = prefix + ".amount"
        amounts.append(target)
        if len(source_rows) != 1 or not by.get(prefix + ".name", {}).get("normalized"):
            for suffix in ("quantity", "unit_price", "amount"):
                if row_field := by.get(prefix + "." + suffix):
                    _hold(row_field, "RECEIPT_ROW_UNCERTAIN")
            valid_rows = False
        elif not compare(target, "product", [prefix + ".quantity", prefix + ".unit_price"]):
            valid_rows = False
    if not amounts or not valid_rows:
        _hold(by["subtotal"], "RECEIPT_ROW_UNCERTAIN")
    else:
        compare("subtotal", "sum", amounts)
    if "tax_rate" in values:
        if not compare("tax_amount", "percent", ["subtotal", "tax_rate"]):
            _hold(by["tax_rate"], "RECEIPT_RATE_CONFLICT")
    elif by["tax_rate"]["disposition"] != "missing":
        _hold(by["tax_amount"], "RECEIPT_RATE_INVALID")
    compare("total", "sum", ["subtotal", "tax_amount"])
    if any(HOLD in by[k]["reasons"] for k in ("subtotal", "tax_amount")):
        _hold(by["total"], "RECEIPT_INPUT_MISSING")
