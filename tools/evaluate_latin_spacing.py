"""Paired E09 punctuation evaluation. Render and recognize each source only once."""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

from reportlab.pdfgen.canvas import Canvas

from omniocr.engines.base import PageInput
from omniocr.engines.ink_spacing import LATIN_SPACING_VERSION
from omniocr.engines.tesseract import TesseractCliProvider, parse_tsv
from omniocr.evaluation.cer import CerReport
from omniocr.intake.sandbox import run_worker

# Frozen before scoring. References are the literal drawn strings, never the text layer or an OCR vote.
CASES = [
    (
        "Helvetica",
        200,
        [
            "Warehouse allocation",
            "Delivery: Tuesday morning",
            "Branch: Green Lane",
            "Final count (boxes) 502",
            "Check in at desk 7. Bring ID.",
        ],
    ),
    (
        "Times-Roman",
        220,
        [
            "SERVICE NOTICE",
            "Notice period: 21 days",
            "Support hours: 8:30 to 18:30",
            "Emergency calls (only) after hours",
            "Customer care / technical support",
        ],
    ),
    (
        "Courier",
        240,
        [
            "DESPATCH FORM",
            "Batch: DR-071-A",
            "Address: 140 River View",
            "Time: 14:45",
            "Driver (signature) required",
        ],
    ),
    (
        "Helvetica-Bold",
        180,
        [
            "PAYMENT SCHEDULE",
            "Deposit: 45% on signing",
            "Balance: 55% on completion",
            "Due: 2030-07-30",
            "Tax, freight and delivery included.",
        ],
    ),
    (
        "Times-Bold",
        200,
        [
            "Partner information",
            "Pine, Oak & Willow Co.",
            "Registered office: Long Street",
            "Reference: 77842-A",
            "Please sign. Keep a copy.",
        ],
    ),
    (
        "Helvetica",
        250,
        [
            "Professional services",
            "Travel (local) and meals",
            "Fee: $4,231.08",
            "Deduction: -315.24",
            "Disbursements: $1,117.52",
        ],
    ),
    (
        "Courier-Bold",
        200,
        ["AUDIT TRAIL", "Backup run 512 - item 41", "State: CLOSED", "Records read: 106", "Rows rejected: 0"],
    ),
    (
        "Times-Italic",
        210,
        [
            "Lease details",
            "Tenant: Ada Baker",
            "First month: March 2030",
            "Terms (monthly) attached",
            "Occupancy: two adults",
        ],
    ),
    (
        "Helvetica-Oblique",
        230,
        [
            "Clearance advice",
            "Origin: Liverpool, UK",
            "Priority: Standard",
            "Crates / pallets / bags",
            "Seal No. 991455",
        ],
    ),
    (
        "Helvetica",
        185,
        ["Billing controls", "UTC 07:56:48", "CAD 2,308.19", "Discount -6.75%", "Lot MT-001/AB-84"],
    ),
    ("Times-Roman", 195, ["Compact identifiers", "B12-02-001", "2029-02-28", "1,966.83", "A/B/C"]),
    ("Courier", 215, ["Routing controls", "NORTH-EAST", "BX918/065", "57.420", "user@example.org"]),
]


def measure(folder: Path) -> dict[str, Any]:
    provider = TesseractCliProvider()
    before, after = CerReport(), CerReport()
    rows = []
    for index, (font, dpi, truth) in enumerate(CASES):
        pdf, png = folder / f"sheet-{index}.pdf", folder / f"sheet-{index}.png"
        canvas = Canvas(str(pdf), pagesize=(555, 355), invariant=1)
        canvas.setFont(font, 16)
        for pos, line in enumerate(truth):
            canvas.drawString(41, 305 - pos * 56, line)
        canvas.showPage()
        canvas.save()
        meta = run_worker(["render", str(pdf), "application/pdf", "0", str(dpi), "25000000", str(png)])
        source = hashlib.sha256(pdf.read_bytes()).hexdigest()
        page = PageInput(png, meta["width_px"], meta["height_px"], meta["dpi"], 0, source, "eng")
        result = provider.recognize(page, 60)
        raw = result.raw_payload.decode("utf-8", errors="replace")
        old = parse_tsv(raw)
        new = result.observations
        if [o for o in old if o.granularity == "word"] != [o for o in new if o.granularity == "word"]:
            raise ValueError("Word observations changed")
        a, b = ([o.text for o in group if o.granularity == "line"] for group in (old, new))
        if [x.replace(" ", "") for x in a] != [x.replace(" ", "") for x in b]:
            raise ValueError("Changed non-space content or line boundaries")
        ref = "\n".join(truth)
        former = before.add(source, ref, "\n".join(a))
        updated = after.add(source, ref, "\n".join(b))
        rows.append(
            dict(
                source=source,
                font=font,
                dpi=dpi,
                reference_lines=len(truth),
                detected_lines=len(a),
                old_errors=former.errors,
                new_errors=updated.errors,
                gained=sum(x != r and y == r for r, x, y in zip(truth, a, b, strict=False)),
                lost=sum(x == r and y != r for r, x, y in zip(truth, a, b, strict=False)),
            )
        )
    return dict(
        policy=LATIN_SPACING_VERSION,
        engine=provider.version(),
        language="eng",
        scope="offline_real",
        dataset="synthetic_latin_spacing_v1",
        human_ground_truth=False,
        ocr_calls=len(rows),
        pages=rows,
        before=before.to_json(),
        after=after.to_json(),
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="space-eval-") as work:
        print(json.dumps(measure(Path(work)), indent=2))
