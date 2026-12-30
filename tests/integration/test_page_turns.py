"""A preview turn must be confirmed before it can change a new OCR revision."""

import io
from contextlib import closing

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import SynthDoc, small_amount_contract
from omniocr.exports.service import render_searchable_pdf
from omniocr.observability.replay import deterministic_replay

pytestmark = pytest.mark.integration


def rotated_pdf(doc, angle):
    buf = io.BytesIO()
    with closing(pdfium.PdfDocument(doc.pdf)) as pdf:
        with closing(pdf[0]) as page:
            page.set_rotation(angle)
        pdf.save(buf)
    return SynthDoc(buf.getvalue(), doc.ground_truth)


def test_confirmed_page_turn_in_ocr_and_exports(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    src = rotated_pdf(purchase_receipt(seed=50457), 90)
    job = app.submit(
        src,
        "sideways",
        options={"auto_template": True, "native_text": "off", "languages": "auto", "dpi": "auto"},
    )
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as client:
        url = "/api/v1/jobs/" + job.job_id
        before = client.get(url + "/result").json()
        assert before["template_route"]["label"] is None
        headers = {"Idempotency-Key": "correct-90"}

        def turn(turns, extra=None):
            return client.post(url + "/page-turns", json={"turns": turns, **(extra or {})}, headers=headers)

        res = turn({"0": 270})
        assert res.status_code == 202, res.text
        new = res.json()["job_id"]
        assert new != job.job_id
        ctx.runner().run_until_idle()
        assert turn({"0": 270}).status_code == 200
        assert turn({"0": 90}).status_code == 409
        assert turn({"1": 90}).status_code == 409
        for bad in ({}, {"0": 0}, {"0": 90.0}, {"00": 90}, {"0": True}, {"-1": 90}, {"0": "90"}, {"0": 45}):
            assert turn(bad).status_code == 422
        assert turn({"0": 90}, {"engines": ["E09"]}).status_code == 422
        assert (
            client.post(
                url + "/page-turns",
                json={"turns": {"0": 90}},
                headers={**headers, "Authorization": f"Bearer {app.b.api_key}"},
            ).status_code
            == 404
        )
        assert client.get(url + "/result").json() == before
        result = client.get("/api/v1/jobs/" + new + "/result").json()
        page = result["document"]["pages"][0]
        old = before["document"]["pages"][0]
        assert page["applied_turn"] == 270 and page["width_px"] == old["height_px"]
        assert page["page_to_px"][0][0] == pytest.approx(250 / 72)
        assert result["template_route"]["label"] == "purchase_receipt"
        field = next(f for f in result["fields"] if f["name"] == "total")
        assert field["normalized"] == src.ground_truth["fields"]["total"].replace(",", "")
        assert field["evidence"]
        data, _ = render_searchable_pdf(result, src.pdf, "application/pdf")
        with closing(pdfium.PdfDocument(data)) as pdf, closing(pdf[0]) as derived:
            assert derived.get_rotation() == 0
    assert deterministic_replay(ctx, app.a.scope, new, tmp_path / "replay").equal


def test_rotated_hd_repair(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    src = rotated_pdf(small_amount_contract(), 270)
    job = app.submit(
        src,
        "high",
        options={
            "native_text": "off",
            "high_res_roi": True,
            "schema": {"template": "purchase_contract"},
            "languages": "auto",
            "page_turns": {"0": 90},
        },
    )
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as client:
        url = "/api/v1/jobs/" + job.job_id
        repair = client.get(url + "/repairs").json()["machine"]
        attempt = next(a for a in repair["attempts"] if a["status"] == "proposed")
        assert attempt["coordinate_mapping"]["source_sha256"] == src.sha256
        assert attempt["coordinate_mapping"]["applied_turn"] == 90


def test_turned_png_invoice_reread_needs_its_own_summary(tmp_path):
    from tests.integration.test_review_handoff import Api, _item, _principal
    from tools.evaluate_page_turns import sample

    from omniocr.data_factory.invoice import generate_invoice
    from omniocr.sdk import Client

    ctx = build_context(tmp_path / "png", profile="cpu")
    app = _make_app(ctx)
    src = generate_invoice(814505, rows=3)
    data = sample(src.pdf, "png", 270)
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        job = sdk.submit(
            data,
            filename="side.png",
            options={"auto_template": True, "languages": "auto", "page_turns": {"0": 90}},
        )["job_id"]
        ctx.runner().run_until_idle()
        result = sdk.result(job)
        total = next(f for f in result["fields"] if f["name"] == "total")
        assert total["normalized"] is None and "AMOUNT_PREFIX_AMBIGUOUS" in total["reasons"]
        assert "amount_reread" not in str(result)
        item = _item(app, job, "field:total")
        _, key = _principal(app, "invoice-check", {"reviewer"})
        api = Api(http, result["document_id"])
        query = {"fields": ["total"]}
        assert not any(h.get("amount_reread") for h in api.evidence(key, query).json()["hits"])
        evidence = api.evidence(key, query, item).json()
        proposals = [h["amount_reread"] for h in evidence["hits"] if h.get("amount_reread")]
        assert len(proposals) == 1
        assert proposals[0]["value"] == src.ground_truth["fields"]["total"]
        assert proposals[0]["summary_checked"] is True
        etag = api.item(key, item).headers["ETag"]
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=evidence["receipt_id"]).status_code
            == 422
        )
        derived, _ = render_searchable_pdf(result, data, "image/png")
        with closing(pdfium.PdfDocument(derived)) as pdf, closing(pdf[0]) as page:
            w, h = page.get_size()
            original = result["document"]["pages"][0]
            assert w / h == pytest.approx(original["width_px"] / original["height_px"], rel=1e-5)


