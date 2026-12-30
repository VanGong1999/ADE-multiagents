"""Reproduce a competing contract amount with raster-only local OCR."""
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client

with tempfile.TemporaryDirectory() as tmp:
    ctx = build_context(Path(tmp), profile="cpu", dsn=f"sqlite:///{tmp}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("conflict").api_key)
    operator = ids.create_api_key(admin, ids.create_principal(admin, "upload", {"operator"}))
    reviewer = ids.create_api_key(admin, ids.create_principal(admin, "review", {"reviewer"}))
    headers = {"Authorization": f"Bearer {reviewer}"}
    example = generate(208, pages=4, annex_amount="18,600.00")
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), operator, http=http)
        job = sdk.submit(example.pdf, filename="annex.pdf", options={
            "native_text": "off", "engines": ["E09"], "languages": "auto",
            "schema": {"template": "purchase_contract"},
        })
        ctx.runner().run_until_idle(max_steps=100)
        result = sdk.result(job["job_id"])
        reviews = http.get("/api/v1/reviews", params={"job_id": job["job_id"]}, headers=headers)
        reviews.raise_for_status()
        item = next(r for r in reviews.json()["reviews"] if r["target"] == "field:amount")
        field = next(f for f in result["fields"] if f["name"] == "amount")
        response = http.post(f"/api/v1/documents/{result['document_id']}/evidence/query",
            headers=headers, json={"review_item_id": item["id"], "query": {"fields": ["amount"]}})
        response.raise_for_status()
        receipt = response.json()
        report = {
            "scope": "synthetic four-page contract, CPU E09, native text off",
            "reasons": item["reason_codes"],
            "receipt_complete": receipt["coverage"]["complete"],
            "pages": [h["page_index"] + 1 for h in receipt["hits"]],
            "selected": field["normalized"],
            "other": [a["value"] for a in receipt["alternatives"]],
        }
        print(json.dumps(report, indent=2))
        assert "FIELD_CONFLICT" in report["reasons"] and report["receipt_complete"]
        assert report["pages"] == [1, 4]
        assert report["selected"] == example.ground_truth["fields"]["amount"].replace(",", "")
        assert report["other"] == ["18600.00"]
    ctx.db.dispose()
