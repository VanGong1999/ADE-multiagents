"""Score a mixed development batch by source digest, including routing and field evidence."""

import argparse
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import check_inputs
else:
    from .check_invoice_batch import check_inputs


def samples(root: Path, seed: int, *, repeat_items: bool = False) -> dict[str, dict[str, str]]:
    truth = {}
    for i in range(4):
        for kind, sample in (
            ("contract", generate(seed + i)),
            ("invoice", generate_invoice(seed + i, rows=i + 1)),
            ("receipt", purchase_receipt(seed + i, english=i % 2 == 1, swap=i >= 2, duplicate=repeat_items)),
        ):
            name = f"{kind}-{i}.pdf"
            (root / name).write_bytes(sample.pdf)
            fields = dict(sample.ground_truth["fields"])
            if kind == "contract":
                fields.pop("item")
                fields["amount"] = fields["amount"].replace(",", "")
                fields["sign_date"] = fields.pop("date")
            for j, row in enumerate(sample.ground_truth.get("line_items", [])):
                for key in ("name", "amount", "quantity", "unit_price"):
                    if key == "unit_price" and kind == "invoice":
                        continue
                    fields[f"line_items[{j}].{key}"] = row[key]
            if kind == "receipt":
                columns = {"name": 0, "quantity": 1, "unit_price": 2, "amount": 3}
                if i >= 2:
                    columns.update(amount=2, unit_price=3)
                tables = [
                    {
                        "page_index": 0,
                        "field_columns": columns,
                        "item_rows": [
                            {"row": j + 1, "item": j} for j in range(len(sample.ground_truth["line_items"]))
                        ],
                    }
                ]
            elif kind == "invoice":
                tables = sample.ground_truth["tables"]
            else:
                tables = []
            (root / name).with_suffix(".rows.json").write_text(json.dumps(tables))
            truth[name] = fields
    return truth


def mixed_scans(
    root: Path, seed: int, *, repeat_items: bool = False, low_dpi: bool = False
) -> dict[str, dict[str, str]]:
    """Keep truth linked to each original as resolution, compression and file type vary."""
    from PIL import Image

    from omniocr.intake.sandbox import run_worker

    originals = samples(root, seed, repeat_items=repeat_items)
    result = {}
    formats = {
        "contract": ("jpg", "pdf", "tiff", "png"),
        "invoice": ("tiff", "jpg", "jpg", "jpg"),
        "receipt": ("png", "png", "pdf", "jpg"),
    }
    resolutions = (120, 130, 140, 150) if low_dpi else (150, 180, 240, 200)
    for name, truth in originals.items():
        pdf = root / name
        kind, index = pdf.stem.split("-")
        ext = formats[kind][int(index)]
        dpi = resolutions[int(index)]
        target = pdf.with_suffix("." + ext)
        if ext != "pdf":
            png = pdf.with_suffix(".png")
            run_worker(
                [
                    "render",
                    str(pdf.resolve()),
                    "application/pdf",
                    "0",
                    str(dpi),
                    "25000000",
                    str(png.resolve()),
                ]
            )
            if ext != "png":
                with Image.open(png) as image:
                    image.convert("RGB").save(target, dpi=(dpi, dpi), quality=75)
        result[target.name] = truth
    return result


def routes(truth: dict[str, dict[str, str]]) -> dict[str, str]:
    labels = {"contract": "purchase_contract", "invoice": "vat_invoice", "receipt": "purchase_receipt"}
    return {name: labels[name.split("-")[0]] for name in truth}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E01", "E04", "E09"), default="E04")
    parser.add_argument("--seed", type=int, default=21900)
    parser.add_argument(
        "--repeat-items", action="store_true", help="Repeat the first receipt item in a separate final row"
    )
    scans = parser.add_mutually_exclusive_group()
    scans.add_argument(
        "--low-dpi", action="store_true", help="Mix PDFs with 120–150 DPI scans and 75-quality JPEG"
    )
    scans.add_argument("--mixed-scans", action="store_true", help="Mix PDF, TIFF, PNG and 75-quality JPEG")
    parser.add_argument("--cross-check", choices=("E01", "E04", "E09"), help="Second local OCR in audit mode")
    args = parser.parse_args()
    if args.engine == args.cross_check:
        parser.error("choose two different OCR engines")
    with tempfile.TemporaryDirectory(prefix="mixed-score-") as tmp:
        root = Path(tmp)
        if args.mixed_scans or args.low_dpi:
            expected = mixed_scans(root, args.seed, repeat_items=args.repeat_items, low_dpi=args.low_dpi)
        else:
            expected = samples(root, args.seed, repeat_items=args.repeat_items)
        results = check_inputs(
            args.cli,
            args.engine,
            root,
            root,
            expected,
            routes=routes(expected),
            check_cells=True,
            cross_check=args.cross_check,
        )
    print(json.dumps(results, indent=2, sort_keys=True))
    if any(
        not v["route_correct"] or v["unmatched"] or v["extra"] or v["total_mismatch"]
        for v in results.values()
    ):
        raise SystemExit(1)
