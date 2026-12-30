"""Interrupted batches must reconcile using receipts, without replaying a single upload."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_review_handoff import _admin, _h, _principal

from omniocr.api.app import create_app
from omniocr.intake.retention import delete_document

pytestmark = pytest.mark.integration
PATH = "/api/v1/batches/resolve-uploads"
GROUP = "upload-group-a13b0495d002dd9a49cd4a42"


def test_reconcile_offline_queue(app, synth):
    body = {"batch_key": GROUP, "keys": ["third", "first", "second"]}
    other = _principal(app, "other-uploader", {"operator"})[1]
    viewer = _principal(app, "readonly", {"viewer"})[1]
    with TestClient(create_app(app.ctx), headers=_h(app.a.api_key)) as client:
        jobs = []
        for key in ["first", "third"]:
            result = client.post(
                "/api/v1/jobs",
                files={"file": ("private.pdf", synth.pdf)},
                headers={"Idempotency-Key": key},
                data={"batch_key": GROUP},
            )
            assert result.status_code == 202
            jobs.append(result.json())
        receipt = client.post(PATH, json=body)
        assert receipt.status_code == 200 and receipt.headers["cache-control"] == "no-store"
        assert receipt.json() == {
            "batch_id": jobs[0]["batch_id"],
            "removed": [],
            "received": [
                {"index": i, "document_id": job["document_id"], "job_id": job["job_id"]}
                for i, job in enumerate(reversed(jobs))
            ],
        }
        for token in [other, app.b.api_key]:
            isolated = client.post(PATH, json=body, headers=_h(token)).json()
            assert isolated["received"] == isolated["removed"] == []
            assert isolated["batch_id"] != jobs[0]["batch_id"]
        assert not client.post(PATH, json={**body, "batch_key": GROUP + "b"}).json()["received"]
        assert client.post(PATH, json=body, headers=_h(viewer)).status_code == 403
        assert len(client.get("/api/v1/jobs").json()["jobs"]) == 2
        delete_document(app.ctx.db, _admin(app), jobs[0]["document_id"])
        after = client.post(PATH, json=body)
        assert after.json()["removed"] == [1]
        assert jobs[0]["document_id"] not in after.text and jobs[0]["job_id"] not in after.text


def test_reconcile_rejects_invalid_manifest(app):
    with TestClient(create_app(app.ctx), headers=_h(app.a.api_key)) as client:
        for keys in [[], ["bad key"], ["a", "a"], ["b" * 201], list(map(str, range(21)))]:
            assert client.post(PATH, json={"batch_key": GROUP, "keys": keys}).status_code == 422
        assert client.post(PATH, json={"batch_key": GROUP, "keys": ["a"], "files": []}).status_code == 422
