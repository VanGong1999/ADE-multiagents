"""Batch recovery is conditional. Explicit version reruns remain independent."""

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice

pytestmark = pytest.mark.integration
JOBS = "/api/v1/jobs"


def cancelled_batch(app: App, client: TestClient) -> dict:
    client.headers["Authorization"] = f"Bearer {app.a.api_key}"
    doc = generate_invoice(109742)
    app.register(doc)
    result = client.post(
        JOBS, data={"batch_key": "fenced_recovery_109"}, files={"file": ("invoice.pdf", doc.pdf)}
    )
    assert result.status_code == 202, result.text
    source = result.json()
    path = f"{JOBS}/{source['job_id']}"
    assert client.post(path + "/cancel").is_success
    app.ctx.runner().run_until_idle()
    assert client.get(path).json()["status"] == "cancelled"
    return source


def test_recovery_receipt_survives_completion_and_does_not_replace_manual_rerun(app):
    with TestClient(create_app(app.ctx)) as client:
        source = cancelled_batch(app, client)
        path = f"{JOBS}/{source['job_id']}/rerun"
        body = {"recovery_batch": source["batch_id"]}
        key = {"Idempotency-Key": "batch-recover-one"}
        created = client.post(path, json=body, headers=key)
        assert created.status_code == 202, created.text
        receipt = created.json()
        assert receipt == {
            "rerun_of": source["job_id"],
            "job_id": receipt["job_id"],
            "replayed": False,
            "document_id": source["document_id"],
            "batch_id": source["batch_id"],
        }
        app.ctx.runner().run_until_idle()
        child = f"{JOBS}/{receipt['job_id']}"
        assert client.get(child).json()["status"] == "succeeded"
        duplicate = client.post(path, json=body, headers=key)
        assert duplicate.status_code == 200 and duplicate.json() == dict(receipt, replayed=True)
        for url in (path, child + "/rerun"):
            stale = client.post(url, json=body, headers={"Idempotency-Key": "second"})
            assert stale.status_code == 409 and "BATCH_CHANGED" in stale.text
        assert client.post(path, headers=key).status_code == 409
        manual = client.post(path)
        assert manual.status_code == 202
        assert set(manual.json()) == {"job_id", "rerun_of", "replayed"}
        assert len(client.get(JOBS).json()["jobs"]) == 3


def test_recovery_rejects_wrong_scope_unkeyed_or_modified_requests(app):
    with TestClient(create_app(app.ctx)) as client:
        source = cancelled_batch(app, client)
        path = f"{JOBS}/{source['job_id']}/rerun"
        body = {"recovery_batch": source["batch_id"]}
        key = {"Idempotency-Key": "batch-recover-two"}
        assert client.post(path, json=body).status_code == 409
        assert client.post(path + "?template=vat_invoice", json=body, headers=key).status_code == 409
        assert client.post(path, json=dict(body, force=True), headers=key).status_code == 422
        wrong = client.post(path, json={"recovery_batch": "batch_" + "1" * 32}, headers=key)
        assert wrong.status_code == 409 and "BATCH_CHANGED" in wrong.text
        other = client.post(path, json=body, headers={**key, "Authorization": f"Bearer {app.b.api_key}"})
        assert other.status_code == 404
        assert len(client.get(JOBS).json()["jobs"]) == 1


def test_recovery_waits_for_older_sibling_even_when_latest_was_cancelled(app):
    with TestClient(create_app(app.ctx)) as client:
        source = cancelled_batch(app, client)
        path = f"{JOBS}/{source['job_id']}/rerun"
        older, latest = [client.post(path).json()["job_id"] for _ in range(2)]
        assert client.post(f"{JOBS}/{latest}/cancel").is_success
        url = f"{JOBS}/{latest}/rerun"
        body = {"recovery_batch": source["batch_id"]}
        key = {"Idempotency-Key": "batch-recover-three"}
        denied = client.post(url, json=body, headers=key)
        assert denied.status_code == 409 and "BATCH_CHANGED" in denied.text
        app.ctx.runner().run_until_idle()
        assert client.get(f"{JOBS}/{older}").json()["status"] == "succeeded"
        assert client.post(url, json=body, headers=key).status_code == 202
