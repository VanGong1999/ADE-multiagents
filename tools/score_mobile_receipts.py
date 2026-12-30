"""Score a CLI batch of the repository's eight fixed receipt PDFs, independently by source."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from omniocr.data_factory.receipt import purchase_receipt

ROOT = Path(__file__).resolve().parents[1]


def score(summary: Path) -> dict[str, Any]:
    files = json.loads(summary.read_text())["files"]
    reference = json.loads((ROOT / "docs/audit/evidence/phase-39/paired.json").read_text())
    cases = {r["source"]: r for r in reference["records"] if r["route"] == "auto"}
    if len(files) != len(cases) or len(cases) != 8:
        raise ValueError("Expected eight receipt sources")
    metrics: Counter[str] = Counter()
    records = []
    for item in files:
        if item["status"] != "succeeded":
            raise ValueError("Incomplete job")
        bundle = json.loads(Path(item["outputs"][0]).read_text())
        doc = bundle["document"]
        case = cases.pop(doc["source_sha256"])
        variant = case["variant"]
        seed = case["seed"]
        original = ROOT / f"web/src/assets/eval/receipt-{seed}.pdf"
        if hashlib.sha256(original.read_bytes()).hexdigest() != doc["source_sha256"]:
            raise ValueError("Source changed")
        expected = purchase_receipt(seed, **variant).ground_truth
        fields = {f["name"]: f for f in bundle["fields"]}
        labels = dict(expected["fields"])
        names = ["name", "quantity", "unit_price", "amount"]
        if variant.get("swap"):
            names[2], names[3] = names[3], names[2]
        stream = doc["text"].splitlines()
        start = min(
            stream.index(x)
            for x in (
                ["Item", "Qty", "Unit Price", "Amount"]
                if variant.get("english")
                else ["品名", "数量", "单价", "行金额"]
            )
        )
        local: Counter[str] = Counter()
        for i, row in enumerate(expected["line_items"]):
            local["rows"] += 1
            local["ordered_rows"] += int(
                stream[start + 4 * (i + 1) : start + 4 * (i + 2)] == [row[key] for key in names]
            )
            labels.update({f"line_items[{i}].{key}": value for key, value in row.items()})
        for key, value in labels.items():
            field = fields.get(key, {})
            if value is None:
                local["empty"] += 1
                local["false_fills"] += int(field.get("raw") is not None)
                continue
            local["expected"] += 1
            if field.get("raw") == value:
                local["exact"] += 1
                local["located"] += int(
                    any(
                        e["polygon"] and e["text_span"] and doc["text"][slice(*e["text_span"])] == value
                        for e in field.get("evidence", [])
                    )
                )
        local["unexpected_fields"] += len(set(fields) - set(labels))
        if variant.get("conflict"):
            local["conflicts"] += 1
            local["held"] += int(
                "DERIVATION_MISMATCH" in fields["total"]["reasons"] and fields["total"]["normalized"] is None
            )
        metrics.update(local)
        records.append({"seed": seed, "source": doc["source_sha256"], **local})
    return {"metrics": dict(metrics), "files": sorted(records, key=lambda r: r["seed"])}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    print(json.dumps(score(parser.parse_args().summary), indent=2))
