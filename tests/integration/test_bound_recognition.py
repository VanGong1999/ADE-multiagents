"""Exercise scope, original raster identity and durable evidence through the public job path."""

import struct

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_dual_ocr import reply
from tests.integration.test_fr02_inputs import _job, _result

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import written_cny_contract
from omniocr.engines.base import EngineResult, RawObservation
from omniocr.engines.contract_glm import ContractGLM, create_scope
from omniocr.storage.models import CandidateRow, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("dpi,band,corrupt", [(250, False, False), (300, True, False), (300, False, True)])
def test_pinned_glm_binding_survives_worker_restart(tmp_path, monkeypatch, dpi, band, corrupt):
    doc = written_cny_contract("83000.00", "捌万叁仟元整")
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(doc.pdf)
    create_scope(tmp_path / "scope", [pdf], 18765, [0], 10, price_bands=band, dpi=dpi)
    glm = ContractGLM(tmp_path / "scope")
    sizes = []
    title = "6.2.1 本合同总价为人民币（大写）捌万叁仟元整"
    tail = "（￥83,000.00）（含税）"

    async def mock(png, timeout):
        sizes.append(struct.unpack(">II", png[16:24]))
        return reply(title + "\n" + tail)

    def first(page, timeout_s):
        assert page.dpi == dpi
        lines = [title.replace("捌", "损") if band else title, tail]
        return EngineResult(
            "E09",
            "fixture",
            [
                RawObservation("line", text, [(100, y), (900, y), (900, y + 60), (100, y + 60)])
                for y, text in zip([500, 585], lines, strict=True)
            ],
            b"{}",
            "application/json",
            "mock",
            lineage="tesseract",
        )

    monkeypatch.setattr(glm, "_post", mock)
    monkeypatch.setattr("omniocr.engines.contract_glm._memory_available", lambda: True)
    ctx = build_context(tmp_path / "work", profile="authorized-existing", glm=glm)
    app = _make_app(ctx)
    monkeypatch.setattr(ctx.providers["E09"], "version", lambda: "fixture")
    monkeypatch.setattr(ctx.providers["E09"], "recognize", first)
    try:
        with TestClient(create_app(ctx)) as client:
            engines = client.get(
                "/api/v1/engines", headers={"Authorization": "Bearer " + app.a.api_key}
            ).json()["engines"]
            assert next(e for e in engines if e["id"] == "E02")["pinned_dpi"] == dpi
        job = app.submit(
            doc,
            "high-dpi-handoff",
            options={
                "engines": ["E09", "E02"],
                "mode": "audit",
                "native_text": "off",
                "languages": "chi_sim",
                "dpi": dpi,
                "repair": "auto",
                "schema": {"template": "purchase_contract"},
            },
        )
        runner = ctx.runner()
        for _ in range(10):
            assert runner.run_once()
            with ctx.db.tenant_session(app.a.scope) as session:
                row = session.scalar(select(CandidateRow).filter_by(job_id=job.job_id, engine_id="E09"))
                if row:
                    if corrupt:
                        row.data = {**row.data, "text": "合同总价为1元"}
                    break
        else:
            pytest.fail("no OCR rows")
        rec = _result(app, job.job_id, "recognize")
        assert all(len(e["evidence_sha256"]) == 64 for e in rec["engines"]["0"].values())
        ctx.runner().run_until_idle()
        if corrupt:
            with ctx.db.tenant_session(app.a.scope) as session:
                node = session.scalar(select(WorkItem).filter_by(job_id=job.job_id, stage="reconcile"))
                assert node.status == "failed" and node.error_code == "INVALID_HANDOFF"
                assert not session.scalar(select(RevisionRow).filter_by(job_id=job.job_id))
            return
        assert _job(app, job.job_id).status == "succeeded"
        assert len(sizes) == 1
        if band:
            assert 500 <= sizes[0][1] <= 640
            assert len(_result(app, job.job_id, "repair")["price_bands"]) == 1
        else:
            joins = _result(app, job.job_id, "reconcile")["joins"]
            assert next(r for r in joins if r["join_kind"] == "independent_evidence")["accepted"] == [
                "page_text:0"
            ]
    finally:
        ctx.db.dispose()


def test_native_text_and_cpu_use_separate_receipts(tmp_path):
    from omniocr.data_factory.synth import generate

    ctx = build_context(tmp_path / "workspace", profile="cpu")
    app = _make_app(ctx)
    try:
        doc = generate(7801, pages=1)
        job = app.submit(
            doc,
            "native-vs-cpu-receipts",
            options={
                "engines": ["E09"],
                "native_text": "verify",
                "languages": "eng",
                "repair": "off",
                "mode": "audit",
                "dpi": 250,
            },
        )
        ctx.runner().run_until_idle()
        assert _job(app, job.job_id).status in ("succeeded", "partial")
        engines = _result(app, job.job_id, "recognize")["engines"]["0"]
        assert set(engines) == {"E09", "PDF_TEXT"}
        assert len({e["evidence_sha256"] for e in engines.values()}) == 2
        with TestClient(create_app(ctx)) as client:
            trace = client.get(
                "/api/v1/jobs/" + job.job_id + "/trace?detail=operator",
                headers={"Authorization": "Bearer " + app.a.api_key},
            ).json()
            node = next(n for n in trace["nodes"] if n["stage"] == "recognize")
            assert all(s["has_receipt"] for s in node["recognition_sources"])
            assert "evidence_sha256" not in str(node)
    finally:
        ctx.db.dispose()


def test_new_total_navigation_keeps_local_pair_separate_from_automatic_value(tmp_path, monkeypatch):
    from tests.integration.test_glm_price_region import Api, _item, _principal, band_job

    title = "7.4 本合同含税总金额为人民币（大写）叁万零壹元整"
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line=title.replace("叁", "参"),
        response=title + "（￥30,001.00）（含税）",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "gross-review", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item).json()
            assert detail["source_field"]["normalized"] is None
            assert "NUMBER_UNPARSEABLE" in detail["reason_codes"]
            query = {"fields": ["amount"]}
            hit = api.evidence(key, query, item).json()["hits"][0]
            assert hit["price_band"]["status"] == "match"
            assert "price_hint" not in hit
    finally:
        app.ctx.db.dispose()


def test_malformed_amount_preserves_original_and_shows_alternate_band(tmp_path, monkeypatch):
    from tests.integration.test_glm_price_region import Api, _item, _principal, band_job

    title = "4.3 本合同价税合计为人民币（大写）"
    app, job, _, calls = band_job(
        tmp_path,
        monkeypatch,
        first_line="合同总价：12,O00.00元",
        second_line=title + "叁万零壹元整",
        response=title + "叁万零壹元整（￥30,001.00）（含税）",
    )
    try:
        assert len(calls) == 1
        _, key = _principal(app, "alternate-review", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            detail = api.item(key, item)
            data = detail.json()
            assert data["source_field"]["normalized"] is None
            assert "NUMBER_UNPARSEABLE" in data["reason_codes"]
            query = {"fields": ["amount"]}
            receipt = api.evidence(key, query, item).json()
            hits = receipt["hits"]
            (reading,) = [h for h in hits if h.get("price_band")]
            assert reading["atom_id"] != data["atom_id"] and title in reading["text"]
            assert any(h["atom_id"] == data["atom_id"] for h in hits)
            assert reading["price_band"]["status"] == "match"
            assert "price_band" not in api.evidence(key, query).text
            assert (
                api.decide(
                    key, item, detail.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
                ).status_code
                == 422
            )
    finally:
        app.ctx.db.dispose()
