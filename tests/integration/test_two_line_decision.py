"""Explicit joint selection, two independent reviewers and fragment-level exports."""

from __future__ import annotations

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

pytestmark = pytest.mark.integration


def test_two_line_correction_replays_exact_observations(tmp_path):
    buf = io.BytesIO()
    pdf = Canvas(buf, pagesize=(610, 520))
    for i, text in enumerate(
        [
            "金额核对",
            "3.2 本合同价格为人民币（大写）贰万贰仟叁佰壹拾元整（￥22，3",
            "10.00）（含税），其中，不含税人民币贰万元",
        ]
    ):
        draw_text(pdf, 45, 420 - i * 26, text, 14)
    pdf.showPage()
    pdf.save()
    buf.seek(0)
    app = _make_app(build_context(tmp_path / "workspace", profile="cpu"))
    try:
        job = app.ctx.intake.submit(
            app.a.scope,
            "pair.pdf",
            buf,
            "review-pair",
            options={
                "engines": ["E09"],
                "native_text": "auto",
                "schema": {"template": "purchase_contract"},
                "languages": "chi_sim",
                "repair": "off",
                "dpi": 200,
            },
        )
        app.ctx.runner().run_until_idle()
        with TestClient(create_app(app.ctx)) as client:
            item = _item(app, job.job_id, "field:amount")
            api = Api(client, job.document_id)
            headers = _h(app.a.api_key)

            def result(view):
                doc = client.get(
                    f"/api/v1/jobs/{job.job_id}/result", params={"view": view}, headers=headers
                ).json()
                return doc, next(f for f in doc["fields"] if f["name"] == "amount")

            _, initial = result("extracted")
            assert initial["normalized"] is None
            for idx in range(2):
                _, key = _principal(app, f"pair-{idx}", {"reviewer"})
                info = api.item(key, item)
                etag = info.headers["ETag"]
                anchor = info.json()["page_clues"][0]["context_atom"]
                lookup = api.evidence(key, {"atoms": [anchor], "adjacent": 2, "pages": [0]}, item).json()
                lead = next(h for h in lookup["hits"] if h["atom_id"] == anchor)
                assert lead["split_check"].get("selectable"), lead
                ids = [anchor, lead["split_check"]["next_atom"]]
                assert "amount_pair" not in lookup
                if not idx:
                    assert (
                        api.decide(
                            key,
                            item,
                            etag,
                            decision="correct",
                            value="22310.00",
                            receipt_id=lookup["receipt_id"],
                        ).status_code
                        == 409
                    )
                    for required in (ids[::-1], [ids[0], ids[0]]):
                        assert "amount_pair" not in api.evidence(key, {"required": required}, item).json()
                receipt = api.evidence(key, {"required": ids}, item).json()
                assert (
                    receipt["amount_pair"]["atoms"] == ids and receipt["amount_pair"]["value"] == "22310.00"
                )
                if not idx:
                    assert (
                        api.decide(
                            key,
                            item,
                            etag,
                            decision="correct",
                            value="10.00",
                            receipt_id=receipt["receipt_id"],
                        ).status_code
                        == 409
                    )
                response = api.decide(
                    key, item, etag, decision="correct", value="22310.00", receipt_id=receipt["receipt_id"]
                )
                assert response.status_code == 201, response.text
                assert response.json()["status"] == ("resolved" if idx else "awaiting_second_review")
                if not idx:
                    assert result("reviewed")[1] == initial
            doc, f = result("reviewed")
            assert f["normalized"] == "22310.00" and f["provenance"]["kind"] == "human_review"
            assert result("extracted")[1] == initial
            parts = f["review"]["amount_pair"]
            refs = [*f["evidence"], parts["words_citation"]]
            assert [doc["document"]["text"][slice(*r["text_span"])] for r in refs] == [
                "￥22，3",
                "10.00",
                "贰万贰仟叁佰壹拾元整",
            ]
            assert [r["atom_id"] for r in refs] == [*ids, ids[0]]
            archive = client.post(
                "/api/v1/exports/batch",
                headers=headers,
                json={"job_ids": [job.job_id], "format": "json", "workbook_locale": "zh-CN"},
            )
            with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                refs = {r[3]: r[5] for r in book["证据定位"].values if r[2] == "amount"}
                assert [refs[k] for k in ("小写首段", "小写续行", "大写金额")] == [*ids, ids[0]]
    finally:
        app.ctx.db.dispose()


@pytest.mark.parametrize("variant", ["same", "different", "other_section", "changed_after_selection"])
def test_bound_glm_and_tesseract_joint_receipt(tmp_path, monkeypatch, variant):
    from tests.integration.test_glm_price_region import band_job

    from omniocr.storage.models import CandidateRow, RevisionRow

    role = "4.2 本合同价格为人民币（大写）"
    first = role + "叁万零壹元整（￥30,0"
    second = "01.00）（含税）"
    regional = role + "叁万零壹元整（￥30,001.00）（含税）"
    if variant == "different":
        regional = regional.replace("零壹", "零贰").replace("001", "002")
    if variant == "other_section":
        regional = regional.replace("4.2", "4.3")
    app, job, _, calls = band_job(
        tmp_path, monkeypatch, first_line=first, second_line=second, response=regional
    )
    try:
        assert len(calls) == 1
        item = _item(app, job.job_id, "field:amount")
        _, key = _principal(app, "glmpair", {"reviewer"})
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)
            info = api.item(key, item)
            anchor = info.json()["page_clues"][0]["context_atom"]
            lookup = api.evidence(key, {"atoms": [anchor], "pages": [0], "adjacent": 2}, item).json()
            lead = next(h for h in lookup["hits"] if h["atom_id"] == anchor)
            assert lead["price_band"]["engine"] == "E02"
            ids = [anchor, lead["split_check"]["next_atom"]]
            seen = api.evidence(key, {"required": ids}, item).json()
            if variant in ("different", "other_section"):
                assert "amount_pair" not in seen and "selectable" not in lead["split_check"]
                return
            assert seen["amount_pair"]["value"] == "30001.00"
            assert lead["price_band"]["first_read"]["words_status"] == "match"
            if variant == "changed_after_selection":
                with app.ctx.db.tenant_session(app.a.scope) as s:
                    rev = s.query(RevisionRow).filter_by(job_id=job.job_id).one()
                    source = rev.ir["repair"]["price_bands"][0]["candidate_ids"][0]
                    row = s.get(CandidateRow, source)
                    row.data = {**row.data, "text": regional.replace("001", "009")}
            decision = api.decide(
                key,
                item,
                info.headers["ETag"],
                decision="correct",
                value="30001.00",
                receipt_id=seen["receipt_id"],
            )
            assert decision.status_code == (409 if variant == "changed_after_selection" else 201), (
                decision.text[:150]
            )
            if variant == "same":
                assert decision.json()["status"] == "awaiting_second_review"
    finally:
        app.ctx.db.dispose()
