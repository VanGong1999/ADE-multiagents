"""A cover-page fragment and two identical broken signatures with a controlled 400 DPI response."""

import io

import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.ppv5 import MobileCPU

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("enabled", [True, False])
def test_signature_duplicates_do_not_spend_the_cover_budget_or_fill_a_date(tmp_path, monkeypatch, enabled):
    def setup(self, folder):
        self.root = folder
        self.stop = folder / "disabled"

    captures = []
    pages = [["签订日期：203-4-"], ["交付时间：2030年6月"], ["签订日期：203-4-6"] * 2]

    def infer(self, page, timeout_s):
        if page.roi:
            captures.append((page.page_index, page.dpi, page.image_path.read_bytes()))
            rows = ["签订日期：2030-4-16"]
        else:
            rows = pages[page.page_index]
        lines = []
        for i, text in enumerate(rows):
            x, y = 110 + 670 * i, 100 if page.roi else 470
            lines.append(RawObservation("line", text, [(x, y), (x + 570, y), (x + 570, y + 42), (x, y + 42)]))
        return EngineResult(
            "E10",
            self.version(),
            lines,
            b"{}",
            "application/json",
            "mock",
            lineage="ppocrv5-mobile",
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(MobileCPU, "__init__", setup)
    monkeypatch.setattr(MobileCPU, "_infer", infer)
    ctx = build_context(tmp_path / "var", profile="cpu", ppocr_models=tmp_path)
    app = _make_app(ctx)
    stream = io.BytesIO()
    pdf = canvas.Canvas(stream, pagesize=(560, 760))
    for i in range(len(pages)):
        pdf.drawString(45, 570, f"Review sample {i + 1}")
        pdf.showPage()
    pdf.save()
    stream.seek(0)
    try:
        job = ctx.intake.submit(
            app.a.scope,
            "form.pdf",
            stream,
            "signing-review",
            options=dict(
                engines=["E10"],
                native_text="off",
                mode="balanced",
                languages="chi_sim",
                high_res_roi=enabled,
                dpi=200,
                repair="auto",
                schema={"template": "purchase_contract"},
            ),
        )
        ctx.runner().run_until_idle()
        assert [(p, d) for p, d, _ in captures] == ([(0, 400)] if enabled else [])
        if enabled:
            [band] = _result(app, job.job_id, "repair")["date_bands"]
            assert band["page_index"] == 0
        item = _item(app, job.job_id, "field:sign_date")
        key = _principal(app, "review-date", {"reviewer"})[1]
        with TestClient(create_app(ctx)) as client:
            api = Api(client, job.document_id)
            detail = api.item(key, item)
            assert "DATE_ISOLATED_HEADING" in detail.json()["reason_codes"]
            assert detail.json()["source_field"]["normalized"] is None
            receipt = api.evidence(key, {"fields": ["sign_date"]}, item).json()
            shown = [hit["date_band"] for hit in receipt["hits"] if "date_band" in hit]
            if enabled:
                assert len(shown) == 1 and shown[0]["normalized"] == "2030-04-16"
                path = f"/api/v1/reviews/{item}/receipts/{receipt['receipt_id']}/bands/"
                assert client.get(path + "0", headers=_h(key)).content == captures[0][2]
                assert client.get(path + "2", headers=_h(key)).status_code == 409
            else:
                assert not shown
            blocked = api.decide(
                key, item, detail.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
            )
            assert blocked.status_code == 422
            assert api.item(key, item).json()["source_field"]["normalized"] is None
    finally:
        ctx.db.dispose()
