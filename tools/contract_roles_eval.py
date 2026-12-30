"""Run scanned multi-page synthetic contracts with competing labels through the local CPU API."""

from __future__ import annotations

import argparse
import io
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import draw_text
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client


def contract(index: int, price_label: str | None, date_label: str | None) -> bytes:
    out = io.BytesIO()
    canvas = Canvas(out, pagesize=A4, invariant=1)
    pages = [
        [
            "采购合同",
            f"合同编号：HT-2025-00{index:02}",
            "甲方：测试采购有限公司",
            "乙方：示例销售有限公司",
            "预付款金额：¥2,500.00",
            "Delivery Date: 2025-12-31",
        ],
        ["付款与交付", "违约金金额：¥500.00", "履约日期：2025年12月31日"],
        ["签字盖章", "签字人：李娜"],
    ]
    if price_label:
        pages[1].append(f"{price_label}：¥18,600.00")
    if date_label:
        pages[2].append(f"{date_label}：2025年10月16日")
    for lines in pages:
        for row, text in enumerate(lines):
            draw_text(canvas, 65, 750 - 45 * row, text, 15)
        canvas.showPage()
    canvas.save()
    return out.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    cases = [
        ("合同总金额", "签署日期"),
        ("合同金额", "签订日期"),
        ("合同总价（小写）", "签约日期"),
        (None, None),
    ]
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
        ids = IdentityService(ctx.db)
        admin = ids.authenticate(ids.bootstrap("role-eval").api_key)
        key = ids.create_api_key(admin, ids.create_principal(admin, "local-operator", {"operator"}))
        with TestClient(create_app(ctx)) as http:
            sdk = Client(str(http.base_url), key, http=http)
            jobs = [
                sdk.submit(
                    contract(i, price, date),
                    filename=f"roles-{i}.pdf",
                    options={
                        "schema": {"template": "purchase_contract"},
                        "native_text": "off",
                        "languages": "auto",
                        "engines": ["E09"],
                    },
                )["job_id"]
                for i, (price, date) in enumerate(cases)
            ]
            ctx.runner().run_until_idle(max_steps=500)
            for i, jid in enumerate(jobs):
                result = sdk.result(jid)
                fields = {f["name"]: f for f in result["fields"]}
                expected = {
                    "amount": ("18600.00", 2) if cases[i][0] else (None, None),
                    "sign_date": ("2025-10-16", 3) if cases[i][1] else (None, None),
                }
                for path, (value, page) in expected.items():
                    f = fields[path]
                    evidence = sdk.field_evidence(result["document_id"], path)["evidence"]
                    pages = sorted({e["page_number"] for e in evidence if e["verified"]})
                    ok = f["normalized"] == value and pages == ([page] if page else [])
                    rows.append(
                        {
                            "case": i,
                            "field": path,
                            "expected": value,
                            "observed": f["normalized"],
                            "expected_page": page,
                            "verified_pages": pages,
                            "correct": ok,
                            "reasons": f["reasons"],
                        }
                    )
        ctx.db.dispose()
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(
        json.dumps(
            {
                "scope": "Synthetic development contracts, E09 CPU, native text off",
                "correct": sum(row["correct"] for row in rows),
                "fields": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
