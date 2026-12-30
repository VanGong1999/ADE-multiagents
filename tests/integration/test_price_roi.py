"""Real workflow with controlled page/crop outputs and a separate reviewer."""

import io

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.storage.models import CandidateRow

pytestmark = pytest.mark.integration


def test_price_reread_preserves_hold_and_rechecks_source(tmp_path, monkeypatch):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    _, key = _principal(app, "format-check", {"reviewer"})
    calls = []

    def recognize(page, timeout_s):
        x, y = (page.roi or (0, 0))[:2]
        box = [(a - x, b - y) for a, b in [(100, 100), (550, 100), (550, 145), (100, 145)]]
        calls.append(page.layout)
        text = "合同金额：" + ("12,300.00元" if page.layout == "line" else "12,3O0.00元")
        return EngineResult(
            "E09",
            "fake",
            [RawObservation("line", text, box)],
            b"{}",
            "application/json",
            "mock",
            lineage="tesseract",
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(ctx.providers["E09"], "version", lambda: "fake")
    monkeypatch.setattr(ctx.providers["E09"], "recognize", recognize)
    image = np.full((450, 900, 3), 255, np.uint8)
    cv2.putText(image, "12,300.00", (108, 138), cv2.FONT_HERSHEY_SIMPLEX, 1.35, (0, 0, 0), 3)
    data = cv2.imencode(".png", image)[1].tobytes()
    try:
        job = ctx.intake.submit(
            app.a.scope,
            "row.png",
            io.BytesIO(data),
            "price-roi-key-73",
            {
                "languages": "auto",
                "engines": ["E09"],
                "scan_recovery": True,
                "repair": "auto",
                "native_text": "off",
                "schema": {"template": "purchase_contract"},
            },
        )
        ctx.runner().run_until_idle()
        from tests.integration.test_fr02_inputs import _result

        repair = _result(app, job.job_id, "repair")
        assert repair.get("format_rereads"), (repair.get("diagnoses"), repair.get("attempts"), calls)
        assert calls.count("line") == 1, calls
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert detail.json()["source_field"]["normalized"] is None
            assert detail.json()["requires_second_review"]
            assert detail.json()["source_field"]["raw"] == "12,3O0.00元"
            query = {"fields": ["amount"]}
            assert all("format_reread" not in hit for hit in api.evidence(key, query).json()["hits"])
            receipt = api.evidence(key, query, item).json()
            assert any("format_reread" in hit for hit in receipt["hits"]), detail.json()["reason_codes"]
            [alt] = [hit["format_reread"] for hit in receipt["hits"] if "format_reread" in hit]
            assert alt["original"] == "12,3O0.00元" and alt["value"] == "12300.00" and alt["index"] == 4
            with ctx.db.tenant_session(app.a.scope) as s:
                row = s.get(CandidateRow, alt["candidate_id"])
                assert row.data["repair_accepted"] is False
                row.data = {**row.data, "text": "合同金额：12,310.00元"}
            reply = api.decide(
                key,
                item,
                detail.headers["etag"],
                decision="correct",
                receipt_id=receipt["receipt_id"],
                value=alt["value"],
            )
            assert reply.json()["code"] == "EVIDENCE_NOT_OBSERVED"
    finally:
        ctx.db.dispose()
