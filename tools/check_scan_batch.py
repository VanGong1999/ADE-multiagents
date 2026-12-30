"""Local scan checks. Run with python -m tools.check_scan_batch from the repository root."""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageFilter

from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate

if TYPE_CHECKING or not __package__:
    from check_invoice_batch import score
    from evaluate_deskew import sample as tilted
    from evaluate_page_turns import sample as turned
else:
    from .check_invoice_batch import score
    from .evaluate_deskew import sample as tilted
    from .evaluate_page_turns import sample as turned

CASES = {
    "receipt-90.png": 90,
    "contract-180.jpg": 180,
    "invoice-270.pdf": 270,
    "invoice-tilt.png": 4.5,
    "receipt-tilt.jpg": -3.5,
    "receipt-soft.png": 0,
}


def generate_files(root: Path) -> dict[str, dict[str, str]]:
    docs = [
        purchase_receipt(0),
        generate(841),
        generate_invoice(823, rows=2),
        generate_invoice(821, rows=2),
        purchase_receipt(1),
        purchase_receipt(0),
    ]
    expected = {}
    for (name, angle), doc in zip(CASES.items(), docs, strict=True):
        ext = Path(name).suffix[1:].replace("jpg", "jpeg")
        data = turned(doc.pdf, ext, int(angle)) if abs(angle) >= 90 else tilted(doc.pdf, ext, angle)
        if not angle:
            with Image.open(io.BytesIO(data)) as image:
                buffer = io.BytesIO()
                image.filter(ImageFilter.GaussianBlur(1.3)).save(buffer, format="PNG")
                data = buffer.getvalue()
        (root / name).write_bytes(data)
        fields = dict(doc.ground_truth["fields"])
        if "contract_no" in fields:
            fields["sign_date"] = fields.pop("date")
            del fields["item"]  # not part of this extraction template
            fields["amount"] = fields["amount"].replace(",", "")
        for i, row in enumerate(doc.ground_truth.get("line_items", [])):
            fields.update({f"line_items[{i}].{k}": v for k, v in row.items() if k != "tax"})
        expected[name] = fields
    return expected


def run(cli: str, engine: str, root: Path, opts: list[str]) -> dict[str, Any]:
    expected = generate_files(root)
    return check_inputs(cli, engine, root, root, expected, opts)


def check_inputs(
    cli: str, engine: str, root: Path, source: Path, truth: dict[str, dict[str, str]], opts: list[str]
) -> dict[str, Any]:
    expected = dict(truth)
    cmd = [
        cli,
        "parse",
        "--profile",
        "cpu",
        "--engine",
        engine,
        "--native-text",
        "off",
        "--dpi",
        "200",
        "--auto-template",
        "--var",
        str(root / "work"),
        "--out",
        str(root / "out"),
        *opts,
        *(str(source / name) for name in sorted(expected)),
    ]
    jobs = json.loads(subprocess.run(cmd, capture_output=True, timeout=900, check=True).stdout)["files"]
    report = {}
    for job in jobs:
        name = job["filename"]
        path, archive = job["outputs"]
        bundle = json.loads(Path(path).read_text())
        if job["scope"] != "offline_real" or {c["engine_id"] for c in bundle["document"]["candidates"]} != {
            engine
        }:
            raise ValueError(f"unexpected OCR provider for {name}")
        subprocess.run([cli, "verify-export", archive], capture_output=True, timeout=45, check=True)
        result = score(bundle, expected.pop(name))
        page = bundle["document"]["pages"][0]
        deskew = page.get("deskew") or {}
        turn = page.get("applied_turn") or 0
        tilt = deskew.get("angle_ccw") or 0
        if opts:
            angle = CASES[name]
            if (
                turn != (-angle % 360 if abs(angle) >= 90 else 0)
                or abs(tilt + (angle if abs(angle) < 90 else 0)) > 0.5
            ):
                raise ValueError(f"unexpected correction for {name}")
            if not page.get("orientation") or not deskew:
                raise ValueError(f"missing scan report for {name}")
            if tilt and not deskew.get("original_artifact_id"):
                raise ValueError(f"missing original for {name}")
        result.update(
            orientation=turn,
            angle=tilt,
            reason=(page.get("orientation") or {}).get("reason"),
            deskew=deskew.get("reason"),
            recovery=(deskew.get("recovery") or {}).get("reason"),
            state=job["status"],
        )
        report[name] = result
    if expected:
        raise ValueError("missing document")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="omniocr")
    parser.add_argument("--engine", choices=("E04", "E01", "E09"), required=True)
    parser.add_argument("--mode", choices=("original", "adjusted", "enhanced"), default="adjusted")
    args = parser.parse_args()
    options = {
        "original": [],
        "adjusted": ["--auto-orient", "--deskew"],
        "enhanced": ["--auto-orient", "--scan-recovery"],
    }
    with tempfile.TemporaryDirectory(prefix="scan-batch-") as tmp:
        rows = run(args.cli, args.engine, Path(tmp), options[args.mode])
    print(json.dumps(rows, indent=2))
    if args.mode != "original" and any(
        v["state"] != "succeeded" or v["unmatched"] or v["extra"] for v in rows.values()
    ):
        raise SystemExit(1)
