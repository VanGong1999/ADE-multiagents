"""A missing digit next to a currency sign cannot silently become a confirmed amount."""

import io
import shutil
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import small_amount_contract
from omniocr.domain.amount import DIGIT_ALERT

pytestmark = pytest.mark.integration

# These cases exercise Tesseract-specific digit errors even when Paddle is installed.


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_missing_digit_on_small_contract_requires_correction(tmp_path, monkeypatch):
    from omniocr.exports.service import ExportService

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = small_amount_contract()
    job = app.submit(
        doc,
        "digit-check",
        options={
            "engines": ["E09"],
            "native_text": "off",
            "dpi": 200,
            "schema": {"template": "purchase_contract"},
            "languages": "auto",
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        url = f"/api/v1/jobs/{job.job_id}/result"
        result = c.get(url, headers=_h(app.a.api_key)).json()
        field = next(f for f in result["fields"] if f["name"] == "amount")
        assert DIGIT_ALERT in field["reasons"], (field, result["document"]["text"])
        assert field["raw"].endswith("35,788.40") and field["normalized"] is None
        assert field["disposition"] == "needs_review"
        headers = _h(app.a.api_key)
        base = f"/api/v1/documents/{job.document_id}"
        schema = {"template": "purchase_contract"}
        again = c.post(f"{base}/extract", headers=headers, json={"schema": schema})
        assert again.status_code == 200, again.text
        amount = next(f for f in again.json()["fields"] if f["name"] == "amount")
        assert DIGIT_ALERT in amount["reasons"] and amount["normalized"] is None
        export = c.post(f"{base}/exports", headers=headers, json={"format": "xlsx"})
        assert export.status_code == 201, export.text
        data = c.get(export.json()["download_url"], headers=headers)
        workbook = openpyxl.load_workbook(io.BytesIO(data.content))
        row = next(r for r in workbook["fields"].values if r[0] == "amount")
        assert row[1] == field["raw"] and not row[2] and DIGIT_ALERT in row[6]
        report = c.get(f"/api/v1/jobs/{job.job_id}/repairs", headers=headers).json()["machine"]
        proposals = [a for a in report["attempts"] if a["status"] == "proposed"]
        assert len(proposals) == 1, report
        assert proposals[0]["params"] == {"engine": "E09", "layout": "amount"}
        assert proposals[0]["reason"] == "amount_review_only"
        assert not report["repaired_revision_used"]
        item = _item(app, job.job_id, "field:amount")
        api = Api(c, job.document_id)

        def jobs(stage):
            return c.get(
                "/api/v1/jobs",
                params={"job_id": job.job_id, "include_review_counts": True, "amount_review": stage},
                headers=headers,
            ).json()["jobs"]

        def assert_summary(status, effective):
            response = c.post(
                "/api/v1/exports/batch",
                headers=headers,
                json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
            )
            assert response.status_code == 200, response.text
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                book = openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx")))
            detail = next(r for r in book["字段明细"].values if r[2] == "amount")
            assert detail[3] == status and (detail[4] or None) == effective and detail[5] == field["raw"]
            assert bool(detail[15]) == bool(effective)
            assert detail[16].startswith(f"#/jobs/{job.job_id}/field/") and detail[16].endswith("/amount")
            overview = list(book["批次总览"].values)
            index = next(i for i, n in enumerate(overview[0]) if n.startswith("amount · "))
            assert (overview[1][index] or None) == effective and overview[1][index + 1] == status
            assert any(r[2] == "field:amount" for r in book["待审核"].values) == (not effective)
            refs = [r for r in book["证据定位"].values if r[2] == "amount"]
            assert any(r[4] == "1" and r[5] == field["evidence"][0]["atom_id"] for r in refs)
            if effective:
                assert any(r[3] == "原始引用" for r in refs)
            else:
                assert all(cell.value != "135788.40" for sheet in book for row in sheet for cell in row)

        assert_summary("待处理", None)
        assert not jobs("second") and not jobs("closed")
        assert not c.get(
            "/api/v1/jobs", params={"amount_review": "pending"}, headers=_h(app.b.api_key)
        ).json()["jobs"]
        for i in (1, 2):
            (summary,) = jobs("pending")
            assert summary["amount_review"] == {"pending": 1, "second": i - 1, "closed": 0}
            assert bool(jobs("second")) == (i == 2)
            rows = c.get(
                "/api/v1/reviews",
                params={"amount_alerts_only": True, "job_id": job.job_id, "status": "pending"},
                headers=headers,
            ).json()["reviews"]
            assert [r["id"] for r in rows] == [item]
            _, key = _principal(app, f"reviewer-{i}", {"reviewer"})
            detail = api.item(key, item)
            assert DIGIT_ALERT in detail.json()["reason_codes"]
            etag = detail.headers["ETag"]
            if i == 1:
                original = ExportService.create

                def claim_during_export(self, *args, **kwargs):
                    row = original(self, *args, **kwargs)
                    claim = c.post(f"/api/v1/reviews/{item}/claim", headers=_h(key, **{"If-Match": etag}))
                    assert claim.status_code == 200
                    return row

                with monkeypatch.context() as patch:
                    patch.setattr(ExportService, "create", claim_during_export)
                    stale = c.post(
                        "/api/v1/exports/batch",
                        headers=headers,
                        json={
                            "format": "json",
                            "job_ids": [job.job_id],
                            "review_snapshots": {job.job_id: summary["review_snapshot"]},
                        },
                    )
                    assert stale.status_code == 409, stale.text
                (summary,) = jobs("pending")
                etag = api.item(key, item).headers["ETag"]
            unscoped = api.evidence(key, {"fields": ["amount"]}).json()
            assert not any("amount_reread" in h for h in unscoped["hits"])
            evidence = api.evidence(key, {"fields": ["amount"]}, item).json()
            suggestions = [h["amount_reread"] for h in evidence["hits"] if h.get("amount_reread")]
            assert len(suggestions) == 1, evidence
            assert suggestions[0]["raw"] == "135,788.40"
            assert suggestions[0]["value"] == "135788.40"
            assert (
                suggestions[0]["polygon"] and suggestions[0]["candidate_id"] in proposals[0]["candidate_ids"]
            )
            receipt = evidence["receipt_id"]
            if i == 1:
                rejected = api.decide(key, item, etag, decision="accept", receipt_id=receipt)
                assert rejected.status_code == 422
            corrected = api.decide(key, item, etag, decision="correct", value="135788.40", receipt_id=receipt)
            assert corrected.status_code == 201, corrected.text
            stale = c.post(
                "/api/v1/exports/batch",
                headers=headers,
                json={
                    "format": "json",
                    "job_ids": [job.job_id],
                    "require_latest": True,
                    "review_snapshots": {job.job_id: summary["review_snapshot"]},
                },
            )
            assert stale.status_code == 409 and "BATCH_CHANGED" in stale.text
            if i == 1:
                assert jobs("pending")[0]["pending_reviews"] == summary["pending_reviews"]
                assert_summary("待第二人复核", None)
        assert_summary("已更正", "135788.40")
        assert not jobs("pending") and not jobs("second")
        (closed,) = jobs("closed")
        assert closed["amount_review"] == {"pending": 0, "second": 0, "closed": 1}
        assert closed["pending_reviews"] > 0  # the missing date remains a separate task
        reviewed = c.get(url, params={"view": "reviewed"}, headers=_h(app.a.api_key)).json()
        assert next(f for f in reviewed["fields"] if f["name"] == "amount")["normalized"] == "135788.40"
    app.ctx.db.dispose()


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_amount_repair_disabled_preserves_hold_without_regional_call(tmp_path):
    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    job = app.submit(
        small_amount_contract(),
        "digit-off",
        options={
            "engines": ["E09"],
            "native_text": "off",
            "dpi": 200,
            "schema": {"template": "purchase_contract"},
            "languages": "auto",
            "repair": "off",
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        headers = _h(app.a.api_key)
        report = c.get(f"/api/v1/jobs/{job.job_id}/repairs", headers=headers).json()["machine"]
        assert report["attempts"] and all(a["action"] == "human_review" for a in report["attempts"])
        item = _item(app, job.job_id, "field:amount")
        api = Api(c, job.document_id)
        _, key = _principal(app, "off-reviewer", {"reviewer"})
        detail = api.item(key, item)
        assert DIGIT_ALERT in detail.json()["reason_codes"]
        assert detail.json()["source_field"]["normalized"] is None
        hits = api.evidence(key, {"fields": ["amount"]}, item).json()["hits"]
        assert hits and not any(h.get("amount_reread") for h in hits)
    app.ctx.db.dispose()


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_withdrawn_digit_candidate_invalidates_only_the_old_comparison(tmp_path):
    from omniocr.pipeline.queue import now
    from omniocr.storage.models import CandidateRow

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    job = app.submit(
        small_amount_contract(),
        "digit-retention",
        options={
            "engines": ["E09"],
            "native_text": "off",
            "dpi": 200,
            "schema": {"template": "purchase_contract"},
            "languages": "auto",
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        item = _item(app, job.job_id, "field:amount")
        api = Api(c, job.document_id)
        _, key = _principal(app, "retention-reviewer", {"reviewer"})
        etag = api.item(key, item).headers["ETag"]
        query = {"fields": ["amount"]}
        old = api.evidence(key, query, item).json()
        candidate = next(h["amount_reread"]["candidate_id"] for h in old["hits"] if h.get("amount_reread"))
        with app.ctx.db.tenant_session(app.a.scope) as s:
            s.get(CandidateRow, candidate).purged_at = now()
        response = api.decide(
            key, item, etag, decision="correct", value="135788.40", receipt_id=old["receipt_id"]
        )
        assert response.status_code == 409 and "EVIDENCE_NOT_OBSERVED" in response.text
        current = api.evidence(key, query, item).json()
        assert old["digest"] != current["digest"]
        assert current["hits"] and not any("amount_reread" in h for h in current["hits"])
        assert (
            api.decide(key, item, etag, decision="reject", receipt_id=current["receipt_id"]).status_code
            == 201
        )
    app.ctx.db.dispose()


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
@pytest.mark.parametrize("mixed", [True, False])
def test_ambiguous_prefix_is_a_scoped_review_proposal(tmp_path, mixed, mac_first_pass, ubuntu_first_pass):
    from tests.integration.test_auto_templates import merge

    from omniocr.data_factory.receipt import purchase_receipt
    from omniocr.data_factory.synth import generate
    from omniocr.pipeline.queue import now
    from omniocr.sdk import Client
    from omniocr.storage.models import CandidateRow

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = generate(60443)
    job = app.submit(
        merge(doc, purchase_receipt(seed=6713)) if mixed else doc,
        "ambiguous",
        options={
            "engines": ["E09"],
            "native_text": "off",
            "auto_template": True,
            "languages": "chi_sim",
            "dpi": 250,
        },
    )
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        sdk = Client(str(c.base_url), app.a.api_key, http=c)
        result = sdk.result(job.job_id)
        current = job.job_id
        if mixed:
            assert not result["fields"]
            current = sdk.split(
                job.document_id,
                idempotency_key="confirm",
                revision=result["revision"],
                revision_sha256=result["revision_sha256"],
                ranges=[
                    dict(start=0, end=1, template="purchase_contract"),
                    dict(start=1, end=2, template="purchase_receipt"),
                ],
            )["job_id"]
            app.ctx.runner().run_until_idle()
            result = sdk.result(current)
        name = "records[0].amount" if mixed else "amount"
        amount = next(f for f in result["fields"] if f["name"] == name)
        if ubuntu_first_pass:
            assert amount["raw"] == "107,340.19"
            assert amount["normalized"] == doc.ground_truth["fields"]["amount"].replace(",", "")
            assert amount["disposition"] == "needs_review"
            assert "AMOUNT_PREFIX_AMBIGUOUS" not in amount["reasons"]
            assert "CRITICAL_FIELD_REQUIRES_REVIEW" in amount["reasons"]
            assert amount["evidence"]
            for ref in amount["evidence"]:
                assert (
                    ref["polygon"] and result["document"]["text"][slice(*ref["text_span"])] == amount["raw"]
                )
            item = _item(app, current, "field:" + name)
            _, key = _principal(app, "check-prefix", {"reviewer"})
            reply = Api(c, job.document_id).evidence(key, {"fields": [name]}, item).json()
            assert not any(h.get("amount_reread") for h in reply["hits"])
            app.ctx.db.dispose()
            return
        expected = "半L07,340.19" if mac_first_pass else "半L107,340.19"
        assert amount["raw"] == expected and amount["normalized"] is None
        assert amount["disposition"] == "needs_review"
        assert amount["evidence"]
        for ref in amount["evidence"]:
            assert ref["polygon"] and result["document"]["text"][slice(*ref["text_span"])] == expected
        assert "AMOUNT_PREFIX_AMBIGUOUS" in amount["reasons"]
        assert DIGIT_ALERT not in amount["reasons"]
        assert "amount_rereads" not in str(result)
        item = _item(app, current, "field:" + name)
        _, key = _principal(app, "check-prefix", {"reviewer"})
        api = Api(c, job.document_id)
        query = {"fields": [name]}
        assert not any(h.get("amount_reread") for h in api.evidence(key, query).json()["hits"])
        reply = api.evidence(key, query, item).json()
        proposals = [h["amount_reread"] for h in reply["hits"] if h.get("amount_reread")]
        assert len(proposals) == 1, reply
        assert proposals[0]["value"] == doc.ground_truth["fields"]["amount"].replace(",", "")
        etag = api.item(key, item).headers["ETag"]
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=reply["receipt_id"]).status_code == 422
        )
        with app.ctx.db.tenant_session(app.a.scope) as s:
            row = s.get(CandidateRow, proposals[0]["candidate_id"])
            assert row.job_id == job.job_id and row.page_index == 0
            row.purged_at = now()
        assert not any(h.get("amount_reread") for h in api.evidence(key, query, item).json()["hits"])
        assert (
            api.decide(
                key,
                item,
                etag,
                decision="correct",
                value=proposals[0]["value"],
                receipt_id=reply["receipt_id"],
            ).status_code
            == 409
        )
    app.ctx.db.dispose()


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="local CPU OCR unavailable")
def test_skewed_currency_prefix_retains_raw_and_suggests_only_in_review(
    tmp_path, mac_first_pass, ubuntu_first_pass
):
    from tools.evaluate_deskew import sample

    from omniocr.data_factory.synth import generate
    from omniocr.sdk import Client

    app = _make_app(build_context(tmp_path / "var", profile="cpu"))
    doc = generate(674025)
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        job = sdk.submit(
            sample(doc.pdf, "jpeg", 8.0),
            filename="scan.jpeg",
            options={
                "deskew": True,
                "dpi": "auto",
                "engines": ["E09"],
                "native_text": "off",
                "auto_template": True,
                "languages": "auto",
            },
        )
        app.ctx.runner().run_until_idle()
        result = sdk.result(job["job_id"])
        amount = next(f for f in result["fields"] if f["name"] == "amount")
        expected = (
            "站L18,169.14" if ubuntu_first_pass else "闻L118,169.14" if mac_first_pass else "站L118,169.14"
        )
        assert amount["raw"] == expected and amount["normalized"] is None
        assert amount["disposition"] == "needs_review"
        assert amount["evidence"]
        for ref in amount["evidence"]:
            assert ref["polygon"] and result["document"]["text"][slice(*ref["text_span"])] == expected
        assert amount["disposition"] == "needs_review" and "AMOUNT_PREFIX_AMBIGUOUS" in amount["reasons"]
        assert "amount_rereads" not in str(result)
        item = _item(app, job["job_id"], "field:amount")
        _, key = _principal(app, "deskew-review", {"reviewer"})
        api = Api(http, job["document_id"])
        query = {"fields": ["amount"]}
        assert not any(h.get("amount_reread") for h in api.evidence(key, query).json()["hits"])
        reply = api.evidence(key, query, item).json()
        proposals = [h["amount_reread"] for h in reply["hits"] if h.get("amount_reread")]
        if ubuntu_first_pass:
            # A missing leading digit changes the suffix. No uncorroborated draft.
            assert proposals == []
        else:
            assert [q["value"] for q in proposals] == [doc.ground_truth["fields"]["amount"].replace(",", "")]
        etag = api.item(key, item).headers["ETag"]
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=reply["receipt_id"]).status_code == 422
        )
    app.ctx.db.dispose()
