"""Synthetic development controls only. Uses real local CPU and review evidence, no fixture registration."""

import argparse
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
from omniocr.domain.amount import DIGIT_ALERT
from omniocr.identity.service import IdentityService

parser = argparse.ArgumentParser()
parser.add_argument("--different-layout", action="store_true")
extra = parser.parse_args().different_layout
_register_font()
rows = []
with tempfile.TemporaryDirectory() as tmp:
    ctx = build_context(Path(tmp) / "cpu", profile="cpu")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("controls").api_key)

    def key(role):
        return ids.create_api_key(admin, ids.create_principal(admin, role, {role}))

    op = ids.authenticate(key("operator"))
    headers = {"Authorization": "Bearer " + key("reviewer")}
    with TestClient(create_app(ctx)) as c:
        values = (
            "¥135,788.40",
            "¥145,080.32",
            "¥123,456.78",
            "¥178,905.61",
            "¥375,516.93",
            "¥849,302.52",
            "35,788.40",
            "¥35,788.40",
        )
        if extra:
            values = ("¥104,913.28", "¥182,740.63", "¥165,002.06", "¥735,428.29", "¥96,055.62", "¥120,897.33")
        for size in (8, 10, 12) if extra else (9, 11, 14):
            for amount in values:
                buf = io.BytesIO()
                pdf = canvas.Canvas(buf, pagesize=A4, invariant=1)
                for index, text in enumerate(
                    ("技术服务合同", "签订日期：2026-07-18", "合同金额：" + amount, "合同编号：CX-78297")
                    if extra
                    else ("采购合同 Purchase", "合同编号：HT-2026-1234", "金额：" + amount)
                ):
                    draw_text(
                        pdf,
                        93 if extra else 72,
                        A4[1] - (105 + index * 32 if extra else 80 + index * 48),
                        text,
                        size,
                    )
                pdf.showPage()
                pdf.save()
                buf.seek(0)
                job = ctx.intake.submit(
                    op,
                    "probe.pdf",
                    buf,
                    str(len(rows)),
                    {
                        "native_text": "off",
                        "dpi": 200,
                        "schema": {"template": "purchase_contract"},
                        "languages": "auto",
                    },
                )
                ctx.runner().run_until_idle()
                path = f"/api/v1/jobs/{job.job_id}"
                result = c.get(path + "/result", headers=headers)
                assert result.status_code == 200, result.text
                field = next(f for f in result.json()["fields"] if f["name"] == "amount")
                report = c.get(path + "/repairs", headers=headers).json()
                alert = DIGIT_ALERT in field["reasons"]
                proposed = None
                if alert:
                    assert field["normalized"] is None
                    item = next(r for r in report["human_review_queue"] if DIGIT_ALERT in r["reason_codes"])
                    evidence = c.post(
                        f"/api/v1/documents/{job.document_id}/evidence/query",
                        headers=headers,
                        json={"review_item_id": item["review_id"], "query": {"fields": ["amount"]}},
                    ).json()
                    proposed = next(
                        (h["amount_reread"]["raw"] for h in evidence["hits"] if h.get("amount_reread")), None
                    )
                row = dict(
                    size=size,
                    truth=amount,
                    raw=field["raw"],
                    normalized=field["normalized"],
                    alert=alert,
                    proposal=proposed,
                )
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    ctx.db.dispose()
