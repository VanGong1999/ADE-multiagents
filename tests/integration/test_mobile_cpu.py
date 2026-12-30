"""Real local engines on rendered pages without reference sidecars."""

import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt

pytestmark = pytest.mark.integration


@pytest.mark.skipif(not os.environ.get("OMNIOCR_PADDLE_DIR"), reason="no pinned PP-OCRv5 model directory")
@pytest.mark.parametrize("dual", [False, True])
def test_raster_receipt_from_upload_to_preview(tmp_path: Path, dual: bool) -> None:
    if dual and not shutil.which("tesseract"):
        pytest.skip("Tesseract unavailable")
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    filename = "receipt-0.pdf"
    source = Path(__file__).resolve().parents[2] / "web" / "src" / "assets" / "eval" / filename
    engines = ["E04", "E09"] if dual else ["E04"]
    options = dict(
        auto_template=True,
        engines=engines,
        mode="audit" if dual else "balanced",
        native_text="off",
        languages="chi_sim+eng",
        dpi=200,
    )
    with source.open("rb") as pdf:
        job = ctx.intake.submit(app.a.scope, filename, pdf, "receipt-mobile", options)
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx)) as c:
        url = f"/api/v1/jobs/{job.job_id}/result"
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        result = c.get(url, headers=h).json()
        assert result["status"] == "succeeded"
        doc = result["document"]
        assert {candidate["engine_id"] for candidate in doc["candidates"]} == set(engines)
        assert result["template_route"]["label"] == "purchase_receipt"
        truth = purchase_receipt(0).ground_truth
        expected = dict(truth["fields"])
        for i, row in enumerate(truth["line_items"]):
            expected.update({f"line_items[{i}].{k}": v for k, v in row.items()})
        fields = {f["name"]: f for f in result["fields"]}
        assert set(fields) == set(expected)
        for key, value in expected.items():
            field = fields[key]
            assert field["raw"] == value and field["normalized"] == value, key
            assert field["disposition"] != "accepted"
            assert any(
                ref["polygon"] and doc["text"][slice(*ref["text_span"])] == value for ref in field["evidence"]
            )
        assert doc["text"].splitlines().count("键盘") == 1
        assert "键盘2 20.00 40.00" not in doc["text"]
        summary = c.get(url + "?projection=preview&view=reviewed", headers=h).json()
        assert summary["omitted"] == 12
        assert len(summary["fields"]) == 7
        assert summary["fields"][-1]["normalized"] == "313.23"
