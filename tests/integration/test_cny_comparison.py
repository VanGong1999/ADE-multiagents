"""Exercise comparison on a rasterized PDF through intake, verification, review, re-extraction and export."""

import io
import shutil
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import conflicting_cny_contract
from omniocr.extraction.cny import MISMATCH

pytestmark = pytest.mark.integration


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_cny_disagreement_binding_and_independent_review(tmp_path):
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    schema = {"template": "purchase_contract"}
    job = app.submit(
        conflicting_cny_contract(),
        "cny",
        options={"schema": schema, "dpi": 200, "native_text": "off", "languages": "auto"},
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        headers = _h(app.a.api_key)
        response = c.post(f"/api/v1/jobs/{job.job_id}/rerun", headers=headers)
        assert response.status_code == 202
        jid = response.json()["job_id"]
        app.ctx.runner().run_until_idle()
        doc = job.document_id
        result_url = f"/api/v1/jobs/{jid}/result"
        result = c.get(result_url, headers=headers).json()
        assert result["revision"] == 2
        field = next(f for f in result["fields"] if f["name"] == "amount")
        check = field["cny_check"]
        assert field["normalized"] is None and check["status"] == "mismatch"
        assert check["citation"]["revision"] == 2 and check["computed"] == "50000.00"
        assert (
            result["document"]["text"][slice(*check["citation"]["text_span"])] == check["raw"] == "伍万元整"
        )
        rerun = c.post(f"/api/v1/documents/{doc}/extract", headers=headers, json={"schema": schema})
        amount = next(f for f in rerun.json()["fields"] if f["name"] == "amount")
        assert amount["normalized"] is None and amount["cny_check"] == check
        api = Api(c, doc)
        item = _item(app, jid, "field:amount")
        assert api.item(app.b.api_key, item).status_code == 404
        for n in (1, 2):
            _, key = _principal(app, f"cny-{n}", {"reviewer"})
            detail = api.item(key, item)
            assert MISMATCH in detail.json()["reason_codes"] and detail.json()["requires_second_review"]
            etag = detail.headers["ETag"]
            partial = api.evidence(key, {"atoms": [field["evidence"][0]["atom_id"]]}, item).json()
            assert "cny_check" not in partial
            assert (
                api.decide(key, item, etag, decision="reject", receipt_id=partial["receipt_id"]).status_code
                == 409
            )
            receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
            comparison = receipt["cny_check"]
            assert {h["atom_id"] for h in receipt["hits"]} == {
                comparison["words_atom"],
                comparison["digits_atom"],
            }
            assert len(receipt["hits"]) == 2 and comparison["status"] == "mismatch"
            assert (
                api.decide(key, item, etag, decision="accept", receipt_id=receipt["receipt_id"]).status_code
                == 422
            )
            query = c.get(
                "/api/v1/jobs",
                params={"job_id": jid, "amount_review": "pending", "include_review_counts": True},
                headers=headers,
            )
            assert query.json()["jobs"][0]["amount_review"] == {"pending": 1, "second": n - 1, "closed": 0}
            archive = c.post(
                "/api/v1/exports/batch",
                headers=headers,
                json={"job_ids": [jid], "format": "json", "workbook_locale": "zh-CN"},
            )
            with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                row = next(r for r in book["字段明细"].values if r[2] == "amount")
                assert (
                    not row[4] and row[5] == "90000.00" and row[12:15] == ("不一致", "伍万元整", "50000.00")
                )
                assert row[16].endswith("/amount")
                assert any(
                    r[3] == "大写金额" and r[5] == comparison["words_atom"] for r in book["证据定位"].values
                )
            decision = api.decide(key, item, etag, decision="reject", receipt_id=receipt["receipt_id"])
            assert decision.status_code == 201, decision.text
        assert decision.json()["status"] == "resolved"
        reviewed = c.get(result_url, params={"view": "reviewed"}, headers=headers).json()
        reviewed_amount = next(f for f in reviewed["fields"] if f["name"] == "amount")
        assert reviewed_amount["normalized"] is None and reviewed_amount["cny_check"] == check
    app.ctx.db.dispose()


@pytest.mark.parametrize("digits,verdict", [("12345.87", "mismatch"), ("12345.67", "match")])
def test_advisory_cny_visual_read_is_grounded_and_held(tmp_path, digits, verdict):
    from omniocr.data_factory.synth import written_cny_contract
    from omniocr.observability.replay import deterministic_replay, trace_replay
    from omniocr.storage.models import CandidateRow, utcnow

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    words = "壹万贰仟叁佰肆拾伍元陆角柒分"
    job = app.submit(
        written_cny_contract(digits, words),
        "glyph",
        options={
            "schema": {"template": "purchase_contract"},
            # The glyph reread fixture depends on a Tesseract first pass.
            "engines": ["E09"],
            "native_text": "off",
            "dpi": 200,
            "languages": "auto",
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        response = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=_h(app.a.api_key)).json()
        field = next(f for f in response["fields"] if f["name"] == "amount")
        trace = trace_replay(app.ctx, app.a.scope, job.job_id)
        assert trace["rasters_verified"] >= 2 and not trace["raster_mismatch"]
        assert deterministic_replay(app.ctx, app.a.scope, job.job_id, tmp_path / "cny-replay").equal
        check = field["cny_check"]
        assert check["status"] == "unreadable" and check["computed"] is None
        assert field["normalized"] is None and field["raw"] == digits and field["p_correct"] is None
        assert words not in response["document"]["text"] and "CNY_WORDS_UNREADABLE" in field["reasons"]
        api = Api(c, job.document_id)
        item = _item(app, job.job_id, "field:amount")
        _, key = _principal(app, "glyph-review", {"reviewer"})
        detail = api.item(key, item)
        etag = detail.headers["ETag"]
        assert detail.json()["requires_second_review"]
        assert "cny_check" not in api.evidence(key, {"fields": ["amount"]}).json()
        receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
        visual = receipt["cny_check"]["visual"]
        assert visual["raw"] == words and visual["computed"] == "12345.67"
        assert visual["status"] == verdict and visual["method"] == "cny-glyph-v1" and visual["polygon"]
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=receipt["receipt_id"]).status_code
            == 422
        )
        with app.ctx.db.tenant_session(app.a.scope) as s:
            candidate = s.get(CandidateRow, visual["candidate_id"])
            assert candidate.job_id == job.job_id and candidate.data["repair_accepted"] is False
            assert candidate.data["polygon"] == visual["polygon"]
            candidate.purged_at = utcnow()
        assert (
            api.decide(key, item, etag, decision="reject", receipt_id=receipt["receipt_id"]).status_code
            == 409
        )
        reloaded = api.evidence(key, {"fields": ["amount"]}, item).json()
        assert "visual" not in reloaded["cny_check"]
        assert (
            api.decide(key, item, etag, decision="reject", receipt_id=reloaded["receipt_id"]).status_code
            == 201
        )


