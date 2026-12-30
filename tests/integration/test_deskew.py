"""Run deskew through the CPU job, with original evidence and an independent search export."""

import hashlib
import io

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import _h, _principal
from tools.evaluate_deskew import sample

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.exports.service import render_searchable_pdf
from omniocr.intake.service import OptionsRejected
from omniocr.observability.replay import deterministic_replay

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("ext,angle", [("png", 4.5), ("pdf", -5.0)])
def test_deskew_preserves_evidence_and_projection(tmp_path, ext, angle):
    doc = purchase_receipt(9281, english=True)
    data = sample(doc.pdf, ext, angle)
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    opts = {
        "dpi": 250,
        "deskew": True,
        "auto_template": True,
        "languages": "auto",
        "native_text": "off",
        "auto_orient": True,
    }
    with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as client:

        def submit(opts, key):
            job = ctx.intake.submit(app.a.scope, "scan." + ext, io.BytesIO(data), key, opts)
            ctx.runner().run_until_idle()
            res = client.get(f"/api/v1/jobs/{job.job_id}/result")
            assert res.status_code == 200, res.text
            return job.job_id, res.json()

        _, baseline = submit(opts | {"deskew": False}, "before")
        job, result = submit(opts, "after")
        p = result["document"]["pages"][0]
        report = p["deskew"]
        assert report["reason"] == "corrected"
        assert report["angle_ccw"] == pytest.approx(-angle, abs=0.25)
        assert (
            report["original_sha256"]
            == baseline["document"]["pages"][0]["render_sha256"]
            == p["orientation"]["original_sha256"]
        )
        assert p["render_sha256"] != report["original_sha256"]
        src = client.get("/api/v1/artifacts/" + report["original_artifact_id"])
        assert src.status_code == 200
        assert hashlib.sha256(src.content).hexdigest() == report["original_sha256"]
        assert (
            client.get(
                "/api/v1/artifacts/" + report["original_artifact_id"],
                headers={"Authorization": f"Bearer {app.b.api_key}"},
            ).status_code
            == 404
        )
        _, viewer = _principal(app, "scan-viewer", {"viewer"})
        private = "/api/v1/artifacts/" + report["original_artifact_id"]
        assert client.get(private, headers=_h(viewer)).status_code == 403
        filtered = client.get(f"/api/v1/jobs/{job}/result", headers=_h(viewer))
        assert filtered.status_code == 200
        assert "deskew" not in filtered.json()["document"]["pages"][0]
        assert report["original_artifact_id"] not in filtered.text
        grid = _result(app, job, "render")["pages"][0]["grid_artifact_id"]
        assert grid and grid not in str(result)
        assert client.get("/api/v1/artifacts/" + grid).status_code == 404
        assert result["page_languages"]["0"]["language"] == "eng"
        by = {f["name"]: f for f in result["fields"]}
        for key in ("receipt_no", "tax_rate", "total"):
            f = by[key]
            assert f["normalized"] == doc.ground_truth["fields"][key]
            assert f["evidence"][0]["polygon"] and f["disposition"] != "accepted"
        rec = _result(app, job, "recognize")
        assert rec["engines"]["0"]["E09"]["cache"] == "miss"
        assert rec["routes"]["0"]["analysis"]["deskew"]["reason"] == "corrected"
        pdf, metadata = render_searchable_pdf(
            result, data, "image/png" if ext == "png" else "application/pdf"
        )
        assert pdf.startswith(b"%PDF") and metadata["text_layer"]["placed"] > 0
        assert deterministic_replay(ctx, app.a.scope, job, tmp_path / "again").equal
    ctx.db.dispose()


def test_deskew_only_for_local_images_and_scans(tmp_path):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    for invalid in ({"deskew": 1}, {"deskew": "yes"}, {"deskew": True, "engines": ["FIXTURE"]}):
        with pytest.raises(OptionsRejected):
            ctx.intake.normalize_options(invalid, app.a.scope)
    doc = purchase_receipt(610)
    job = app.submit(doc, "native", options={"deskew": True, "native_text": "auto"})
    ctx.runner().run_until_idle()
    p = _result(app, job.job_id, "render")["pages"][0]
    assert p["deskew"]["reason"] == "text_layer"
    assert p["deskew"]["original_sha256"] == p["sha256"]
    assert _result(app, job.job_id, "recognize")["routes"]["0"]["analysis"]["strategy"] == "native"
    ctx.db.dispose()


def test_existing_scan_can_enable_and_disable_deskew_as_distinct_revisions(tmp_path, db):
    from omniocr.sdk import Client

    ctx = build_context(tmp_path / "state", profile="cpu", dsn=db.dsn, app_role=db.app_role)
    app = _make_app(ctx)
    with TestClient(create_app(ctx), headers={"Authorization": f"Bearer {app.a.api_key}"}) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        source = sample(purchase_receipt(881, english=True).pdf, "png", 4.5)
        first = sdk.submit(source, filename="scan.png", options={"languages": "auto", "auto_template": True})[
            "job_id"
        ]
        ctx.runner().run_until_idle()
        original = sdk.result(first)
        path = f"/api/v1/jobs/{first}/deskew"

        def toggle(data, key):
            return http.post(path, json=data, headers={"Idempotency-Key": key})

        assert toggle({"enabled": "false"}, "invalid").status_code == 422
        assert toggle({"enabled": False}, "unchanged").status_code == 409
        posted = toggle({"enabled": True}, "first")
        assert posted.status_code == 202
        second = posted.json()["job_id"]
        ctx.runner().run_until_idle()
        updated = sdk.result(second)
        assert updated["revision"] == 2 and updated["document"]["pages"][0]["deskew"]["grids"] == 1
        route = http.get(f"/api/v1/jobs/{second}/trace?detail=operator")
        assert "cv02-profile-v1" in route.text
        assert toggle({"enabled": True}, "first").status_code == 200
        assert toggle({"enabled": True}, "stale").status_code == 409
        third = sdk.set_deskew(second, False, idempotency_key="undo")["job_id"]
        ctx.runner().run_until_idle()
        restored = sdk.result(third)
        assert restored["revision"] == 3
        assert (
            restored["document"]["pages"][0]["render_sha256"]
            == original["document"]["pages"][0]["render_sha256"]
        )
        assert sdk.result(second)["document"] == updated["document"]
    ctx.db.dispose()
