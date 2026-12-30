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


def test_format_reread_is_review_only_and_bound_to_live_candidate(tmp_path, monkeypatch):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    _, key = _principal(app, "format-check", {"reviewer"})
    calls = []

    def recognize(page, timeout_s):
        x, y = (page.roi or (0, 0))[:2]
        box = [(a - x, b - y) for a, b in [(100, 100), (550, 100), (550, 145), (100, 145)]]
        calls.append(page.layout)
        text = "合同编号：" + ("AX-12" if page.layout == "line" else "AX.12")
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
    cv2.putText(image, "SAMPLE AX-12", (100, 140), cv2.FONT_HERSHEY_SIMPLEX, 1.9, (0, 0, 0), 3)
    data = cv2.imencode(".png", image)[1].tobytes()
    try:
        job = ctx.intake.submit(
            app.a.scope,
            "row.png",
            io.BytesIO(data),
            "format-roi-key-71",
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
        assert calls.count("line") == 1, calls
        item = _item(app, job.job_id, "field:contract_no")
        with TestClient(create_app(ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            assert detail.json()["source_field"]["raw"] == "AX.12"
            query = {"fields": ["contract_no"]}
            assert all("format_reread" not in hit for hit in api.evidence(key, query).json()["hits"])
            receipt = api.evidence(key, query, item).json()
            [alt] = [hit["format_reread"] for hit in receipt["hits"] if "format_reread" in hit]
            assert alt["original"] == "AX.12" and alt["value"] == "AX-12" and alt["index"] == 2
            with ctx.db.tenant_session(app.a.scope) as s:
                row = s.get(CandidateRow, alt["candidate_id"])
                assert row.data["repair_accepted"] is False
                row.data = {**row.data, "text": "合同编号：AX/12"}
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


def test_invalid_template_pattern_cannot_be_accepted_as_printed(app):
    from omniocr.data_factory.invoice import generate_invoice

    invoice = generate_invoice(99)
    lines = invoice.ground_truth["pages"][0]["lines"]
    del lines[1:]
    lines[0]["text"] = "合同编号：AB.456"
    job = app.submit(invoice, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:contract_no")
    _, key = _principal(app, "template-check", {"reviewer"})
    with TestClient(create_app(app.ctx)) as http:
        api = Api(http, job.document_id)
        view = api.item(key, item)
        assert "CONSTRAINT_PATTERN" in view.json()["reason_codes"]
        receipt = api.evidence(key, {"fields": ["contract_no"]}, item).json()
        blocked = api.decide(
            key, item, view.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
        )
        assert blocked.status_code == 422 and blocked.json()["code"] == "INVALID_DECISION"
