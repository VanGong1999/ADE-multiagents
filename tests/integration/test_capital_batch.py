"""Written-only totals and a complete wrapped pair in the same batch."""

import io
import zipfile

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
def test_batch_keeps_pair_priority_and_independent_written_approval(tmp_path):
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    jobs = []
    for i, body in enumerate(
        [
            ["合同价税合计：人民币（大写）陆万肆仟零柒元玖角正"],
            ["本合同含税总金额为人民币（大写）贰万伍仟陆佰元陆角整", "（￥25,600.60）（含税）。"],
            ["本合同含税总金额为人民币（大写）贰万玖仟捌佰元叁角整", "（￥29,800.30）（含税）。"],
        ]
    ):
        doc = io.BytesIO()
        pdf = Canvas(doc, pagesize=(620, 500), invariant=1)
        for j, line in enumerate(
            ["采购合同结算附件", f"合同编号：YR-193-{i}", *body, "签订日期：2029年11月17日"]
        ):
            draw_text(pdf, 30, 460 - (64 if i == 2 else 26) * j, line, 16)
        pdf.save()
        doc.seek(0)
        jobs.append(
            app.ctx.intake.submit(
                app.a.scope,
                f"price-{i}.pdf",
                doc,
                f"capital-qa-{i}",
                dict(
                    schema=dict(template="purchase_contract"),
                    native_text="auto",
                    repair="off",
                    languages="chi_sim",
                    engines=["E09"],
                ),
                batch_key="capital-approval-193",
            )
        )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as client:

        def total(job, view):
            res = client.get(
                f"/api/v1/jobs/{job.job_id}/result", params={"view": view}, headers=_h(app.a.api_key)
            )
            assert res.status_code == 200, res.text
            return next(f for f in res.json()["fields"] if f["name"] == "amount")

        a, b, separated = jobs
        # A gap of over three line heights is not a wrapped price.
        assert total(separated, "extracted")["normalized"] is None
        cap, paired = total(a, "extracted"), total(b, "extracted")
        assert cap["normalized"] == "64007.90" and "CNY_WORDS_ONLY" in cap["reasons"]
        assert paired["normalized"] == "25600.60" and paired["cny_check"]["status"] == "match"
        api = Api(client, a.document_id)
        item = _item(app, a.job_id, "field:amount")
        for index in range(2):
            _, key = _principal(app, f"capital-signoff-{index}", {"reviewer"})
            info = api.item(key, item)
            assert info.json()["requires_second_review"]
            receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
            assert any(cap["raw"] in h["text"] for h in receipt["hits"])
            assert not receipt.get("cny_check")
            result = api.decide(
                key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert result.status_code == 201, result.text
            assert result.json()["status"] == ("awaiting_second_review" if index == 0 else "resolved")
            if not index:
                assert total(a, "reviewed") == cap
        assert total(a, "reviewed")["review"]["decision"] == "accept"
        assert total(a, "extracted") == cap and total(b, "reviewed") == paired
        response = client.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json=dict(job_ids=[j.job_id for j in jobs], format="json", workbook_locale="zh-CN"),
        )
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            rows = [row for row in book["证据定位"].values if row[2] == "amount"]
            assert sum(r[3] == "当前引用" for r in rows) == 2
            assert sum(r[3] == "大写金额" for r in rows) == 1
