"""The missing-source summary must stay inside the review evidence boundary."""

from fastapi.testclient import TestClient
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice


def test_source_scan_requires_evidence_access_and_does_not_issue_a_receipt(app):
    job = app.submit(
        generate_invoice(11712),
        options={"fields": [{"name": "amount", "aliases": ["未列本项"], "type": "amount", "critical": True}]},
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "scan-reader", {"reviewer"})
    _, viewer = _principal(app, "scan-masked", {"viewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        detail = api.item(reviewer, item).json()
        assert detail["missing_source"]
        scan = detail["source_scan"]
        assert set(scan) == {"pages", "located_pages", "signal_pages", "limited"}
        assert 0 <= scan["signal_pages"] <= scan["located_pages"] == scan["pages"]
        assert scan["pages"] > 0 and not scan["limited"] and "receipt_id" not in detail
        hidden = api.item(viewer, item)
        assert hidden.status_code == 200
        assert not {"page_clues", "source_scan"} & hidden.json().keys()
