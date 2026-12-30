"""Isolated development controls. No private input and no use in the frozen scores."""

import io
import hashlib
import json
import tempfile
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from omniocr.data_factory.synth import _register_font, draw_text
from omniocr.engines.base import PageInput
from omniocr.engines.amount_check import amount_alerts
from omniocr.engines.tesseract import TesseractCliProvider, parse_tsv
from omniocr.intake.sandbox import run_worker

_register_font()
texts = [
    ("tight", "采购合同Purchase"),
    ("space", "采购合同 Purchase"),
    ("tight", "产品编号ABC"),
    ("space", "产品编号 ABC"),
    ("tight", "1. 设备租赁数量"),
    ("space", "1. 设备租赁 数量"),
    ("tight", "2.Consulting服务"),
    ("space", "2. Consulting 服务"),
    ("amount", "金额：¥375,516.93"),
    ("amount", "金额：¥135,788.40"),
    ("amount", "金额：¥849,302.52"),
    ("amount", "金额：375,516.93"),
]
provider = TesseractCliProvider()
records = []
with tempfile.TemporaryDirectory(prefix="spacing-controls-") as tmp:
    path = Path(tmp)
    for size in (9, 11, 14, 16):
        buf = io.BytesIO()
        pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
        for i, (_, text) in enumerate(texts):
            draw_text(pdf, 72, A4[1] - 80 - i * 48, text, size)
        pdf.showPage()
        pdf.save()
        data = buf.getvalue()
        src, png = path / "controls.pdf", path / "controls.png"
        src.write_bytes(data)
        meta = run_worker(["render", str(src), "application/pdf", "0", "200", "25000000", str(png)])
        sample = PageInput(
            png,
            meta["width_px"],
            meta["height_px"],
            200,
            0,
            hashlib.sha256(data).hexdigest(),
            "chi_sim",
            mixed_contract_spacing=True,
        )
        result = provider.recognize(sample, 60)
        old = parse_tsv(result.raw_payload.decode(), mixed_spacing=True)
        assert [w for w in result.observations if w.granularity == "word"] == [
            w for w in old if w.granularity == "word"
        ]
        alerts = amount_alerts(png, result.observations)
        for i, (kind, truth) in enumerate(texts):

            def row(observations):
                return "".join(
                    w.text
                    for w in observations
                    if w.granularity == "line"
                    and w.polygon
                    and abs(w.polygon[2][1] - (80 + i * 48) * 200 / 72) < 40
                )

            records.append(
                dict(
                    alert=bool(row([result.observations[k] for k in alerts])),
                    size=size,
                    kind=kind,
                    truth=truth,
                    before=row(old),
                    after=row(result.observations),
                )
            )
print(
    json.dumps(
        dict(scope="synthetic development controls only", engine=provider.version(), rows=records),
        ensure_ascii=False,
        indent=2,
    )
)
