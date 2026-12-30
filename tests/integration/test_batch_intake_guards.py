"""Invalid per-file options may not schedule work or consume an upload key."""

import json

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice

pytestmark = pytest.mark.integration


def test_batch_invalid_values_are_rejected_before_scheduling(app: App):
    with TestClient(create_app(app.ctx)) as client:
        headers = {"Authorization": f"Bearer {app.a.api_key}", "Idempotency-Key": "new-input-row-0001"}
        uploads = {"file": ("invoice.pdf", generate_invoice(115).pdf)}
        batch = "new-invoice-batch-0001"
        for options in [
            {"engines": "FIXTURE"},
            {"engines": 10},
            {"engines": []},
            {"engines": ["FIXTURE", "FIXTURE"]},
            {"engines": [{}]},
            {"mode": False},
            {"languages": []},
            {"native_text": 0},
            {"repair": {}},
            {"rules": False},
            {"schema": {"template": []}},
            {"schema": {"template": "vat_invoice"}, "extractors": [[]]},
        ]:
            response = client.post(
                "/api/v1/jobs",
                headers=headers,
                files=uploads,
                data={"batch_key": batch, "options": json.dumps(options)},
            )
            assert response.status_code == 422, options
        response = client.post("/api/v1/jobs", headers=headers, files=uploads, data={"batch_key": batch})
        assert response.status_code == 202 and not response.json()["replayed"]
        assert response.json()["batch_id"].startswith("batch_")


def test_interrupted_upload_receipts_are_scoped_and_ordered(app: App):
    from tests.integration.test_review_handoff import _admin, _principal

    from omniocr.intake.retention import delete_document

    key = "web-upload-" + "a" * 24
    batch = "upload-group-" + "1" * 24
    body = {"batch_key": batch, "keys": ["web-upload-" + "b" * 24, key]}
    _, other = _principal(app, "another", {"operator"})
    _, viewer = _principal(app, "reader", {"viewer"})
    with TestClient(create_app(app.ctx)) as client:

        def lookup(token=app.a.api_key, **changes):
            return client.post(
                "/api/v1/uploads/receipts",
                json={**body, **changes},
                headers={"Authorization": f"Bearer {token}"},
            )

        assert lookup().json()["items"] == [None, None]
        data = generate_invoice(115).pdf
        result = client.post(
            "/api/v1/jobs",
            files={"file": ("sample.pdf", data)},
            data={"batch_key": batch},
            headers={"Authorization": f"Bearer {app.a.api_key}", "Idempotency-Key": key},
        ).json()
        res = lookup()
        assert res.headers["cache-control"] == "no-store"
        assert res.json() == {
            "batch_id": result["batch_id"],
            "items": [
                None,
                {
                    "job_id": result["job_id"],
                    "document_id": result["document_id"],
                    "filename": "sample.pdf",
                    "size": len(data),
                },
            ],
        }
        assert lookup(other).json()["items"] == lookup(app.b.api_key).json()["items"] == [None, None]
        assert lookup(batch_key=batch + "2").json()["items"] == [None, None]
        assert lookup(viewer).status_code == 403
        assert lookup(keys=[key, key]).status_code == 422
        assert lookup(keys=[key] * 21).status_code == 422
        assert lookup(keys=["unexpected"]).status_code == 422
        delete_document(app.ctx.db, _admin(app), result["document_id"])
        assert lookup().json()["items"] == [None, None]
