"""High-resolution reads must be scoped to the render tool on an opted-in job."""

import shutil

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import _h

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import small_amount_contract
from omniocr.intake.service import OptionsRejected
from omniocr.observability.replay import deterministic_replay

pytestmark = pytest.mark.integration


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_pinned_hd_original_crop(tmp_path):
    app = _make_app(build_context(tmp_path / "hd", profile="cpu"))
    doc = small_amount_contract()
    opts = {
        "native_text": "off",
        "high_res_roi": True,
        "languages": "auto",
        "schema": {"template": "purchase_contract"},
    }
    for delta in ({"dpi": 300}, {"high_res_roi": "true"}, {"repair": "off"}):
        with pytest.raises(OptionsRejected):
            app.ctx.intake.normalize_options(opts | delta, app.a.scope)
    job = app.submit(doc, "hi", options=opts)
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as client:
        base = f"/api/v1/jobs/{job.job_id}"

        def get(path):
            r = client.get(base + path, headers=_h(app.a.api_key))
            assert r.status_code == 200, r.text
            return r.json()

        record = get("/repairs")["machine"]
        attempt = next(a for a in record["attempts"] if a["status"] == "proposed")
        mapping = attempt["coordinate_mapping"]
        assert mapping["version"] == "pdf-roi-v1" and mapping["source_sha256"] == doc.sha256
        x, y, r, b = attempt["roi"]
        assert mapping["roi_to_base"] == [[0.5, 0, x], [0, 0.5, y], [0, 0, 1]]
        assert mapping["domain"] == [0, 0, 2 * (r - x), 2 * (b - y)]
        summary = get("/repairs?detail=summary")["machine"]["attempts"][0]
        assert summary["render"]["dpi"] == 400 and "input_artifact_id" not in summary["render"]
        result = get("/result")
        field = next(f for f in result["fields"] if f["name"] == "amount")
        assert field["normalized"] is None and "35,788.40" in field["raw"]
        assert client.get(base + "/repairs", headers=_h(app.b.api_key)).status_code == 404

    assert deterministic_replay(app.ctx, app.a.scope, job.job_id, tmp_path / "replay").equal
