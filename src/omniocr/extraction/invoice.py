"""Cross-check printed VAT net totals against a single explicit, complete pre-tax column."""

import re
from typing import Any

from omniocr.extraction.grounding import GroundingContext
from omniocr.extraction.long_tables import TableIndex

MISMATCH = "INVOICE_NET_MISMATCH"
INCOMPLETE = "INVOICE_ROWS_INCOMPLETE"
INVOICE_ALERTS = frozenset({MISMATCH, INCOMPLETE})
Field = dict[str, Any]


def _cents(value: str | None) -> int | None:
    if not value or not re.fullmatch(r"[0-9]{1,15}(?:\.[0-9]{1,2})?", value):
        return None
    whole, _, fraction = value.partition(".")
    return int(whole) * 100 + int(fraction.ljust(2, "0"))


def check_invoice(ctx: GroundingContext, tables: TableIndex, fields: list[Field]) -> None:
    by = {f["path"]: f for f in fields}
    net = by.get("amount_ex_tax")
    if not net or not net["evidence"] or net.get("unit") != "CNY" or net.get("derivation"):
        return
    printed = _cents(net.get("normalized"))
    if printed is None or net["reasons"] or (net.get("provenance") or {}).get("label") != "合计金额":
        return
    columns: dict[str, int] = {}
    for tid, model in tables.models.items():
        for col, path in model.columns.items():
            if path in (("金额", "不含税"), ("不含税金额",)) and model.units.get(col) == "元":
                if tid in columns:
                    return
                columns[tid] = col
    if not columns:
        return

    def warn(code: str) -> None:
        for target in (net, by.get("total")):
            if target and target.get("evidence"):
                target.update(disposition="needs_review", reasons=sorted({code, *target["reasons"]}))

    detail = [t for t in tables.tables if any(tid in columns for tid in t.segments)]
    if len(detail) != 1 or set(detail[0].segments) != set(columns) or not detail[0].rows:
        warn(INCOMPLETE)
        return
    for tid in columns:
        attrs = ctx.atoms[tid].attributes
        if tables.models[tid].problems or attrs.get("irregular") or attrs.get("grid_agreement") is False:
            warn(INCOMPLETE)
            return
    amounts = [f for f in fields if f["schema_path"] == "line_items[].amount"]
    if len(amounts) != len(detail[0].rows):
        warn(INCOMPLETE)
        return
    total = 0
    inputs = []
    for row in detail[0].rows:
        key = f"line_items[{row.ordinal}].amount"
        field = by.get(key)
        if (
            not field
            or row.broken_from_previous
            or len(field["evidence"]) != 1
            or set(field["reasons"]) - {"DUPLICATE_BUSINESS_KEY"}
        ):
            warn(INCOMPLETE)
            return
        ref = field["evidence"][0]
        atom = ctx.atoms[ref["atom_id"]]
        for _ in range(2):
            if atom.kind == "cell" or not atom.parent_id:
                break
            atom = ctx.atoms[atom.parent_id]
        cell = tables.models[row.table_id].cells.get(atom.atom_id)
        cents = _cents(field["normalized"])
        if (
            not cell
            or cell.col != columns[row.table_id]
            or cell.row != row.row
            or cell.row_span != 1
            or cell.col_span != 1
            or not ref.get("polygon")
            or atom.attributes.get("content") in ("unread", "conflict")
            or cell.text.strip() != field["raw"]
            or cents is None
        ):
            warn(INCOMPLETE)
            return
        total += cents
        inputs.append(key)
    net["derivation"] = {"kind": "sum", "inputs": inputs, "computed": f"{total // 100}.{total % 100:02d}"}
    if total != printed:
        warn(MISMATCH)
