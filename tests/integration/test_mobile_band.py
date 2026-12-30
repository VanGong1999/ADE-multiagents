"""Test local high-resolution handoff with isolated, scripted line observations."""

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
from omniocr.storage.models import CandidateRow

pytestmark = pytest.mark.integration


def run_page(tmp_path, monkeypatch, lead, response, enabled=True):
    def setup(self, folder):
        self.root = folder
        self.stop = folder / "disabled"

    sent = []

    def infer(self, page, timeout_s):
        if page.roi:
            assert page.dpi == 400
            sent.append(page.image_path.read_bytes())
            lines = [
                RawObservation("line", txt, [(100, y), (1220, y), (1220, y + 36), (100, y + 36)])
                for y, txt in zip((80, 155), response, strict=False)
            ]
        else:
            assert page.dpi == 200
            lines = [
                RawObservation("line", text, [(200, y), (860, y), (860, y + 47), (200, y + 47)])
                for y, text in zip((444, 510), lead if isinstance(lead, list) else [lead], strict=False)
            ]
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
    ctx = build_context(tmp_path / "work", profile="cpu", ppocr_models=tmp_path)
    app = _make_app(ctx)
    doc = io.BytesIO()
    c = canvas.Canvas(doc, pagesize=(600, 800))
    c.drawString(72, 630, "Regional input marker")
    c.save()
    doc.seek(0)
    job = ctx.intake.submit(
        app.a.scope,
        "marker.pdf",
        doc,
        "local-band-test",
        options={
            "engines": ["E10"],
            "mode": "audit",
            "native_text": "off",
            "languages": "chi_sim",
            "dpi": 200,
            "high_res_roi": enabled,
            "repair": "auto",
            "schema": {"template": "purchase_contract"},
        },
    )
    ctx.runner().run_until_idle()
    return app, job, sent


@pytest.mark.parametrize(
    "field,kind,lead,lines",
    [
        (
            "amount",
            "price_band",
            "本合同价格为人民币（大写）",
            ["本合同价格为人民币（大写）叁万零壹元整", "（￥30.001.00元）（含税）"],
        ),
        ("sign_date", "date_band", "签署日期：2026年11月", ["签署日期：2026年11月23日"]),
    ],
)
def test_raster_scoped_to_observed_comparison(tmp_path, monkeypatch, field, kind, lead, lines):
    app, job, sent = run_page(tmp_path, monkeypatch, lead, lines)
    try:
        report = _result(app, job.job_id, "repair")
        assert len(sent) == 1 and len(report[kind + "s"]) == 1, report
        band = report[kind + "s"][0]
        _, key = _principal(app, "regional", {"reviewer"})
        _, peer = _principal(app, "peer", {"reviewer"})
        item = _item(app, job.job_id, "field:" + field)
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            query = (
                {"atoms": [band["atom_id"]], "pages": [0], "adjacent": 2}
                if detail["missing_source"]
                else {"fields": [field], "adjacent": 2}
            )
            seen = api.evidence(key, query, item).json()
            shown = next(h[kind] for h in seen["hits"] if kind in h)
            assert shown["engine"] == "E10" and band["invocation_id"] not in str(seen)
            if field == "amount":
                assert shown["status"] == "ambiguous" and shown["digits"] == "30.001.00"
                assert detail["source_field"]["normalized"] is None
            path = f"/api/v1/reviews/{item}/receipts/{seen['receipt_id']}/bands/"
            assert http.get(path + "1", headers=_h(key)).status_code == 409
            assert http.get(path + "0", headers=_h(peer)).status_code == 409
            image = http.get(path + "0", headers=_h(key))
            assert image.status_code == 200, image.text[:120] if image.status_code != 200 else ""
            assert "no-store" in image.headers["cache-control"]
            assert image.content == sent[0] and image.headers["content-type"] == "image/png"
            with app.ctx.db.tenant_session(app.a.scope) as s:
                row = s.get(CandidateRow, band["candidate_ids"][0])
                row.data = {**row.data, "text": "edited"}
            assert http.get(path + "0", headers=_h(key)).status_code == 409
    finally:
        app.ctx.db.dispose()


