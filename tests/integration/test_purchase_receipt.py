import shutil

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt

pytestmark = pytest.mark.integration


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local OCR missing")
@pytest.mark.parametrize("native", ["auto", "off"])
def test_review_wrong_amount_and_resolve_words_to_rows(tmp_path, native):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    schema = {"template": "purchase_receipt"}
    doc = purchase_receipt(conflict=True)
    job = app.submit(doc, "receipt", options={"schema": schema, "native_text": native, "languages": "auto"})
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx)) as c:
        h = _h(app.a.api_key)
        result = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=h).json()
        fields = {f["name"]: f for f in result["fields"]}
        for i, row in enumerate(doc.ground_truth["line_items"]):
            for name, value in row.items():
                field = fields[f"line_items[{i}].{name}"]
                assert field["normalized"] == value and len(field["item"]["rows"]) == 1
        if fields["tax_rate"]["raw"] == "69%":
            assert fields["tax_rate"]["normalized"] is None
        total = fields["total"]
        assert total["raw"] == "295.50" and total["normalized"] is None
        assert total["derivation"]["computed"] == "313.23" and "RECEIPT_HOLD" in total["reasons"]
        api = Api(c, job.document_id)
        item = _item(app, job.job_id, "field:total")
        _, key = _principal(app, "receipt-review", {"reviewer"})
        detail = api.item(key, item)
        assert detail.json()["requires_second_review"]
        proof = api.evidence(key, {"fields": ["total"]}, item).json()
        assert (
            api.decide(
                key, item, detail.headers["ETag"], decision="accept", receipt_id=proof["receipt_id"]
            ).status_code
            == 422
        )
        again = c.post(f"/api/v1/documents/{job.document_id}/extract", headers=h, json={"schema": schema})
        assert next(f for f in again.json()["fields"] if f["name"] == "total") == total


def test_reviewed_tax_withdraws_formula_in_reviewed_result_and_download(tmp_path):
    from sqlalchemy import select

    from omniocr.storage.models import ExportRow

    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    job = app.submit(
        purchase_receipt(),
        "receipt-tax",
        options={"schema": {"template": "purchase_receipt"}, "native_text": "auto"},
    )
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx)) as c:
        h = _h(app.a.api_key)
        url = f"/api/v1/jobs/{job.job_id}/result"
        exports = f"/api/v1/documents/{job.document_id}/exports"

        def total(bundle):
            return next(f for f in bundle["fields"] if f["path"] == "total")

        def export():
            r = c.post(exports, json={"format": "json"}, headers=h)
            assert r.status_code == 201 and r.json()["format"] == "json"
            return r.json()

        before = total(c.get(url, headers=h).json())
        assert before["derivation"]["computed"] == "313.23"
        api = Api(c, job.document_id)
        item = _item(app, job.job_id, "field:tax_amount")
        for i in range(2):
            _, key = _principal(app, "tax-review-" + str(i), {"reviewer"})
            view = api.item(key, item)
            proof = api.evidence(key, {"fields": ["tax_amount"]}, item).json()
            response = api.decide(
                key,
                item,
                view.headers["ETag"],
                decision="correct",
                value="18.00",
                receipt_id=proof["receipt_id"],
            )
            assert response.status_code == 201, response.text
            current = total(c.get(url + "?view=reviewed", headers=h).json())
            if i == 0:
                assert current == before
        assert "total" in response.json()["decisions"][-1]["invalidated"]["fields"]
        assert "derivation" not in current and "DERIVATION_INVALIDATED" in current["reasons"]
        assert current["raw"] == before["raw"] and total(c.get(url, headers=h).json()) == before
        meta = export()
        assert total(c.get(meta["download_url"], headers=h).json()) == current
        with ctx.db.tenant_session(app.a.scope) as s:
            row = s.scalar(select(ExportRow).where(ExportRow.id == meta["export_id"]))
            assert row.cache_format == "json_r1"
            row.cache_format = "json"
            s.commit()
        new = export()
        assert new["export_id"] != meta["export_id"] and new == export()
        assert c.get(meta["download_url"], headers=h).status_code == 200
