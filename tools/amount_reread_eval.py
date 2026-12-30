"""Offline diagnostic: single-line E09 reads on source-located totals of synthetic development invoices."""

from __future__ import annotations

import argparse
import json
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from omniocr.data_factory.dataset import Sample, build, load, validate
from omniocr.engines.base import PageInput
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.extraction.grounding import fold_brackets
from omniocr.extraction.normalize import normalize
from omniocr.intake.sandbox import run_worker
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import TEMPLATES
from phase5_eval import run_condition

TOTAL = compile_schema(TEMPLATES["vat_invoice"]).by_path()["total"]


def read_line(
    pdf: Path, sample: Sample, page: dict[str, Any], line: dict[str, Any], scale: int, png: Path
) -> tuple[str | None, bool]:
    xs, ys = zip(*line["polygon"], strict=True)
    dpi = page["render_dpi"]
    box = [
        max(0, min(xs) - 6),
        max(0, min(ys) - 4),
        min(page["width_px"], max(xs) + 6),
        min(page["height_px"], max(ys) + 4),
    ]
    target = min(600, dpi * scale)
    rendered = run_worker(
        ["roi", str(pdf), str(page["page_index"]), str(dpi), str(target), *map(str, box), "1000000", str(png)]
    )
    image = PageInput(
        png,
        rendered["width_px"],
        rendered["height_px"],
        target,
        page["page_index"],
        sample.sha256,
        "chi_sim",
        layout="line",
    )
    result = TesseractCliProvider().recognize(image, timeout_s=10)
    lines = [item.text for item in result.observations if item.granularity == "line"]
    if len(lines) != 1:
        return None, False
    label, sep, amount = "".join(lines[0].split()).replace("：", ":").rpartition(":")
    owned = bool(sep) and fold_brackets(label) in {fold_brackets(s) for s in TOTAL.semantics.labels}
    return normalize(amount, TOTAL).value if sep else None, owned


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="omniocr-amount-roi-") as tmp:
        root = Path(tmp)
        ds = build(root / "dataset", "smoke", "1.0.0", profile="smoke", seed=42).path
        if not validate(ds)["valid"]:
            raise ValueError("invalid frozen dataset")
        header, samples = load(ds)
        dev = [s for s in samples if s.split == "dev" and s.doc_type == "vat_invoice" and s.dpi is None]

        def inspect(s: Sample, gt: dict[str, Any], bundle: dict[str, Any] | None) -> None:
            field: dict[str, Any] = next(
                (f for f in (bundle or {}).get("fields", []) if f["path"] == "total"), {}
            )
            expected = Decimal(gt["fields"]["total"])
            raw_value = field.get("normalized")
            row: dict[str, Any] = {
                "sample_id": s.sample_id,
                "source_group": s.source_group,
                "original_correct": raw_value is not None and Decimal(raw_value) == expected,
                "unparseable": "NUMBER_UNPARSEABLE" in field.get("reasons", []),
                "reads": {},
            }
            rows.append(row)
            if not bundle or not field.get("evidence"):
                return
            ev = field["evidence"][0]
            page = next(p for p in bundle["document"]["pages"] if p["page_index"] == ev["page_index"])
            line = next(
                (
                    a
                    for a in page["atoms"]
                    if a["kind"] == "line"
                    and a["polygon"]
                    and a["text_span"]
                    and a["text_span"][0] <= ev["text_span"][0] <= ev["text_span"][1] <= a["text_span"][1]
                ),
                None,
            )
            if not line:
                return
            for scale in (1, 2):
                value, label = read_line(ds / s.input_ref, s, page, line, scale, root / "line.png")
                row["reads"][str(scale)] = {
                    "number_correct": value is not None and Decimal(value) == expected,
                    "label_matches": label,
                }

        run_condition("tesseract_chinese", dev, ds, root / "jobs", inspect)
    report = {
        "scope": "offline_real; synthetic development PDFs only",
        "engine": "E09, chi_sim, line layout",
        "dataset": header["manifest_sha256"],
        "documents": len(rows),
        "rows": rows,
    }
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