def test_mixed_page_turns_stay_local_and_compose_from_display(tmp_path):
    from tests.integration.test_auto_templates import merge
    from tests.integration.test_review_handoff import _principal

    from omniocr.sdk import Client

    ctx = build_context(tmp_path / "packet", profile="cpu")
    app = _make_app(ctx)
    parts = [purchase_receipt(seed=7101 + i) for i in range(3)]
    source = merge(rotated_pdf(parts[0], 90), parts[1], rotated_pdf(parts[2], 180))
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        opts = {"native_text": "auto", "auto_template": True}
        start = app.submit(source, "packet", options=opts)
        ctx.runner().run_until_idle()
        before = sdk.result(start.job_id)
        url = f"/api/v1/jobs/{start.job_id}/page-turns"
        _, key = _principal(app, "read-only", {"reviewer"})
        req = {"turns": {"0": 270, "2": 180}}
        denied = http.post(
            url, json=req, headers={"Authorization": f"Bearer {key}", "Idempotency-Key": "reviewer"}
        )
        assert denied.status_code == 403
        fixed = sdk.turn_pages(start.job_id, {0: 270, 2: 180})["job_id"]
        ctx.runner().run_until_idle()
        after = sdk.result(fixed)
        pages = after["document"]["pages"]
        assert [p["applied_turn"] for p in pages] == [270, 0, 180]
        assert pages[1]["render_sha256"] == before["document"]["pages"][1]["render_sha256"]
        assert all(p["width_px"] == pages[1]["width_px"] for p in pages)
        assert all(p["page_to_px"] == pages[1]["page_to_px"] for p in pages)
        assert all(any(a["localization"] == "native" and a["polygon"] for a in p["atoms"]) for p in pages)
        stale = http.post(
            url, json=req, headers={"Authorization": f"Bearer {app.a.api_key}", "Idempotency-Key": "stale"}
        )
        assert stale.status_code == 409
        undo = sdk.turn_pages(fixed, {0: 90})["job_id"]
        ctx.runner().run_until_idle()
        reverted = sdk.result(undo)["document"]["pages"]
        assert [p["applied_turn"] for p in reverted] == [0, 0, 180]
        assert reverted[0]["render_sha256"] == before["document"]["pages"][0]["render_sha256"]
        assert reverted[2]["render_sha256"] == pages[2]["render_sha256"]
