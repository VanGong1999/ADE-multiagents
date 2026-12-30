"""Score bounded deskew through normal CPU intake. Never feed the known angle to the pipeline."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

ANGLES = (1.5, -3.2, 5.8, -7.0, -4.5, 2.3, -6.1, 3.5, 8.0, -2.2, -4.1, 5.0)
STARTS = {"development": 600231, "confirmation": 674021}


def sample(pdf: bytes, ext: str, angle: float) -> bytes:
    """Generate a scan using Pillow rotation, independently of the OpenCV correction."""
    img = Image.fromarray(_render_page(pdf, 250))
    if angle:
        img = img.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC, fillcolor="white")
    buf = io.BytesIO()
    if ext == "pdf":
        w, h = img.width * 72 / 250, img.height * 72 / 250
        doc = canvas.Canvas(buf, pagesize=(w, h), invariant=1)
        doc.drawImage(ImageReader(img), 0, 0, width=w, height=h)
        doc.showPage()
        doc.save()
    else:
        img.save(buf, format=ext, quality=86)
    return buf.getvalue()


def grade(result: dict[str, Any], label: str, truth: dict[str, str]) -> dict[str, Any]:
    fields = {f["name"]: f for f in result["fields"]}
    page = result["document"]["pages"][0]
    scores = {}
    for name, expected in truth.items():
        f = fields.get(name, {})
        located = any(
            e.get("polygon")
            and e.get("text_span")
            and e["page_index"] == 0
            and result["document"]["text"][slice(*e["text_span"])] == f["raw"]
            for e in f.get("evidence", [])
        )
        value = f.get("normalized")
        scores[name] = (
            "held"
            if value is None
            else "wrong"
            if value != expected.replace(",", "")
            else "exact"
            if located
            else "unlocated"
        )
    report = page.get("deskew") or {}
    return dict(
        template=(result.get("template_route") or {}).get("label") == label,
        fields=scores,
        reason=report.get("reason"),
        correction=report.get("angle_ccw"),
        original=report.get("original_sha256"),
        render=page.get("render_sha256"),
        accepted=sum(f.get("disposition") == "accepted" for k, f in fields.items() if k in truth),
    )


def run(series: str, mode: str, upright: bool) -> dict[str, Any]:
    with TemporaryDirectory() as tmp:
        ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("deskew").api_key)
        key = ids.create_api_key(admin, ids.create_principal(admin, "scan", {"operator"}))
        rows: list[dict[str, Any]] = []
        with TestClient(create_app(ctx)) as http:
            client = Client(str(http.base_url), key, http=http)
            jobs = []
            for i, angle in enumerate(ANGLES):
                ext = ("png", "jpeg", "pdf")[i // 4]
                seed = STARTS[series] + i
                if upright:
                    angle = 0.0
                if i % 4 == 0:
                    doc, label, names = generate(seed), "purchase_contract", ["contract_no", "amount"]
                elif i % 4 == 1:
                    doc, label, names = generate_invoice(seed, rows=3), "vat_invoice", ["invoice_no", "total"]
                else:
                    doc, label, names = (
                        purchase_receipt(seed, english=i % 4 == 3),
                        "purchase_receipt",
                        ["receipt_no", "subtotal", "total"],
                    )
                truth = {name: doc.ground_truth["fields"][name] for name in names}
                data = sample(doc.pdf, ext, angle)
                opts = {"languages": "auto", "dpi": "auto", "native_text": "off", "auto_template": True}
                if mode == "deskew":
                    opts["deskew"] = True
                job = client.submit(
                    data, filename=f"scan-{i}.{ext}", options=opts, batch_key="deskew-paired-0051"
                )
                jobs.append((job["job_id"], truth))
                rows.append(
                    dict(
                        seed=seed,
                        format=ext,
                        label=label,
                        source=hashlib.sha256(data).hexdigest(),
                        skew=angle,
                    )
                )
            ctx.runner().run_until_idle()
            for row, (job_id, targets) in zip(rows, jobs, strict=True):
                row.update(grade(client.result(job_id), str(row["label"]), targets))
        version = ctx.providers["E09"].version()
        ctx.db.dispose()
    states = [v for r in rows for v in r["fields"].values()]
    return dict(
        series=series,
        mode=mode,
        upright=upright,
        version=version,
        scope="synthetic CPU scans, fixed templates, 250 DPI, no native text",
        rows=rows,
        totals=dict(
            samples=len(rows),
            templates=sum(r["template"] for r in rows),
            targets=len(states),
            exact=states.count("exact"),
            wrong=states.count("wrong"),
            unlocated=states.count("unlocated"),
            held=states.count("held"),
            corrected=sum(bool(r["correction"]) for r in rows),
            accepted=sum(r["accepted"] for r in rows),
        ),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("series", choices=sorted(STARTS))
    p.add_argument("mode", choices=("baseline", "deskew"))
    p.add_argument("--upright", action="store_true")
    args = p.parse_args()
    print(json.dumps(run(args.series, args.mode, args.upright), indent=2))
