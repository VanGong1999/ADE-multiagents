"""Through E09, image-only OCR, grounding and review on synthetic 250 DPI contracts."""

import io

import cv2
import pytest
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas
from tools.evaluate_contract_layouts import run

from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.synth import draw_text

pytestmark = pytest.mark.integration


def samples():
    for i, (price, day) in enumerate(
        [
            ("合同总价：人民币12345.00元", "签订日期：2026年12月3日。"),
            ("合同金额：¥12,345.00元（含税）", "签订日期：2026年12月3日 签订地点：北京"),
            ("合同价款：12345.00元整", "签订日期：二零二六年十二月三日"),
        ]
    ):
        out = io.BytesIO()
        c = Canvas(out, pagesize=A4, invariant=1)
        for j, t in enumerate(
            [
                "采购合同",
                "合同编号：HT-2038-3512",
                price,
                day,
                "甲方：晨光机械有限公司",
                "乙方：华北电气有限公司",
            ]
        ):
            draw_text(c, 54, 765 - j * 47, t, 15)
        c.showPage()
        c.save()
        img = _render_page(out.getvalue(), 250)[:, :, ::-1].copy()
        yield str(i), cv2.imencode(".png", img)[1].tobytes(), dict(amount="12345.00", sign_date="2026-12-03")


def test_contract_amount_and_date_with_neighboring_metadata(tmp_path):
    report = run(tmp_path / "cpu", "on", inputs=samples())
    assert report["counts"] == {"exact": 6}, report["rows"]
    for row in report["rows"]:
        assert row["located"] and row["verified_pages"] == [1]
        if row["field"] == "amount":
            assert row["disposition"] == "needs_review"
