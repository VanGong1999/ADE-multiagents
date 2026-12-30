"""E09 should recover an obscured invoice label without inventing or releasing a number."""

import json
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.dataset import _render_page
from omniocr.data_factory.invoice import generate_invoice
from omniocr.sdk import Client
from omniocr.storage.models import CandidateRow
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def test_reread_invoice_label_preserves_both_observations_and_review(tmp_path, mac_first_pass):
    app = _make_app(build_context(tmp_path / "jobs", profile="cpu"))
    source = generate_invoice(526408, rows=3)
    stream = BytesIO()
    Image.fromarray(_render_page(source.pdf, 250)).rotate(-90, expand=True).save(
        stream, format="jpeg", quality=92
    )
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        job = sdk.submit(
            stream.getvalue(),
            filename="invoice.jpeg",
            options={
                "auto_template": True,
                "auto_orient": True,
                "native_text": "off",
                "languages": "auto",
                "dpi": "auto",
            },
        )["job_id"]
        app.ctx.runner().run_until_idle()
        result = sdk.result(job)
    field = next(f for f in result["fields"] if f["name"] == "invoice_no")
    repair = _result(app, job, "repair")
    with app.ctx.db.tenant_session(app.a.scope) as s:
        record = json.loads(
            app.ctx.store.read(Repo(s, app.a.scope), repair["record_artifact_id"], include_hidden=True)[1]
        )
        candidates = [r.data for r in s.scalars(select(CandidateRow).where(CandidateRow.job_id == job))]
    assert field["normalized"] == source.ground_truth["fields"]["invoice_no"]
    assert field["critical"] and "CRITICAL_FIELD_REQUIRES_REVIEW" in field["reasons"]
    assert field["evidence"] and all(e["page_index"] == 0 and e["polygon"] for e in field["evidence"])
    [diag] = [d for d in record["diagnoses"] if d["kind"] == "invoice_label"]
    [action] = [a for a in record["attempts"] if a["diagnosis_id"] == diag["diagnosis_id"]]
    assert action["status"] == "accepted" and action["reason"] == "invoice_label_restored"
    [original] = [c for c in candidates if c["candidate_id"] == diag["evidence"]["source_candidate_id"]]
    assert original["text"] == ("号码:" if mac_first_pass else "要号码") + field["normalized"]
    assert any(
        c.get("repair_accepted") and c["text"] == "发票号码:" + field["normalized"] for c in candidates
    )
