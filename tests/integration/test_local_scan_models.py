"""Real paired scans and revision boundaries for local ONNX engines."""

import hashlib
import os

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory import dataset as ds
from omniocr.intake.service import OptionsRejected
from omniocr.observability.replay import deterministic_replay
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("engine,variable", [("E04", "OMNIOCR_PADDLE_DIR"), ("E01", "OMNIOCR_MINERU4_DIR")])
def test_local_scan_revision(tmp_path, engine, variable):
    if not os.environ.get(variable):
        pytest.skip("Local CPU model not configured")
    ctx = build_context(tmp_path / "jobs", profile="cpu")
    app = _make_app(ctx)
    try:
        for option in ("auto_orient", "deskew", "scan_recovery"):
            with pytest.raises(OptionsRejected):
                ctx.intake.normalize_options({"engines": [engine, "E09"], option: True})
        data, truth, _, _ = ds._make(ds.PROFILES["augment12"][0], 570001, "motion_blur")
        with TestClient(create_app(ctx), headers={"Authorization": "Bearer " + app.a.api_key}) as http:
            sdk = Client(str(http.base_url), app.a.api_key, http=http)
            entries = http.get("/api/v1/engines").json()["engines"]
            assert next(e for e in entries if e["id"] == engine)["scan_options"]
            opts = {
                "engines": [engine],
                "schema": {"template": "purchase_contract"},
                "auto_orient": True,
                "native_text": "off",
            }
            first = sdk.submit(data, filename="motion.png", options=opts)["job_id"]
            ctx.runner().run_until_idle()
            original = sdk.result(first)
            assert original["scan_options"] is True
            job = sdk.set_deskew(first, True, scan_recovery=True)["job_id"]
            ctx.runner().run_until_idle()
            result = sdk.result(job)
            assert result["revision"] == original["revision"] + 1
            assert sdk.result(first) == original
            page = result["document"]["pages"][0]
            assert page["render_sha256"] == original["document"]["pages"][0]["render_sha256"]
            assert page["orientation"]["clockwise"] in (0, None)
            report = page["deskew"]
            assert report["recovery"]["reason"] == "horizontal"
            art = http.get("/api/v1/artifacts/" + report["recovery_artifact_id"])
            assert art.status_code == 200 and hashlib.sha256(art.content).hexdigest() == report["ocr_sha256"]
            assert report["ocr_sha256"] != page["render_sha256"]
            assert {c["engine_id"] for c in result["document"]["candidates"]} == {engine}
            fields = {f["name"]: f for f in result["fields"]}
            for key in ("contract_no", "amount"):
                field = fields[key]
                assert field["normalized"] == truth["fields"][key].replace(",", "")
                assert field["disposition"] != "accepted" and field["evidence"][0]["polygon"]
            assert deterministic_replay(ctx, app.a.scope, job, tmp_path / "replay").equal
    finally:
        ctx.db.dispose()
