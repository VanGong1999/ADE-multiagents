"""Measure agreement versus known field values for the three bundled synthetic PDFs.

Run as python -m tools.score_ocr_pair ROOT. ROOT/{E04,E01}/out must contain
the unmodified output directories from separate offline CLI runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from omniocr.data_factory.receipt import purchase_receipt
from omniocr.domain.transcript import transcript_atoms
from omniocr.operations.crosscheck import crosscheck

ROOT = Path(__file__).resolve().parents[1]


def reference() -> dict[str, dict[str, str]]:
    # Synthetic p3 and p4 transcripts in docs/audit/evidence/phase-38/paired.json.
    contract = dict(
        contract_no="HT-2023-3642",
        party_a="Acme Analytics Ltd.",
        party_b="Acme Analytics Ltd.",
        amount="939303.51",
        sign_date="2024-05-27",
        signer="张伟",
    )
    invoice = dict(
        invoice_code="092159946061",
        invoice_no="31463883",
        issue_date="2021-12-01",
        buyer_name="Blue River Trading Co.",
        seller_name="南山物流集团",
        amount_ex_tax="8980.04",
        tax_rate="13%",
        tax_amount="1167.41",
        total="10147.45",
    )
    for i, (qty, total) in enumerate([("28", "4874.76"), ("16", "4105.28")]):
        invoice.update(
            {
                f"line_items[{i}].name": "数据标注",
                f"line_items[{i}].quantity": qty,
                f"line_items[{i}].amount": total,
            }
        )
    truth = purchase_receipt(0).ground_truth
    receipt = dict(truth["fields"])
    for i, row in enumerate(truth["line_items"]):
        receipt.update({f"line_items[{i}].{k}": v for k, v in row.items()})
    return {"p3.pdf": contract, "receipt-0.pdf": receipt, "p4.pdf": invoice}


def compare_fields(expected: dict[str, str], first: dict[str, Any], second: dict[str, Any]) -> dict[str, int]:
    result = Counter(fields=len(expected))

    def values(bundle: dict[str, Any], engine: str) -> dict[str, str | None]:
        fields = bundle["fields"]
        actual = {v["name"]: v for v in fields}
        if len(actual) != len(fields):
            raise ValueError("duplicate field")
        result[engine + "_extra"] = len(actual.keys() - expected.keys())
        out = {}
        text = bundle["document"]["text"]
        for key, value in expected.items():
            f = actual.get(key, {})
            prediction = f.get("normalized")
            out[key] = prediction
            matched = prediction == value
            located = bool(f.get("raw")) and any(
                ev.get("polygon") and ev.get("text_span") and text[slice(*ev["text_span"])] == f["raw"]
                for ev in f.get("evidence", [])
            )
            result[engine + "_matched"] += int(matched)
            result[engine + "_matched_with_source"] += int(matched and located)
            result[engine + "_missing"] += int(prediction is None)
            result[engine + "_wrong_accept"] += int(f.get("disposition") == "accepted" and not matched)
        return out

    a, b = values(first, "E04"), values(second, "E01")
    for key, value in expected.items():
        if a[key] is None or b[key] is None:
            result["both_missing" if a[key] is b[key] else "one_missing"] += 1
        elif a[key] != b[key]:
            result["disagree"] += 1
        else:
            result["agree_correct" if a[key] == value else "agree_wrong"] += 1
    return dict(result)


# p4 reference transcript from Phase 38, grid from data_factory.invoice._header.
# Keep this independent from either reader, including the per-item tax amounts.
INVOICE_GRID = {
    (0, 0, 2, 1): "序号",
    (0, 1, 2, 1): "货物或应税劳务、服务名称",
    (0, 2, 2, 1): "数量",
    (0, 3, 1, 2): "金额（元）",
    (1, 3, 1, 1): "不含税",
    (1, 4, 1, 1): "税额",
    **{
        (row, col, 1, 1): value
        for row, values in enumerate(
            [
                ("1", "数据标注", "28", "4,874.76", "633.72"),
                ("2", "数据标注", "16", "4,105.28", "533.69"),
            ],
            start=2,
        )
        for col, value in enumerate(values)
    },
}


def invoice_grid_score(doc: dict[str, Any]) -> dict[str, int]:
    """Count a value only at its annotated address, with the correct spans and one table."""
    [page] = doc["pages"]
    atoms = transcript_atoms(page["atoms"])
    tables = [a["atom_id"] for a in atoms if a["kind"] == "table"]
    cells = [a for a in atoms if a["kind"] == "cell"]
    result = dict(
        expected=len(INVOICE_GRID),
        observed=len(cells),
        tables=len(tables),
        placed=0,
        verbatim=0,
        normalized=0,
        complete_items=0,
    )
    if len(tables) != 1 or page["page_index"] != 0 or page["outcome"] != "ok":
        return result
    groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for cell in cells:
        attrs = cell["attributes"]
        if cell["parent_id"] == tables[0]:
            groups.setdefault((attrs["row"], attrs["col"]), []).append(cell)
    matched: Counter[int] = Counter()
    for (row, col, rs, cs), expected in INVOICE_GRID.items():
        group = groups.get((row, col), [])
        if len(group) != 1:
            continue
        cell = group[0]
        attr = cell["attributes"]
        if (attr.get("row_span"), attr.get("col_span")) != (rs, cs):
            continue
        result["placed"] += 1
        if attr.get("content") != "text":
            continue
        actual = cell["text"]
        result["verbatim"] += int(actual == expected)
        if unicodedata.normalize("NFKC", actual) == unicodedata.normalize("NFKC", expected):
            result["normalized"] += 1
            matched[row] += 1
    result["complete_items"] = sum(matched[r] == 5 for r in (2, 3))
    return result


def measure(root: Path) -> dict[str, Any]:
    samples = reference()
    ids = {
        hashlib.sha256((ROOT / "web/src/assets/eval" / name).read_bytes()).hexdigest(): name
        for name in samples
    }
    grouped: dict[str, dict[str, Any]] = {}
    for engine in ("E04", "E01"):
        for path in (root / engine / "out").glob("*/result.json"):
            bundle = json.loads(path.read_bytes())
            doc = bundle["document"]
            name = ids.get(doc["source_sha256"])
            if (
                not name
                or engine in grouped.setdefault(name, {})
                or {c["engine_id"] for c in doc["candidates"]} != {engine}
            ):
                raise ValueError("unrecognized, duplicated or mixed source")
            grouped[name][engine] = bundle
    rows = {}
    totals: Counter[str] = Counter()
    for name, expected in samples.items():
        a, b = grouped[name]["E04"], grouped[name]["E01"]
        left, right = a["document"], b["document"]
        for x, y in zip(left["pages"], right["pages"], strict=True):
            if (
                not x.get("render_sha256")
                or x["render_sha256"] != y["render_sha256"]
                or x["page_index"] != y["page_index"]
            ):
                raise ValueError("different page rendering")
        counts = compare_fields(expected, a, b)
        totals.update(counts)
        review = crosscheck(left, right)
        row: dict[str, Any] = {
            "field_counts": counts,
            "pages": review["counts"],
            "number_diffs_shown": sum(len(p.get("number_diffs", [])) for p in review["pages"]),
        }
        if "table_counts" in review:
            row["table_agreement"] = review["table_counts"]
        if name == "p4.pdf":
            row["grid"] = {"E04": invoice_grid_score(left), "E01": invoice_grid_score(right)}
        rows[name] = row
    return {"scope": "synthetic_development", "by_file": rows, "total": dict(totals)}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(measure(cli.parse_args().root), indent=2, sort_keys=True))