def test_lump_sum_continuation_receipt_and_workbook(app):
    from reportlab.pdfgen import canvas

    from omniocr.data_factory.synth import SynthDoc, _register_font, draw_text

    _register_font()
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, invariant=1)
    lines = []
    for i, text in enumerate(
        ("本协议费用总额为包干价人民币12300.00元（含税），（大写：壹万贰任", "叁佰元整）。")
    ):
        y = 750 - i * 20
        w = draw_text(pdf, 48, y, text, 12)
        lines.append({"text": text, "bbox_pt": [48, 842 - y - 11, 48 + w, 842 - y + 3]})
    page = {"page_index": 0, "width_pt": 595, "height_pt": 842, "lines": lines}
    pdf.showPage()
    pdf.save()
    job = app.submit(
        SynthDoc(buf.getvalue(), {"fields": {}, "pages": [page]}),
        "wrapped",
        options={"schema": {"template": "purchase_contract"}},
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        headers = _h(app.a.api_key)
        result = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=headers).json()
        field = next(f for f in result["fields"] if f["name"] == "amount")
        assert field["normalized"] is None and field["raw"] == "12300.00元"
        item = _item(app, job.job_id, "field:amount")
        _, key = _principal(app, "continuation", {"reviewer"})
        api = Api(c, job.document_id)
        receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
        check = receipt["cny_check"]
        assert check["ending_raw"] == "叁佰元整" and check["status"] == "unreadable"
        assert check["ending_atom"] in {h["atom_id"] for h in receipt["hits"]}
        partial = api.evidence(key, {"atoms": [check["words_atom"]]}, item).json()
        assert "cny_check" not in partial
        archive = c.post(
            "/api/v1/exports/batch",
            headers=headers,
            json={"job_ids": [job.job_id], "format": "json", "workbook_locale": "zh-CN"},
        )
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            row = next(r for r in book["字段明细"].values if r[2] == "amount")
            assert not row[4] and row[13] == "壹万贰任\n叁佰元整"
            assert any(r[3] == "大写续行" and r[5] == check["ending_atom"] for r in book["证据定位"].values)
