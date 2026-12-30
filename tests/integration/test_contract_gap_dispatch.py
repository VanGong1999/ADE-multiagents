"""Inspect the real broker ledger for a small two-reader job. No network or model is used."""

import io
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_repair import _record
from tests.integration.test_repair_dispatch_limit import capped
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.agent_runtime.handoffs import InvalidHandoff, check_port
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.ppv5 import MobileCPU
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.observability.trace import _quality_summary
from omniocr.pipeline import runner
from omniocr.repair.diagnose import Diagnosis
from omniocr.storage.models import ToolCall

pytestmark = pytest.mark.integration
LEAD = "7.3 含税合同价格（系统运维服务费用）为人民币（大写）"
VALUE = "叁万伍仟陆佰肆拾贰元整"


def dispatch(tmp_path, monkeypatch, limit, repair="auto"):
    capped(monkeypatch, limit)

    def setup(self, folder):
        self.root = folder
        self.stop = folder / "disabled"

    monkeypatch.setattr(MobileCPU, "version", lambda self: "1")
    monkeypatch.setattr(TesseractCliProvider, "version", lambda self: "1")
    monkeypatch.setattr(MobileCPU, "__init__", setup)
    requests = []

    def response(page, engine):
        mobile = engine == "E10"
        text = LEAD + (VALUE if mobile else VALUE.replace("拾", "十").replace("仟", "千"))
        if page.roi:
            requests.append((engine, page.dpi, page.roi))
            lines = (
                [RawObservation("line", text, [(100, 72), (1300, 72), (1300, 123), (100, 123)])]
                if mobile
                else []
            )
        else:
            lines = [RawObservation("line", text, [(100, 250), (1250, 250), (1250, 305), (100, 305)])]
        return EngineResult(
            engine,
            "1",
            lines,
            b"{}",
            "application/json",
            "mock",
            lineage="ppocrv5-mobile" if mobile else "tesseract",
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(MobileCPU, "_infer", lambda self, page, timeout_s: response(page, "E10"))
    monkeypatch.setattr(
        TesseractCliProvider, "recognize", lambda self, page, timeout_s: response(page, "E09")
    )

    def gaps(*args, **kwargs):
        return [
            Diagnosis(name, "missing_region", 0, box, ["COVERAGE_GAP"], {}, "high")
            for name, box in [
                ("huge", (50, 610, 1550, 1520)),
                ("small", (300, 1800, 740, 1850)),
                ("wide", (120, 1670, 800, 1730)),
            ]
        ]

    monkeypatch.setattr(runner, "diagnose", gaps)
    app = _make_app(build_context(tmp_path / "data", profile="cpu", ppocr_models=tmp_path))
    buf = io.BytesIO()
    canvas = Canvas(buf, pagesize=(600, 800))
    canvas.drawString(70, 680, "Scoped gap scheduling")
    canvas.save()
    buf.seek(0)
    job = app.ctx.intake.submit(
        app.a.scope,
        "dispatch.pdf",
        buf,
        "dispatch",
        options={
            "engines": ["E09", "E10"],
            "languages": "chi_sim",
            "mode": "audit",
            "repair": repair,
            "dpi": 200,
            "schema": {"template": "purchase_contract"},
            "high_res_roi": repair == "auto",
            "native_text": "off",
        },
    )
    app.ctx.runner().run_until_idle()
    return app, job, requests


@pytest.mark.parametrize("limit", [6, 10])
def test_new_region_before_second_try_and_no_charge_for_oversize(tmp_path, monkeypatch, limit):
    app, job, sent = dispatch(tmp_path, monkeypatch, limit)
    try:
        result = _result(app, job.job_id, "repair")
        assert len(result["price_bands"]) == 1
        assert sent[0][:2] == ("E10", 400)
        assert len(sent) == (4 if limit == 6 else 6)
        report = result["gap_coverage"]
        assert report["pages"] == [
            dict(
                page_index=0,
                tried=3,
                recovered=0,
                total=3,
                retried=0 if limit == 6 else 2,
                recovered_on_retry=0,
            )
        ]
        records = _record(app, job.job_id)["attempts"]
        attempted = [
            x["diagnosis_id"]
            for x in records
            if x["diagnosis_kind"] == "missing_region" and "budget_after" in x
        ]
        assert attempted == ["wide", "small", "huge"] + ([] if limit == 6 else ["wide", "small"])
        size = [r for r in records if r.get("reason") == "variant_skipped:ROI_PIXEL_LIMIT"]
        assert len(size) == 1 and size[0]["diagnosis_id"] == "huge" and "invocation_id" not in size[0]
        with app.ctx.db.tenant_session(app.a.scope) as s:
            ledger = s.scalars(
                select(ToolCall).where(ToolCall.job_id == job.job_id, ToolCall.node_id == "repair")
            ).all()
            assert len(ledger) == limit and all(x.decision == "allow" for x in ledger)
        assert _result(app, job.job_id, "finalize")["committed"]
    finally:
        app.ctx.db.dispose()


def test_service_scope_requires_two_corrections_even_after_regional_read(tmp_path, monkeypatch):
    app, job, sent = dispatch(tmp_path, monkeypatch, 3)
    try:
        assert len(sent) == 1
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            for i in range(2):
                key = _principal(app, "review-" + str(i), {"reviewer"})[1]
                detail = api.item(key, item)
                assert "CNY_SERVICE_SCOPE" in detail.json()["reason_codes"]
                receipt = api.evidence(key, {"fields": ["amount"]}, item).json()
                assert any(hit.get("price_band") for hit in receipt["hits"])
                etag = detail.headers["ETag"]
                assert (
                    api.decide(
                        key, item, etag, decision="accept", receipt_id=receipt["receipt_id"]
                    ).status_code
                    == 422
                )
                result = api.decide(
                    key, item, etag, decision="correct", value="35642.00", receipt_id=receipt["receipt_id"]
                )
                assert result.status_code == 201, result.text
                assert result.json()["status"] == ("resolved" if i else "awaiting_second_review")
    finally:
        app.ctx.db.dispose()


def test_no_repair_and_historical_wire_compatibility(tmp_path, monkeypatch):
    app, job, sent = dispatch(tmp_path, monkeypatch, 9, "off")
    try:
        assert not sent
        result = _result(app, job.job_id, "repair")
        page = result["gap_coverage"]["pages"][0]
        assert page["total"] == 3 and page["tried"] == 0
        old = {k: v for k, v in result.items() if k != "gap_coverage"}
        assert check_port("repair", old) == old

        def trace(data):
            return _quality_summary(SimpleNamespace(stage="repair", status="succeeded", result=data))

        assert trace(result)["gap_coverage"] == result["gap_coverage"]
        for bad in [
            dict(page, tried=1),
            dict(page, secret="hidden"),
            dict(page, total=True),
            dict(page, recovered=1),
            dict(page, total=99),
        ]:
            wrong = dict(old, gap_coverage={"pages": [bad]})
            with pytest.raises(InvalidHandoff):
                check_port("repair", wrong)
            assert "gap_coverage" not in trace(wrong)
    finally:
        app.ctx.db.dispose()
