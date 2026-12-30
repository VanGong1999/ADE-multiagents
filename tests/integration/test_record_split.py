"""Real PDF evidence survives split, duplicate records, reviews and repeat submissions."""

import io
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_auto_templates import merge
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import generate, small_amount_contract
from omniocr.observability.replay import deterministic_replay, trace_replay
from omniocr.sdk import Client
from omniocr.storage.models import Invocation, WorkItem

pytestmark = pytest.mark.integration


def test_pinned_split_two_receipts_and_contract(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    doc = merge(purchase_receipt(conflict=True), purchase_receipt(seed=6), small_amount_contract())
    base = app.submit(doc, "split-mixed", options={"auto_template": True, "native_text": "auto"})
    ctx.runner().run_until_idle()
    with TestClient(create_app(ctx)) as c:
        sdk = Client(str(c.base_url), app.a.api_key, http=c)
        old = sdk.result(base.job_id)
        assert old["partial"] and not old["fields"]
        ranges = [
            {"start": i, "end": i + 1, "template": t}
            for i, t in enumerate(["purchase_receipt", "purchase_receipt", "purchase_contract"])
        ]
        body = dict(revision=old["revision"], revision_sha256=old["revision_sha256"], ranges=ranges)
        url = f"/api/v1/documents/{base.document_id}/split"
        h = {**_h(app.a.api_key), "Idempotency-Key": "mixed-confirm"}
        assert c.post(url, json=body | {"ranges": ranges[:2]}, headers=h).status_code == 422
        assert c.post(url, json=body | {"revision_sha256": "f" * 64}, headers=h).status_code == 409
        res = sdk.split(base.document_id, idempotency_key="mixed-confirm", **body)
        job = res["job_id"]
        ctx.runner().run_until_idle()
        assert c.post(url, json=body, headers=h).json()["job_id"] == job
        assert c.post(url, json=body, headers={**h, "Idempotency-Key": "stale"}).status_code == 409
        result = sdk.result(job)
        assert result["revision"] == 2 and result["split"]["source_revision"] == 1
        assert not trace_replay(ctx, app.a.scope, job)["unavailable"]
        replay = deterministic_replay(ctx, app.a.scope, job, tmp_path / "replay")
        assert replay.equal and replay.served == 0
        assert result["page_artifacts"] == old["page_artifacts"]
        assert sdk.result(base.job_id) == old
        assert not result["partial"]
        fields = {f["name"]: f for f in result["fields"]}
        assert fields["records[0].receipt_no"]["raw"] == "CG-30001"
        assert fields["records[1].receipt_no"]["raw"] == "CG-30007"
        assert fields["records[2].contract_no"]["raw"] == "HT-2026-1234"
        assert fields["records[0].total"]["normalized"] is None
        assert "RECEIPT_HOLD" in fields["records[0].total"]["reasons"]
        assert fields["records[1].total"]["normalized"]
        for f in fields.values():
            for e in f["evidence"]:
                assert e["revision"] == 2 and f["name"].startswith(f"records[{e['page_index']}].")
            for dep in (f.get("derivation") or {}).get("inputs", []):
                assert dep in fields and dep.split(".")[0] == f["name"].split(".")[0]
        with ctx.db.tenant_session(app.a.scope) as s:
            assert set(s.scalars(select(WorkItem.stage).where(WorkItem.job_id == job))) == {
                "extract",
                "verify",
                "finalize",
            }
            assert set(s.scalars(select(Invocation.tool).where(Invocation.job_id == job))) == {
                "extract.fields"
            }
        packed = sdk.export_batch([job], workbook_locale="zh-CN", require_latest=True)
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            book = openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx")))
            header, *rows = book["行项目"].values
            assert len(rows) == 6
            for idx, row in enumerate(rows):
                values = dict(zip(header, row, strict=True))
                number, line = divmod(idx, 3)
                prefix = f"records[{number}].line_items[{line}]"
                assert values["字段前缀"] == prefix
                assert values["单据序号"] == str(number + 1)
                assert values["行序号"] == str(line + 1)
                assert values["来源页"] == str(number + 1)
                for key in ("name", "quantity", "unit_price", "amount"):
                    column = next(k for k in values if k.startswith(key + " · "))
                    assert values[column] == fields[prefix + "." + key]["normalized"]
            record_header, held, valid, _ = book["分段单据"].values
            total = next(i for i, k in enumerate(record_header) if k.startswith("total · "))
            assert not held[total] and valid[total] == fields["records[1].total"]["normalized"]
        api = Api(c, base.document_id)
        _, key = _principal(app, "independent-review", {"reviewer"})
        item = _item(app, job, "field:records[0].total")
        proof = api.evidence(key, {"fields": ["records[0].total"]}, item)
        assert proof.status_code == 200, proof.text
        assert all(hit["page_index"] == 0 for hit in proof.json()["hits"])
        missing = _item(app, job, "field:records[2].party_a")
        foreign = api.evidence(key, {"fields": ["records[2].party_a"], "pages": [0]}, missing)
        assert foreign.status_code in (403, 422) or not foreign.json()["hits"]
    ctx.db.dispose()


def test_partial_split_and_stale_commits(app):
    base = app.submit(generate(777, pages=2), "original", options={})
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        sdk = Client(str(c.base_url), app.a.api_key, http=c)
        doc = sdk.result(base.job_id)
        body = dict(
            revision=1,
            revision_sha256=doc["revision_sha256"],
            ranges=[
                {"start": 0, "end": 1, "template": "purchase_contract"},
                {"start": 1, "end": 2, "template": None},
            ],
        )
        jobs = [sdk.split(base.document_id, **body)["job_id"] for _ in range(2)]
        app.ctx.runner().run_until_idle()
        all_jobs = [c.get(f"/api/v1/jobs/{j}", headers=_h(app.a.api_key)).json() for j in jobs]
        assert sorted(r["status"] for r in all_jobs) == ["failed", "partial"], all_jobs
        assert next(r["error_code"] for r in all_jobs if r["status"] == "failed") == "STALE_SPLIT"
        saved = sdk.result(next(r["job_id"] for r in all_jobs if r["status"] == "partial"))
        assert saved["split"]["ranges"][1]["fields"] == 0
        assert saved["fields"] and all(f["name"].startswith("records[0].") for f in saved["fields"])


def test_compare_matches_same_pages_across_renumbered_records(app):
    original = app.submit(generate(71933, pages=3), "long")
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        sdk = Client(str(c.base_url), app.a.api_key, http=c)
        doc = sdk.result(original.job_id)
        for ranges in [
            [(0, 2, None), (2, 3, "purchase_contract")],
            [(0, 1, "purchase_contract"), (1, 2, None), (2, 3, "purchase_contract")],
            [(0, 1, None), (1, 2, "purchase_contract"), (2, 3, "purchase_contract")],
        ]:
            job = sdk.split(
                original.document_id,
                revision=doc["revision"],
                revision_sha256=doc["revision_sha256"],
                ranges=[dict(start=start, end=end, template=t) for start, end, t in ranges],
            )
            app.ctx.runner().run_until_idle()
            doc = sdk.result(job["job_id"])
        url = f"/api/v1/documents/{original.document_id}"
        headers = _h(app.a.api_key)
        revisions = c.get(url + "/inspect", headers=headers).json()["revisions"]
        assert revisions[0]["job_id"] == original.job_id and revisions[-1]["job_id"] == job["job_id"]
        moved = c.get(url + "/compare?base=2&other=3", headers=headers).json()
        assert moved["records"]["base"][1] == dict(start=2, end=3, template="purchase_contract")
        assert len(moved["field_changes"]) == 6
        assert all(
            ch["field"].startswith("records[0].") and ch["change"] == "added" for ch in moved["field_changes"]
        )
        different = c.get(url + "/compare?base=3&other=4", headers=headers).json()
        assert len(different["field_changes"]) == 12
        for change in different["field_changes"]:
            assert change["change"] == ("removed" if change["field"].startswith("records[0]") else "added")


def test_short_receipts_keep_per_page_totals_after_confirmation(app):
    source = generate(16, pages=2)
    amounts = ["150.00", "250.00"]
    for page, amount in zip(source.ground_truth["pages"], amounts, strict=True):
        lines = page["lines"]
        del lines[3:]
        for line, text in zip(lines, ["RECEIPT", "Item 1", "Total " + amount], strict=True):
            line["text"] = text
    base = app.submit(source, "short-receipts", options={"auto_template": True})
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        sdk = Client(str(c.base_url), app.a.api_key, http=c)
        doc = sdk.result(base.job_id)
        route = doc["template_route"]
        assert not doc["fields"] and route["reason"] == "MULTIPLE_RECORDS"
        ranges = [
            {"start": i, "end": i + 1, "template": vote["label"]} for i, vote in enumerate(route["pages"])
        ]
        res = sdk.split(base.document_id, revision=1, revision_sha256=doc["revision_sha256"], ranges=ranges)
        app.ctx.runner().run_until_idle()
        saved = sdk.result(res["job_id"])
        assert saved["page_artifacts"] == doc["page_artifacts"]
        fields = {f["path"]: f for f in saved["fields"]}
        for i, amount in enumerate(amounts):
            f = fields[f"records[{i}].total"]
            assert f["raw"] == amount and f["normalized"] is None and f["unit"] is None
            assert "RECEIPT_HOLD" in f["reasons"]
            (citation,) = f["evidence"]
            assert citation["page_index"] == i and citation["polygon"]
