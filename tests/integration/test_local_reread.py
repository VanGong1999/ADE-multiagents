"""Alternate OCR over an immutable source. No model downloads during tests."""

import os
import shutil

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.observability.deadletter import local_ocr_targets
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


def test_mock_cannot_switch_to_local_engine(app):
    job = app.submit(generate(841), "mock")
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx), headers={"Authorization": "Bearer " + app.a.api_key}) as http:
        url = "/api/v1/jobs/" + job.job_id
        assert "local_ocr" not in http.get(url + "/result").json()
        res = http.post(url + "/local-ocr", json={"engine": "E04"}, headers={"Idempotency-Key": "change"})
        assert res.status_code == 409 and res.json()["code"] == "INVALID_OCR_SOURCE"


@pytest.mark.skipif(not os.environ.get("OMNIOCR_PADDLE_DIR"), reason="Requires local PP-OCRv5")
def test_alternate_engine_reprocesses_original_only_once(tmp_path, db, monkeypatch):
    if not os.environ.get("OMNIOCR_MINERU4_DIR") and not shutil.which("tesseract"):
        pytest.skip("Requires an alternate local CPU engine")
    ctx = build_context(tmp_path / "ocr", profile="cpu", dsn=db.dsn, app_role=db.app_role)
    try:
        app = _make_app(ctx)
        doc = generate(841)
        opts = {
            "engines": ["E04"],
            "native_text": "auto",
            "schema": {"template": "purchase_contract"},
            "deskew": True,
            "auto_orient": True,
            "dpi": 200,
        }
        job = app.submit(doc, "initial", options=opts)
        ctx.runner().run_until_idle()
        with TestClient(create_app(ctx), headers={"Authorization": "Bearer " + app.a.api_key}) as http:
            sdk = Client(str(http.base_url), app.a.api_key, http=http)
            original = sdk.result(job.job_id)
            assert {c["engine_id"] for c in original["document"]["candidates"]} == {"PDF_TEXT"}
            choices = {v["id"] for v in original["local_ocr"]["targets"]}
            engine = "E01" if os.environ.get("OMNIOCR_MINERU4_DIR") else "E09"
            assert engine in choices and "E04" not in choices
            assert "E01" not in {e["id"] for e in local_ocr_targets(ctx, ["E04"], largest_page=12000001)}
            assert local_ocr_targets(ctx, ["E04", "E09"], largest_page=100) == []
            url = "/api/v1/jobs/" + job.job_id + "/local-ocr"

            def submit(payload, key="p1", who=app.a.api_key):
                return http.post(
                    url, json=payload, headers={"Authorization": "Bearer " + who, "Idempotency-Key": key}
                )

            payload = {"engine": engine}
            assert http.post(url, json=payload).status_code == 422
            assert submit({"engine": "E02"}).status_code == 422
            assert submit({"engine": engine, "native_text": "auto"}).status_code == 422
            assert submit({"engine": "E04"}).status_code == 409
            assert submit(payload, who=app.b.api_key).status_code == 404
            _, viewer = _principal(app, "review only", {"reviewer"})
            assert submit(payload, who=viewer).status_code == 403
            metadata = f"/api/v1/jobs/{job.job_id}/result?projection=local_ocr"
            assert http.get(metadata, headers={"Authorization": "Bearer " + viewer}).status_code == 403
            assert http.get(metadata).json() == {
                "job_id": job.job_id,
                "document_id": job.document_id,
                "revision": original["revision"],
                "pages": len(original["document"]["pages"]),
                "local_ocr": original["local_ocr"],
            }
            if engine == "E01":
                with monkeypatch.context() as m:
                    m.setattr(ctx.intake, "_mineru_ready", lambda: False)
                    refused = submit(payload)
                    assert refused.status_code == 429
                    assert refused.json()["code"] == "MINERU_MEMORY_PRESSURE"
                    assert refused.json()["retryable"] and int(refused.headers["Retry-After"]) > 0
                    assert sdk.result(job.job_id) == original
            new = sdk.reread_local(job.job_id, engine, idempotency_key="p1")
            assert new["rerun_of"] == job.job_id and not new["replayed"]
            recovery = {"Idempotency-Key": "p1"}
            saved = http.get(metadata, headers=recovery).json()
            assert saved["accepted"] == {"job_id": new["job_id"], "engine": engine}
            assert "accepted" not in http.get(metadata).json()
            assert "accepted" not in http.get(metadata, headers={"Idempotency-Key": "not-sent"}).json()
            _, colleague = _principal(app, "another-operator", {"operator"})
            assert (
                "accepted"
                not in http.get(metadata, headers={**recovery, "Authorization": "Bearer " + colleague}).json()
            )
            with monkeypatch.context() as m:
                if engine == "E01":
                    m.setattr(ctx.intake, "_mineru_ready", lambda: False)
                again = submit(payload)
            assert again.status_code == 200 and again.json()["job_id"] == new["job_id"]
            busy = submit(payload, "busy")
            assert busy.status_code == 409 and busy.json()["code"] == "OCR_IN_PROGRESS"
            ctx.runner().run_until_idle()
            result = sdk.result(new["job_id"])
            assert result["status"] == "succeeded" and result["revision"] == original["revision"] + 1
            assert result["document_id"] == original["document_id"]
            assert sdk.result(job.job_id) == original
            assert http.get(metadata, headers=recovery).json()["accepted"] == saved["accepted"]
            other_url = f"/api/v1/jobs/{new['job_id']}/result?projection=local_ocr"
            assert "accepted" not in http.get(other_url, headers=recovery).json()
            assert result["document"]["source_sha256"] == doc.sha256
            assert {c["engine_id"] for c in result["document"]["candidates"]} == {engine}
            assert result["document"]["pages"][0]["deskew"]
            assert result["document"]["pages"][0]["orientation"]
            fields = {f["name"]: f for f in result["fields"]}
            assert fields["contract_no"]["normalized"] == doc.ground_truth["fields"]["contract_no"]
            assert fields["contract_no"]["evidence"][0]["polygon"]
            assert fields["amount"]["disposition"] != "accepted"
            cmp = http.get(f"/api/v1/documents/{job.document_id}/compare?base=1&other=2").json()["readings"]
            assert [r["id"] for r in cmp["base"]] == ["PDF_TEXT"]
            assert [r["id"] for r in cmp["other"]] == [engine]
            assert sum(cmp["counts"].values()) == len(fields)
            assert submit(payload).json()["job_id"] == new["job_id"]
            stale = submit(payload, "new-key")
            assert stale.status_code == 409 and stale.json()["code"] == "STALE_LOCAL_OCR"
    finally:
        ctx.db.dispose()


