"""Check dual OCR on generated JPEG invoice rows with independently located quantities."""

import argparse
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image

from omniocr.data_factory.invoice import generate_invoice
from omniocr.intake.sandbox import run_worker

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import check_inputs
else:
    from .check_invoice_batch import check_inputs


def jpeg_rows(root: Path) -> dict[str, dict[str, str]]:
    """Render the five development fixtures, retaining the printed table positions as truth."""
    expected = {}
    for seed, count in [(24703, 4), (24800, 1), (24801, 2), (24802, 3), (24803, 4)]:
        sample = generate_invoice(seed, rows=count)
        pdf = root / f"invoice-{seed}.pdf"
        pdf.write_bytes(sample.pdf)
        png = pdf.with_suffix(".png")
        jpg = pdf.with_suffix(".jpg")
        run_worker(
            ["render", str(pdf.resolve()), "application/pdf", "0", "200", "25000000", str(png.resolve())]
        )
        with Image.open(png) as image:
            image.convert("RGB").save(jpg, dpi=(200, 200), quality=92)
        truth = sample.ground_truth
        if len(truth["tables"]) != 1 or len(truth["tables"][0]["item_rows"]) != count:
            raise ValueError("unexpected source table layout")
        pdf.with_suffix(".rows.json").write_text(json.dumps(truth["tables"]))
        fields = dict(truth["fields"])
        for index, item in enumerate(truth["line_items"]):
            for key in ("name", "quantity", "amount"):
                fields[f"line_items[{index}].{key}"] = item[key]
        expected[jpg.name] = fields
    return expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="jpeg-rows-") as folder:
        root = Path(folder)
        reports = check_inputs(
            args.cli, "E04", root, root, jpeg_rows(root), long_tables=True, cross_check="E09"
        )
    print(json.dumps(reports, indent=2, sort_keys=True))
    if any(r["unmatched"] or r["misplaced"] or r["extra"] or r["total_mismatch"] for r in reports.values()):
        raise SystemExit(1)
