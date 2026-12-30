"""Format alerts overlap existing field and conflict scopes without exposing OCR text."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.integration.test_batch_review_queue import _principal, _submit

from omniocr.api.app import create_app
from omniocr.sdk import Client
from omniocr.storage.models import ReviewItem

pytestmark = pytest.mark.integration


def test_batch_format_focus_with_conflict_and_pagination(app):
    one, two = _submit(app, 71), _submit(app, 72)
    _, key = _principal(app, "fmtreview", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        for job, reason in [(one, "ALTERNATIVE_FORMAT"), (two, "CONSTRAINT_RANGE")]:
            item = session.scalars(
                select(ReviewItem).where(ReviewItem.job_id == job.job_id, ReviewItem.target == "field:total")
            ).one()
            item.reason_codes = ["CRITICAL_FIELD_REQUIRES_REVIEW", reason, "FIELD_CONFLICT"]
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        page = sdk.batch_reviews(one.batch_id, focus="format_issue", limit=1)
        assert page["matched"] == page["focuses"]["format_issue"] == 2
        rest = sdk.batch_reviews(one.batch_id, focus="format_issue", cursor=page["next_cursor"])
        assert {r["document_id"] for r in page["reviews"] + rest["reviews"]} == {
            one.document_id,
            two.document_id,
        }
        assert not {"format_issue", "raw", "normalized"} & page["reviews"][0].keys()
        assert (
            sdk.batch_reviews(one.batch_id, focus="field_conflict", document_id=one.document_id)["focuses"][
                "format_issue"
            ]
            == 1
        )
        outsider = Client(str(http.base_url), app.b.api_key, http=http)
        assert outsider.batch_reviews(one.batch_id, focus="format_issue")["matched"] == 0


def test_split_price_has_original_evidence_and_reaches_batch_review(app, monkeypatch):
    import io

    from omniocr.data_factory import synth
    from omniocr.storage.models import RevisionRow

    original = synth._fields
    monkeypatch.setattr(synth, "_fields", lambda rng: {**original(rng), "amount": "120 50.00"})
    doc = synth.generate(73)
    app.register(doc)
    job = app.ctx.intake.submit(
        app.a.scope,
        "spacing.pdf",
        io.BytesIO(doc.pdf),
        "split-value",
        {"schema": {"template": "purchase_contract"}},
        batch_key="split-value-review-01",
    )
    _, key = _principal(app, "pricecheck", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        result = session.scalars(select(RevisionRow).where(RevisionRow.job_id == job.job_id)).one().ir
        price = next(f for f in result["fields"] if f["path"] == "amount")
        assert price["normalized"] is None and "AMBIGUOUS_NUMBER" in price["reasons"]
        assert price["raw"] == "¥120 50.00" and price["evidence"][0]["page_index"] == 0
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        page = sdk.batch_reviews(job.batch_id, focus="format_issue")
        assert any("AMBIGUOUS_NUMBER" in r["reason_codes"] for r in page["reviews"])


def test_source_focus_counts_review_groups_not_lines_or_duplicate_reasons(app):
    one, two = _submit(app, 73), _submit(app, 74)
    _, key = _principal(app, "numreview", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        for job, reasons in [
            (one, ["OCR_NUMBER_CONFLICT", "OCR_OVERLAPPING_NUMBER"]),
            (two, ["OCR_NUMBER_CONFLICT"]),
        ]:
            total = session.scalars(
                select(ReviewItem).where(ReviewItem.job_id == job.job_id, ReviewItem.target == "field:total")
            ).one()
            total.target = "page:0"
            total.reason_codes = ["OCR_SOURCE_CONFLICT", "OCR_REVIEW_GROUP:1/2", *reasons]
            unrelated = session.scalars(
                select(ReviewItem).where(ReviewItem.job_id == job.job_id, ReviewItem.target != "page:0")
            ).first()
            unrelated.reason_codes = ["OCR_SOURCE_CONFLICT", "OCR_NUMBER_CONFLICT"]
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        page = sdk.batch_reviews(one.batch_id, focus="ocr_numbers", limit=1)
        assert page["matched"] == page["focuses"]["ocr_numbers"] == page["kinds"]["conflict"] == 2
        assert page["focuses"]["ocr_overlap"] == 1
        second = sdk.batch_reviews(one.batch_id, focus="ocr_numbers", cursor=page["next_cursor"])
        assert {r["job_id"] for r in page["reviews"] + second["reviews"]} == {one.job_id, two.job_id}
        assert not {"ocr_numbers", "ocr_overlap", "number_spans"} & page["reviews"][0].keys()
        assert (
            sdk.batch_reviews(one.batch_id, focus="ocr_overlap", document_id=two.document_id)["matched"] == 0
        )
        assert (
            Client(str(http.base_url), app.b.api_key, http=http).batch_reviews(
                one.batch_id, focus="ocr_numbers"
            )["matched"]
            == 0
        )


def test_overlapping_invoice_quantity_has_its_own_batch_filter(app):
    job = _submit(app, 210)
    _, key = _principal(app, "quantitycheck", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        row = session.scalars(select(ReviewItem).where(ReviewItem.job_id == job.job_id)).first()
        row.target = "field:line_items[0].quantity"
        row.reason_codes = ["INVOICE_QUANTITY_OVERLAP"]
    with TestClient(create_app(app.ctx)) as http:
        client = Client(str(http.base_url), key, http=http)
        page = client.batch_reviews(job.batch_id, focus="quantity_overlap")
        assert page["matched"] == page["focuses"]["quantity_overlap"] == 1
        assert page["reviews"][0]["target"] == "field:line_items[0].quantity"
        assert not {"quantity_overlap", "raw", "normalized"} & page["reviews"][0].keys()
        assert client.batch_review_files(job.batch_id)["files"][0]["focuses"]["quantity_overlap"] == 1
        other = Client(str(http.base_url), app.b.api_key, http=http)
        assert other.batch_reviews(job.batch_id, focus="quantity_overlap")["matched"] == 0