@pytest.mark.skipif(not os.environ.get("OMNIOCR_MINERU4_DIR"), reason="Requires local MinerU")
def test_low_memory_rejects_new_upload_without_orphans_and_replays_existing_key(tmp_path, db, monkeypatch):
    ctx = build_context(tmp_path / "ocr", profile="cpu", dsn=db.dsn, app_role=db.app_role)
    try:
        app = _make_app(ctx)
        doc = generate(841)
        with TestClient(create_app(ctx), headers={"Authorization": "Bearer " + app.a.api_key}) as http:

            def upload(key):
                return http.post(
                    "/api/v1/jobs",
                    headers={"Idempotency-Key": key},
                    files={"file": ("example.pdf", doc.pdf, "application/pdf")},
                    data={"options": '{"engines":["E01"],"native_text":"off"}'},
                )

            def artifacts():
                return {p for p in (ctx.var_dir / "artifacts").rglob("*") if p.is_file()}

            assert ctx.intake._mineru_ready == ctx.providers["E01"].memory_ready
            monkeypatch.setattr(ctx.intake, "_mineru_ready", lambda: False)
            before = artifacts()
            refused = upload("first")
            assert refused.status_code == 429 and refused.json()["code"] == "MINERU_MEMORY_PRESSURE"
            assert artifacts() == before
            assert not http.get("/api/v1/jobs").json()["jobs"]
            monkeypatch.setattr(ctx.intake, "_mineru_ready", lambda: True)
            accepted = upload("first")
            assert accepted.status_code == 202
            monkeypatch.setattr(ctx.intake, "_mineru_ready", lambda: False)
            again = upload("first")
            assert again.status_code == 200 and again.json()["job_id"] == accepted.json()["job_id"]
            assert upload("second").status_code == 429
            assert len(http.get("/api/v1/jobs").json()["jobs"]) == 1
    finally:
        ctx.db.dispose()


@pytest.mark.skipif(
    not all(os.environ.get(k) for k in ("OMNIOCR_PADDLE_DIR", "OMNIOCR_MINERU4_DIR")),
    reason="Requires PP-OCRv5 and MinerU on this machine",
)
def test_two_ocr_readings_crosscheck_the_same_source(tmp_path, db):
    ctx = build_context(tmp_path / "cross", profile="cpu", dsn=db.dsn, app_role=db.app_role)
    try:
        app = _make_app(ctx)
        doc = generate(841)
        source = app.submit(doc, "pp-first", options={"engines": ["E04"], "native_text": "off", "dpi": 200})
        ctx.runner().run_until_idle()
        with TestClient(create_app(ctx), headers={"Authorization": "Bearer " + app.a.api_key}) as http:
            sdk = Client(str(http.base_url), app.a.api_key, http=http)
            first = sdk.result(source.job_id)
            second_job = sdk.reread_local(source.job_id, "E01", idempotency_key="mineru-second")
            ctx.runner().run_until_idle()
            second = sdk.result(second_job["job_id"])
            assert first["document"]["source_sha256"] == second["document"]["source_sha256"] == doc.sha256
            url = f"/api/v1/documents/{source.document_id}/compare?base=1&other=2"
            response = http.get(url)
            assert response.status_code == 200
            check = response.json()["readings"]["crosscheck"]
            assert check["status"] == "compared" and check["omitted"] == 0
            assert len(check["pages"]) == len(first["document"]["pages"]) > 0
            for row in check["pages"]:
                assert row["engines"] == [["E04"], ["E01"]]
                assert row["status"] in {"digits", "different", "same", "spacing"}
                for key, result in [("base", first), ("other", second)]:
                    hit = row[key]
                    atoms = result["document"]["pages"][row["page_index"]]["atoms"]
                    atom = next(a for a in atoms if a["atom_id"] == hit["atom_id"])
                    assert hit["excerpt"] in atom["text"] and atom["polygon"]
            assert first == sdk.result(source.job_id)
    finally:
        ctx.db.dispose()
