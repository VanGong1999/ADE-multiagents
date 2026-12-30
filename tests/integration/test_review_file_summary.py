"""Batch overview must agree with the exact drill-down for each cell."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.integration.test_batch_review_queue import _principal, _submit

from omniocr.api.app import create_app
from omniocr.sdk import Client
from omniocr.storage.models import Document, ReviewItem

pytestmark = pytest.mark.integration


def test_file_breakdown_is_scoped_and_counts_overlaps_once(app):
    a, b = _submit(app, 751), _submit(app, 752)
    _submit(app, 753, "other-review-group-75")
    _, key = _principal(app, "matrix", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        for job in (a, b):
            s.get(Document, job.document_id).filename = "同名.pdf"
        amount = s.scalars(
            select(ReviewItem).where(ReviewItem.job_id == b.job_id, ReviewItem.target == "field:total")
        ).one()
        amount.reason_codes = ["NUMBER_UNPARSEABLE", "FIELD_CONFLICT", "FIELD_NOT_FOUND"]
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        batch = a.batch_id
        first = sdk.batch_review_files(batch, limit=1)
        assert first["file_count"] == 2 and first["next_document"]
        last = sdk.batch_review_files(batch, limit=1, after_document=first["next_document"])
        assert not last["next_document"] and last["file_count"] == 2
        files = first["files"] + last["files"]
        assert {f["document_id"] for f in files} == {a.document_id, b.document_id}
        assert sum(f["total"] for f in files) == first["review_count"] == last["review_count"]
        for f in files:
            assert set(f) == {"document_id", "filename", "revision", "kinds", "focuses", "total"}
            assert f["filename"] == "同名.pdf"
            listing = sdk.batch_reviews(batch, document_id=f["document_id"])
            assert listing["matched"] == f["total"] == sum(f["kinds"].values())
            assert f["kinds"] == listing["kinds"] and f["focuses"] == listing["focuses"]
            if f["document_id"] == b.document_id:
                assert (
                    f["focuses"]["format_issue"] and f["focuses"]["field_conflict"] and f["kinds"]["missing"]
                )
        assert not Client(str(http.base_url), app.b.api_key, http=http).batch_review_files(batch)["files"]
        submitter = Client(str(http.base_url), app.a.api_key, http=http)
        assert submitter.batch_review_files(batch, queue="available")["review_count"] == 0
        assert http.delete(
            f"/api/v1/documents/{b.document_id}", headers={"Authorization": f"Bearer {app.a.api_key}"}
        ).is_success
        assert sdk.batch_review_files(batch)["file_count"] == 1


def test_invoice_drilldown_does_not_include_table_numbers(app):
    job = _submit(app, 758)
    _, key = _principal(app, "invoice-focus", {"reviewer"})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        items = s.scalars(select(ReviewItem).where(ReviewItem.job_id == job.job_id)).all()
        assert len(items) >= 4
        for item, name in zip(
            items,
            ["records[0].invoice_no", "line_items[0].invoice_no", "tax_amount", "tax_rate"],
            strict=False,
        ):
            item.target = "field:" + name
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)
        [row] = sdk.batch_review_files(job.batch_id)["files"]
        assert row["focuses"]["invoice_no"] == 1
        assert row["focuses"]["tax"] == 2
        assert [r["target"] for r in sdk.batch_reviews(job.batch_id, focus="invoice_no")["reviews"]] == [
            "field:records[0].invoice_no"
        ]
        assert len(sdk.batch_reviews(job.batch_id, focus="tax")["reviews"]) == 2
