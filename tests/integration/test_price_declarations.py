"""Verify price declarations, independent reviewers and batch export on local PDF or CPU OCR."""

import io
import os
import zipfile
from pathlib import Path

import openpyxl
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import draw_text


@pytest.mark.integration
@pytest.mark.parametrize("scanned", [False, True])
def test_declaration_batch(tmp_path, scanned):
    models = os.environ.get("OMNIOCR_E2E_PPV5")
    if scanned and not models:
        pytest.skip("requires local PP-OCRv5 models")
    context = build_context(
        tmp_path / "var", profile="cpu", ppocr_models=Path(models) if scanned and models else None
    )
    app = _make_app(context)
    prices = (
        [
            "本合同含税总价为人民币53700元，大写：伍万叁仟柒佰元整。",
            "本合同价税合计为人民币（大写）捌万贰仟元整，（小写）￥82,000.00元（含税）。",
            "合同含税总金额：人民币17900.00元，大写：壹万捌仟玖佰元整。",
        ]
        if scanned
        else [
            "合同总价（含税）：人民币29,801.04元，人民币大写：贰万玖仟捌佰零壹元零肆分。",
            "本合同价税合计为人民币（大写）柒万壹仟元整，（小写）￥71,000.00元（含税）。",
            "合同含税总金额：25650.40元；大写金额：贰万伍仟陆佰伍拾元叁角整。",
        ]
    )
    expected = ["53700", "82000.00", None] if scanned else ["29801.04", "71000.00", None]
    jobs = []
    try:
        for i, text in enumerate(prices):
            doc = io.BytesIO()
            pdf = Canvas(doc, pagesize=(728, 480), invariant=1)
            draw_text(pdf, 38, 412, "结算说明    /    价格条款", 20)
            pdf.line(38, 390, 682, 390)
            draw_text(pdf, 38, 310, "合同编号：CF-2043-01" + str(i), 16)
            draw_text(pdf, 38, 235, text, 16)
            draw_text(pdf, 38, 148, "签署日期：2043年11月23日", 16)
            pdf.save()
            doc.seek(0)
            jobs.append(
                context.intake.submit(
                    app.a.scope,
                    f"clause-{i}.pdf",
                    doc,
                    f"cf-2043-{i}",
                    options=dict(
                        engines=["E10", "E09"] if scanned else ["E09"],
                        mode="audit" if scanned else "balanced",
                        native_text="off" if scanned else "auto",
                        languages="chi_sim",
                        dpi=200,
                        repair="auto" if scanned else "off",
                        schema=dict(template="purchase_contract"),
                    ),
                    batch_key="gross-annual-2043",
                )
            )
            context.runner().run_until_idle()
        keys = [_principal(app, f"price-reader-{i}", {"reviewer"})[1] for i in range(2)]
        with TestClient(create_app(context), headers=_h(app.a.api_key)) as client:

            def result(job, view):
                res = client.get(f"/api/v1/jobs/{job.job_id}/result", params={"view": view})
                assert res.status_code == 200
                data = res.json()
                if scanned:
                    assert {c["engine_id"] for c in data["document"]["candidates"]} == {"E09", "E10"}
                return next(f for f in data["fields"] if f["name"] == "amount")

            submitted = [result(j, "extracted") for j in jobs]
            assert [f["normalized"] for f in submitted] == expected
            for i, j in enumerate(jobs):
                assert submitted[i]["disposition"] == "needs_review"
                item = _item(app, j.job_id, "field:amount")
                api = Api(client, j.document_id)
                for n, key in enumerate(keys):
                    info = api.item(key, item)
                    assert info.json()["requires_second_review"]
                    receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
                    assert receipt["cny_check"]["status"] == ("mismatch" if i == 2 else "match")
                    response = api.decide(
                        key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
                    )
                    if i == 2:
                        assert response.status_code == 422 and response.json()["code"] == "INVALID_DECISION"
                        break
                    assert response.status_code == 201, response.text
                    assert response.json()["status"] == ("resolved" if n else "awaiting_second_review")
                    if not n:
                        assert result(j, "reviewed") == submitted[i]
                assert result(j, "extracted") == submitted[i]
            reviewed = [result(j, "reviewed") for j in jobs]
            assert all(f["review"]["decision"] == "accept" for f in reviewed[:2])
            assert reviewed[2] == submitted[2]
            response = client.post(
                "/api/v1/exports/batch",
                json=dict(job_ids=[j.job_id for j in jobs], format="json", workbook_locale="zh-CN"),
            )
            assert response.status_code == 200
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                workbook = openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx")))
                rows = [r for r in workbook["证据定位"].values if r[2] == "amount"]
                assert sum(r[3] == "当前引用" for r in rows) == 3
                assert sum(r[3] == "大写金额" for r in rows) == 3
    finally:
        context.db.dispose()
