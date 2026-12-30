"""Derive number filters for old groups without changing the document or rerunning OCR."""

import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.integration.test_native_text_layer import _app, _figure
from tests.integration.test_review_handoff import _h, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.review.number_index import _matches
from omniocr.sdk import Client
from omniocr.storage.models import ReviewItem, RevisionRow

pytestmark = pytest.mark.integration


def test_old_groups_are_resumable_scoped_and_never_rewrite_the_receipt(tmp_path):
    app, fixture = _app(tmp_path)
    try:
        docs = []
        for seed in (5, 15):
            doc = generate(seed, figure_jpeg=_figure())
            field = next(
                line for line in doc.ground_truth["pages"][0]["lines"] if line["text"].startswith("金额：")
            )
            field["text"] = "金额：¥18,600.00"
            app.register(doc)
            docs.append(
                app.ctx.intake.submit(
                    app.a.scope,
                    f"{seed}.pdf",
                    io.BytesIO(doc.pdf),
                    f"old-{seed}",
                    {"engines": ["FIXTURE"], "native_text": "auto", "repair": "off"},
                    batch_key="old-forms-test-246",
                )
            )
        app.ctx.runner().run_until_idle()
        _, reviewer = _principal(app, "index-reviewer", {"reviewer"})
        _, viewer = _principal(app, "index-reader", {"viewer"})
        before = fixture.calls
        batch = docs[0].batch_id
        with app.ctx.db.tenant_session(app.a.scope) as session:
            rows = session.scalars(select(ReviewItem).where(ReviewItem.target == "page:0")).all()
            groups = [r for r in rows if "OCR_SOURCE_CONFLICT" in r.reason_codes]
            assert len(groups) == 2
            for item in groups:
                assert item.number_index == "current" and "OCR_NUMBER_CONFLICT" in item.reason_codes
                item.number_index = None
                item.reason_codes = ["OCR_SOURCE_CONFLICT"]
            snapshot = {r.id: (r.status, r.version, r.reason_codes, r.assigned_to) for r in groups}
            digests = dict(session.execute(select(RevisionRow.id, RevisionRow.ir_sha256)).all())
        with TestClient(create_app(app.ctx)) as http:
            sdk = Client(str(http.base_url), reviewer, http=http)
            initial = sdk.batch_reviews(batch)
            assert initial["focuses"]["ocr_numbers"] == 0
            state = initial["number_index"]
            assert state["pending_files"] == 2
            first = state["next_document"]
            path = f"/api/v1/batches/{batch}/reviews/number-index/{first}"
            assert http.post(path, headers=_h(viewer)).status_code == 403
            other = Client(str(http.base_url), app.b.api_key, http=http)
            assert other.index_review_numbers(batch, first)["processed_groups"] == 0
            assert sdk.index_review_numbers("batch_" + "0" * 32, first)["processed_groups"] == 0
            result = sdk.index_review_numbers(batch, first)
            assert result["processed_groups"] == result["matched_groups"] == 1
            assert sdk.index_review_numbers(batch, first)["processed_groups"] == 0
            assert sdk.batch_reviews(batch)["number_index"]["pending_files"] == 1
            last = sdk.index_review_numbers(batch, result["next_document"])
            assert last["next_document"] is None
            listing = sdk.batch_reviews(batch, focus="ocr_numbers")
            assert listing["matched"] == 2
            assert all(
                r["indexed_number_conflict"] and r["reason_codes"] == ["OCR_SOURCE_CONFLICT"]
                for r in listing["reviews"]
            )
            assert all(f["focuses"]["ocr_numbers"] == 1 for f in sdk.batch_review_files(batch)["files"])
        assert fixture.calls == before
        with app.ctx.db.tenant_session(app.a.scope) as session:
            assert digests == dict(session.execute(select(RevisionRow.id, RevisionRow.ir_sha256)).all())
            for item in session.scalars(select(ReviewItem).where(ReviewItem.id.in_(snapshot))):
                assert snapshot[item.id] == (item.status, item.version, item.reason_codes, item.assigned_to)
    finally:
        app.ctx.db.dispose()


def test_old_page_only_or_unlinked_readings_are_not_assumed_clear():
    group = {"reasons": ["OCR_SOURCE_CONFLICT"], "target": "page:0", "atom_id": "a"}
    bundle = {"verification": {"reviews": [group]}, "document": {"pages": [{"atoms": []}], "candidates": []}}
    assert _matches(bundle) == {("page:0", "a"): "unavailable"}
    group["source_atoms"] = ["a"]
    assert _matches(bundle) == {("page:0", "a"): "unavailable"}
