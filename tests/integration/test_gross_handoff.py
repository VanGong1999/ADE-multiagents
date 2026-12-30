"""Script page observations and a 400 DPI reread, exercise the real worker and review API."""

import io
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.ppv5 import MobileCPU

pytestmark = pytest.mark.integration


@contextmanager
def _gross_job(tmp_path, monkeypatch, *, aligned=False, printed_rows=None, preface=None):
    def setup(self, folder):
        self.root = folder
        self.stop = folder / "disabled"

    first = "2.4 本合同价格为人民币（大写）贰拾参万肆仟伍佰陆拾柒元整"
    second = "（￥234.567.00）（含税），其中，不含税价格人民币贰拾万"

    if aligned:
        second = second.replace("234.567", "234,567")

    if printed_rows:
        first, second = printed_rows

    def simulated(engine, page):
        rows = []
        if preface and not page.roi:
            points = [(200, 225), (1220, 225), (1220, 267), (200, 267)]
            rows.append(RawObservation("line", preface, points))
        if not page.roi or engine == "E10":
            lines = (
                [first, second]
                if engine == "E10"
                else [first.replace("贰拾", "贰 拾"), second.replace("￥234.567", "Y_234,568")]
            )
            if aligned:
                lines = [first.replace("参", "叁") if page.roi else first, second]
                if engine == "E09":
                    lines = [first.replace("贰拾", "贰 拾"), second.replace("￥", "¥")]
            for text, y in zip(lines, [444, 510], strict=True):
                points = [(200, y), (1220, y), (1220, y + 42), (200, y + 42)]
                if page.roi:
                    points = [(x * 2, 2 * (v - page.roi[1])) for x, v in points]
                rows.append(RawObservation("line", text, points))
        return EngineResult(
            engine,
            "demo",
            rows,
            b"{}",
            "application/json",
            "mock",
            lineage="ppocrv5-mobile" if engine == "E10" else "tesseract",
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(MobileCPU, "__init__", setup)
    monkeypatch.setattr(MobileCPU, "_infer", lambda self, page, timeout_s: simulated("E10", page))
    ctx = build_context(tmp_path / "work", profile="cpu", ppocr_models=tmp_path)
    monkeypatch.setattr(ctx.providers["E09"], "version", lambda: "demo")
    monkeypatch.setattr(ctx.providers["E10"], "version", lambda: "demo")
    app = _make_app(ctx)
    monkeypatch.setattr(ctx.providers["E09"], "recognize", lambda page, timeout_s: simulated("E09", page))
    doc = io.BytesIO()
    pdf = Canvas(doc, pagesize=(600, 800))
    if aligned:
        from omniocr.data_factory.synth import draw_text

        pdf.setFillColorRGB(0.04, 0.22, 0.26)
        draw_text(pdf, 72, 730, "采购合同   /   付款条款", 21)
        pdf.line(72, 712, 526, 712)
        draw_text(pdf, 72, 628, first.replace("参", "叁"), 13)
        draw_text(pdf, 72, 604, second, 13)
        draw_text(pdf, 72, 75, "演示文档   /   多引擎核对", 11)
    else:
        pdf.drawString(72, 630, "Gross comparison example")
    pdf.save()
    doc.seek(0)
    try:
        job = ctx.intake.submit(
            app.a.scope,
            "review.pdf",
            doc,
            "test-gross-matrix",
            options=dict(
                engines=["E10", "E09"],
                mode="audit",
                native_text="off",
                languages="chi_sim",
                dpi=200,
                high_res_roi=True,
                repair="auto",
                schema=dict(template="purchase_contract"),
            ),
        )
        ctx.runner().run_until_idle()
        band = _result(app, job.job_id, "repair")["price_bands"][0]
        yield app, job, band
    finally:
        ctx.db.dispose()


def test_local_candidate_handoff(tmp_path, monkeypatch):
    with _gross_job(tmp_path, monkeypatch) as (app, job, band):
        ctx = app.ctx
        _, key = _principal(app, "gross", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(ctx)) as http:
            api = Api(http, job.document_id)
            query = dict(atoms=[band["atom_id"]], pages=[0], adjacent=2)
            receipt = api.evidence(key, query, item).json()
            hit = next(h for h in receipt["hits"] if h.get("price_band"))
            result = hit["price_band"]
            assert "comparison_rows" in result, receipt["hits"]
            compare = result["comparison_rows"]
            assert compare["status"] == "different"
            assert [v["engine"] for v in compare["readings"]] == ["E09", "E10", "E10"]
            assert "amount_pair" not in receipt or not receipt["amount_pair"]
            assert compare["atom_id"] in {h["atom_id"] for h in receipt["hits"]}
            assert band["invocation_id"] not in str(receipt)
            assert result["markers"][-1]["line"] == 2
            path = f"/api/v1/reviews/{item}/receipts/{receipt['receipt_id']}/bands/0"
            assert http.get(path, headers=_h(key)).status_code == 200


def test_regional_corroboration_can_only_pin_original_figures(tmp_path, monkeypatch):
    with (
        _gross_job(tmp_path, monkeypatch, aligned=True) as (app, job, band),
        TestClient(create_app(app.ctx)) as client,
    ):
        api = Api(client, job.document_id)
        item = _item(app, job.job_id, "field:amount")

        def result(view):
            doc = client.get(
                f"/api/v1/jobs/{job.job_id}/result", params={"view": view}, headers=_h(app.a.api_key)
            ).json()
            return doc, next(f for f in doc["fields"] if f["name"] == "amount")

        _, original = result("extracted")
        assert original["normalized"] is None
        for i in range(2):
            _, key = _principal(app, f"gross-{i}", {"reviewer"})
            info = api.item(key, item)
            etag = info.headers["ETag"]
            anchor = info.json()["page_clues"][0]["context_atom"]
            assert anchor == band["atom_id"]
            around = api.evidence(key, dict(atoms=[anchor], pages=[0], adjacent=2), item).json()
            lead = next(h for h in around["hits"] if h["atom_id"] == anchor)
            assert "gross_draft" in lead, lead
            suggestion = lead["gross_draft"]
            assert suggestion["raw"] == "234,567.00" and suggestion["value"] == "234567.00"
            assert "gross_selection" not in around
            ids = suggestion["atoms"]
            locked = api.evidence(key, {"required": ids}, item).json()
            assert locked["gross_selection"] == suggestion
            if not i:
                for source, value in ((around, "234567.00"), (locked, "234568.00")):
                    denied = api.decide(
                        key, item, etag, decision="correct", receipt_id=source["receipt_id"], value=value
                    )
                    assert denied.status_code == 409, denied.text
                assert "gross_selection" not in api.evidence(key, {"required": ids[::-1]}, item).json()
            ok = api.decide(
                key,
                item,
                etag,
                decision="correct",
                receipt_id=locked["receipt_id"],
                value=suggestion["value"],
            )
            assert ok.status_code == 201, ok.text
            assert ok.json()["status"] == ("resolved" if i else "awaiting_second_review")
            if not i:
                assert result("reviewed")[1] == original
        doc, f = result("reviewed")
        assert f["normalized"] == "234567.00" and f["provenance"]["kind"] == "human_review"
        assert f["review"]["gross_selection"] == suggestion
        assert result("extracted")[1] == original
        (ref,) = f["evidence"]
        assert ref["atom_id"] == ids[1] and doc["document"]["text"][slice(*ref["text_span"])] == "234,567.00"


def test_cross_checked_batch_exports_keep_both_page_locations(tmp_path, monkeypatch):
    import zipfile

    import openpyxl

    with (
        _gross_job(tmp_path, monkeypatch, aligned=True) as (app, job, band),
        TestClient(create_app(app.ctx)) as client,
    ):
        item = _item(app, job.job_id, "field:amount")
        api = Api(client, job.document_id)
        for i in range(2):
            _, key = _principal(app, f"export-check-{i}", {"reviewer"})
            etag = api.item(key, item).headers["ETag"]
            nearby = api.evidence(key, dict(atoms=[band["atom_id"]], pages=[0], adjacent=1), item).json()
            hint = next(h["gross_draft"] for h in nearby["hits"] if h.get("gross_draft"))
            locked = api.evidence(key, dict(required=hint["atoms"]), item).json()
            approved = api.decide(
                key, item, etag, decision="correct", receipt_id=locked["receipt_id"], value=hint["value"]
            )
            assert approved.status_code == 201, approved.text
        response = client.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json=dict(job_ids=[job.job_id], format="json", workbook_locale="zh-CN"),
        )
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            locations = {row[3]: row[5] for row in book["证据定位"].values if row[2] == "amount"}
            assert [locations["含税总价条款"], locations["当前引用"]] == hint["atoms"]
            assert "大写金额" not in locations