def test_mobile_region_requires_opt_in(tmp_path, monkeypatch):
    app, job, sent = run_page(tmp_path, monkeypatch, "合同价格为人民币（大写）", [], False)
    try:
        assert not _result(app, job.job_id, "repair").get("price_bands") and not sent
    finally:
        app.ctx.db.dispose()


def test_sdk_scopes_multiple_dates_and_withdrawn_input(tmp_path, monkeypatch):
    from omniocr.sdk import Client
    from omniocr.storage.models import Invocation

    app, job, sent = run_page(
        tmp_path, monkeypatch, "签署日期：2026年11月", ["签署日期：2026年11月", "签订日期：2026年10月23日"]
    )
    try:
        band = _result(app, job.job_id, "repair")["date_bands"][0]
        _, key = _principal(app, "regional", {"reviewer"})
        item = _item(app, job.job_id, "field:sign_date")
        with TestClient(create_app(app.ctx)) as http:
            sdk = Client(str(http.base_url), key, http=http)
            detail = sdk.review(item)
            seen = sdk.review_evidence(
                job.document_id,
                item,
                revision=detail["revision"],
                query={"fields": ["sign_date"], "adjacent": 2},
            )
            card = next(h["date_band"] for h in seen["hits"] if "date_band" in h)
            assert card["status"] == "multiple" and "normalized" not in card
            assert [row["normalized"] for row in card["options"]] == ["2026-11", "2026-10-23"]
            receipt = seen["receipt_id"]
            assert sdk.review_band_image(item, receipt, 0) == sent[0]
            with pytest.raises(ValueError):
                sdk.review_band_image(item, "not-a-receipt", 0)
            with app.ctx.db.tenant_session(app.a.scope) as s:
                inv = s.get(Invocation, band["invocation_id"])
                inv.materialized = []
            assert (
                http.get(f"/api/v1/reviews/{item}/receipts/{receipt}/bands/0", headers=_h(key)).status_code
                == 409
            )
    finally:
        app.ctx.db.dispose()


def test_literal_marker_uses_crop_pixels_and_original_numeric_line(tmp_path, monkeypatch):
    from omniocr.sdk import Client

    app, job, sent = run_page(
        tmp_path,
        monkeypatch,
        "本合同价格为人民币（大写）",
        ["本合同价格为人民币（大写）叁万零壹元整", "（￥30,001.00元）（含税）"],
    )
    try:
        _, key = _principal(app, "price-marker", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            sdk = Client(str(http.base_url), key, http=http)
            detail = sdk.review(item)
            clue = detail["page_clues"][0]
            seen = sdk.review_evidence(
                job.document_id,
                item,
                revision=detail["revision"],
                query={"pages": [0], "atoms": [clue["context_atom"]], "adjacent": 2},
            )
            card = next(h["price_band"] for h in seen["hits"] if "price_band" in h)
            assert card["markers"] == [
                {"line": 2, "polygon": [[100, 155], [1220, 155], [1220, 191], [100, 191]]}
            ]
            assert sdk.review_band_image(item, seen["receipt_id"], 0) == sent[0]
    finally:
        app.ctx.db.dispose()


def test_portable_documents_keep_provenance_without_internal_lookup(tmp_path, monkeypatch):
    import json
    import zipfile

    from omniocr.exports.service import render_json, render_zip, verify_zip
    from omniocr.storage.models import RevisionRow

    app, job, sent = run_page(tmp_path, monkeypatch, "签署日期：2026年03月", ["签署日期：2026年03月17日"])
    try:
        with app.ctx.db.tenant_session(app.a.scope) as s:
            rev = s.query(RevisionRow).filter_by(job_id=job.job_id).one()
            band = rev.ir["repair"]["date_bands"][0]
            private = band["invocation_id"]
            document = render_json(rev.ir)
            archive = render_zip(rev.ir, rev.ir_sha256)
            assert verify_zip(archive)["document_id"] == job.document_id
            with zipfile.ZipFile(io.BytesIO(archive)) as sealed:
                assert sealed.read("document.json") == document
                assert all(private.encode() not in sealed.read(n) for n in sealed.namelist())
            public = json.loads(document)["repair"]["date_bands"][0]
            assert public == {k: v for k, v in band.items() if k != "invocation_id"}
            assert rev.ir["repair"]["date_bands"][0]["invocation_id"] == private
            assert sent and private
    finally:
        app.ctx.db.dispose()
