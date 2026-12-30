"""A single line must expose two textual readings and one real location."""

import io

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.synth import SynthDoc, draw_text, generate

pytestmark = pytest.mark.integration


def paired_job(app):
    gt = generate(7201).ground_truth
    text = "本合同总价为人民币（大写）伍万元整（￥60,000.00）"
    out = io.BytesIO()
    pdf = canvas.Canvas(out, pagesize=A4, invariant=1)
    for line in gt["pages"][0]["lines"]:
        if line["text"].startswith("金额"):
            line["text"] = text
        width = draw_text(pdf, 72, A4[1] - 72 - 28 * line["line_index"], line["text"], 14)
        line["bbox_pt"][2] = 72 + width
    pdf.showPage()
    pdf.save()
    gt["fields"].pop("amount")
    doc = SynthDoc(out.getvalue(), gt)
    app.register(doc)
    job = app.ctx.intake.submit(
        app.a.scope,
        "采购合同.pdf",
        io.BytesIO(doc.pdf),
        "paired-review-72",
        {"schema": {"template": "purchase_contract"}, "native_text": "off"},
        batch_key="paired-review-batch",
    )
    app.ctx.runner().run_until_idle()
    return job


def test_written_before_digits_one_observation_two_readings(app):
    job = paired_job(app)
    item = _item(app, job.job_id, "field:amount")
    _, key = _principal(app, "paired-review", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        detail = api.item(key, item)
        assert detail.json()["requires_second_review"]
        receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
        check = receipt["cny_check"]
        assert check["status"] == "mismatch" and check["words_atom"] == check["digits_atom"]
        assert len(receipt["hits"]) == 1 and receipt["hits"][0]["polygon"]
        assert check["raw"] == "伍万元整" and check["computed"] == "50000.00"
        assert detail.json()["source_field"]["raw"] == "￥60,000.00"
        assert detail.json()["source_field"]["normalized"] is None
        blocked = api.decide(
            key, item, detail.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
        )
        assert blocked.status_code == 422
        assert "INVALID_DECISION" in blocked.text
