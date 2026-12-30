"""Routing from ADE comparisons must preserve page, version and the entire evidence group."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_native_text_layer import _app, _run
from tests.integration.test_review_handoff import Api, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice

pytestmark = pytest.mark.integration
PATH = "/api/v1/reviews"


def test_ocr_page_requires_source_scope(app):
    with TestClient(create_app(app.ctx)) as client:
        client.headers["Authorization"] = f"Bearer {app.a.api_key}"
        full = dict(source_page=0, revision=1, job_id="job_x")
        for invalid in [
            {"source_page": 0},
            {"source_page": 1, "job_id": "job_x"},
            {"source_anchor": "line", "job_id": "job_x", "revision": 1},
            dict(full, field_path="amount"),
            dict(full, amount_alerts_only=True),
            dict(full, source_page=-1),
        ]:
            assert client.get(PATH, params=invalid).status_code == 422


def test_open_dense_second_group_and_keep_required_lines(tmp_path):
    app, fixed = _app(tmp_path)
    try:
        fixed.inner.faults.truncate_lines = 2
        doc = generate_invoice(110072, rows=39)
        job, bundle = _run(app, doc, native_text="verify", repair="off")
        _, reviewer = _principal(app, "compare-reviewer", {"reviewer"})
        with TestClient(create_app(app.ctx)) as client:
            auth = {"Authorization": f"Bearer {reviewer}"}
            scope = dict(status="all", job_id=job, revision=bundle["revision"], source_page=0)

            def read(**changes):
                response = client.get(PATH, params={**scope, **changes}, headers=auth)
                assert response.status_code == 200
                return response.json()["reviews"]

            page = read()
            assert len(page) >= 2
            assert all(
                r["target"] == "page:0" and r["reason_codes"][0] == "OCR_SOURCE_CONFLICT" for r in page
            )
            other = read(source_page=1)
            assert other and all(r["target"] == "page:1" for r in other)
            group = next(r for r in page if r["reason_codes"][1].startswith("OCR_REVIEW_GROUP:2/"))
            anchor = group["atom_id"]
            assert read(source_anchor=anchor, limit=1) == [group]
            assert not read(source_page=1, source_anchor=anchor)
            assert not read(revision=bundle["revision"] + 1)
            assert not client.get(
                PATH, params=scope, headers={"Authorization": f"Bearer {app.b.api_key}"}
            ).json()["reviews"]
            linked = next(
                r
                for r in bundle["verification"]["reviews"]
                if r.get("atom_id") == anchor and r["reasons"][0] == "OCR_SOURCE_CONFLICT"
            )
            atoms = linked["source_atoms"]
            assert len(atoms) > 1 and atoms[0] == anchor
            assert not read(source_anchor=atoms[-1])
            api = Api(client, bundle["document_id"])
            evidence = api.evidence(reviewer, {"atoms": [anchor], "adjacent": 1}, group["id"]).json()
            assert evidence["coverage"]["complete"] is True
            assert {h["atom_id"] for h in evidence["hits"] if h["review_required"]} == set(atoms)
            rerun = client.post(
                f"/api/v1/jobs/{job}/rerun", headers={"Authorization": f"Bearer {app.a.api_key}"}
            )
            assert rerun.status_code == 202
            app.ctx.runner().run_until_idle()
            assert not read(status="pending", source_anchor=anchor)
            assert read(source_anchor=anchor) == [dict(group, status="stale")]
    finally:
        app.ctx.db.dispose()
