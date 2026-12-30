"""Development controls only. The two printed amounts deliberately disagree in half of the paired cases."""

import io
import json
import tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import _register_font, draw_text
from omniocr.identity.service import IdentityService

_register_font()
with tempfile.TemporaryDirectory() as tmp:
    ctx = build_context(Path(tmp) / "cpu", profile="cpu")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("synthetic").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "worker", {"operator"}))
    op = ids.authenticate(key)
    headers = {"Authorization": "Bearer " + key}
    with TestClient(create_app(ctx)) as c:
        for size in (14, 18):
            for i, (words, digits) in enumerate(
                [
                    ("壹万贰仟叁佰肆拾伍元陆角柒分", "12345.67"),
                    ("壹万贰仟叁佰肆拾伍元陆角柒分", "12345.87"),
                    ("壹万元整", "10000.00"),
                    ("壹万元整", "90000.00"),
                    ("伍仟元整", "5000.00"),
                    ("伍仟元整", "6000.00"),
                    ("伍万元整", "50000.00"),
                    ("伍万元整", "90000.00"),
                    ("贰万元整", "20000.00"),
                    ("贰万元整", "60000.00"),
                    ("", "10000.00"),
                ]
            ):
                buf = io.BytesIO()
                pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
                lines = ["采购合同", "合同编号：HT-2026-3782", "合同金额：" + digits]
                if words:
                    lines.append("金额大写：" + words)
                for j, line in enumerate(lines):
                    draw_text(pdf, 72, A4[1] - 80 - j * 45, line, size)
                pdf.showPage()
                pdf.save()
                buf.seek(0)
                job = ctx.intake.submit(
                    op,
                    "dev.pdf",
                    buf,
                    f"probe-{i}-{size}",
                    {
                        "native_text": "off",
                        "dpi": 200,
                        "schema": {"template": "purchase_contract"},
                        "languages": "auto",
                    },
                )
                ctx.runner().run_until_idle()
                data = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=headers).json()
                f = next(f for f in data["fields"] if f["name"] == "amount")
                print(
                    json.dumps(
                        {
                            "size": size,
                            "id": i,
                            "printed": digits,
                            "words": words,
                            "conflict": bool(i % 2),
                            "ocr": data["document"]["text"].splitlines()[2:],
                            "raw": f["raw"],
                            "normalized": f["normalized"],
                            "reasons": f["reasons"],
                            "check": (f.get("cny_check") or {}).get("status"),
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
    ctx.db.dispose()
