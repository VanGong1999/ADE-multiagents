"""Batch test of VAT invoices bearing a different invoice number twice."""

import argparse
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omniocr.data_factory.invoice import generate_invoice

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import check_inputs
else:
    from .check_invoice_batch import check_inputs

CASES = (
    "原发票号码：87654321",
    "对应蓝字发票号码：87654321",
    "作废发票号码：87654321",
    "发票号码：87654321（作废联）",
)


def evaluate(cli: str, engine: str, root: Path) -> dict[str, Any]:
    expected = {}
    for i, line in enumerate(CASES):
        sample = generate_invoice(21400 + i, rows=i + 1, reference_line=line)
        sample_name = f"case-{i}.pdf"
        (root / sample_name).write_bytes(sample.pdf)
        fields = dict(sample.ground_truth["fields"])
        for index, row in enumerate(sample.ground_truth["line_items"]):
            for key in ("name", "quantity", "amount"):
                fields[f"line_items[{index}].{key}"] = row[key]
        expected[sample_name] = fields
    scores = check_inputs(cli, engine, root, root, expected)
    checked = set()
    for path in (root / "out").glob("*/result.json"):
        bundle = json.loads(path.read_text())
        row = next(f for f in bundle["fields"] if f["name"] == "invoice_no")
        name = next((n for n, fields in expected.items() if fields["invoice_no"] == row["normalized"]), None)
        if not name or name in checked or "invoice_no" in scores[name]["unmatched"]:
            raise ValueError("missing, incorrect or ungrounded invoice number")
        checked.add(name)
        refs = {
            a["atom_id"] for a in row["alternatives"] if "87654321" in a["raw"] and a["citation"]["polygon"]
        }
        scores[name]["reference_locations"] = len(refs)
        if (
            len(refs) != 2
            or row["disposition"] != "needs_review"
            or not {"INVOICE_REFERENCE", "FIELD_CONFLICT"} <= set(row["reasons"])
        ):
            raise ValueError(f"{name} lost reference evidence or the review hold")
    if checked != set(expected):
        raise ValueError("missing batch output")
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E01", "E04", "E09"), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="invoice-references-") as folder:
        report = evaluate(args.cli, args.engine, Path(folder))
    print(json.dumps(report, indent=2))
    if any(r["unmatched"] or r["extra"] for r in report.values()):
        raise SystemExit(1)
