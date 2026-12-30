"""Run a synthetic CPU batch against the isolated wheel installed by check_preview_package."""

from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from contextlib import closing
from pathlib import Path

import openpyxl  # type: ignore[import-untyped]
import pypdfium2 as pdfium
from fastapi.testclient import TestClient

import omniocr
from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import FONTS, GENERATOR_VERSION, generate, small_amount_contract
from omniocr.domain.amount import DIGIT_ALERT, PREFIX_ALERT
from omniocr.exports.service import verify_zip
from omniocr.identity.service import IdentityService
from omniocr.sdk import Client, ConflictError


def main() -> None:
    assert Path(omniocr.__file__).is_relative_to(os.environ["PYTHONPATH"])
    if GENERATOR_VERSION != "synth-2" or not all(font.is_file() for font in FONTS.values()):
        raise SystemExit(
            "CPU batch requires reference fonts. Set OMNIOCR_SYNTH_FONT_DIR to the directory "
            "containing dejavu/DejaVuSans.ttf and droid/DroidSansFallbackFull.ttf."
        )
    root = Path.cwd() / "cpu-batch"
    ctx = build_context(root, profile="cpu", dsn=f"sqlite:///{root}/jobs.db")
    ids = IdentityService(ctx.db)
    admin = ids.authenticate(ids.bootstrap("wheel-check").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "local-operator", {"operator"}))
    reviewer = ids.create_api_key(admin, ids.create_principal(admin, "local-reviewer", {"reviewer"}))
    samples = [
        ("采购合同.pdf", generate(88890, pages=2), "purchase_contract", "contract_no", "auto"),
        ("发票.pdf", generate_invoice(88891, rows=3), "vat_invoice", "invoice_no", "chi_sim+eng"),
        ("小字合同.pdf", small_amount_contract(), "purchase_contract", "amount", "auto"),
    ]
    jobs = {}
    files = []
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), key, http=http)

        def receipts(job_id: str) -> dict[str, int]:
            trace = http.get(
                f"/api/v1/jobs/{job_id}/trace?detail=operator", headers={"Authorization": "Bearer " + key}
            )
            assert trace.status_code == 200
            data = trace.json()
            proof = http.post(
                f"/api/v1/jobs/{job_id}/trace/replay", headers={"Authorization": "Bearer " + key}
            )
            assert proof.status_code == 200
            audit = proof.json()
            ocr = [
                c
                for c in data["invocations"]
                if c["tool"] in ("ocr.recognize", "ocr.recognize_roi") and c["state"] == "succeeded"
            ]
            assert not (
                audit["unavailable"]
                or audit["wire_mismatch"]
                or audit["raster_mismatch"]
                or audit["rasters_legacy"]
            )
            assert audit["rasters_verified"] == len(ocr)
            assert audit["rasters_cached"] == sum(c["delivery"] == "cache" for c in ocr)
            manifests = data["context_manifests"]
            assert manifests
            for snapshot in manifests:
                assert snapshot["authorized"] >= snapshot["selected"] >= snapshot["materialized"]
                detail = snapshot["context"]
                assert sum(detail["kinds"].values()) == snapshot["materialized"]
                assert all(0 <= n <= detail["limits"][k] for k, n in detail["usage"].items())
                assert "wire" not in detail and "locator" not in detail
            return {
                "stages": len({m["node_id"] for m in manifests}),
                "raster_inputs_verified": audit["rasters_verified"],
                "cache_reads": audit["rasters_cached"],
                "roi_inputs": sum(c["tool"] == "ocr.recognize_roi" for c in ocr),
                "snapshots": len(manifests),
                "ocr_calls": sum(
                    c["tool"].startswith("ocr.") and c["wire_digest"] is not None for c in data["invocations"]
                ),
            }

        groups = set()
        for name, doc, kind, field, language in samples:
            options: dict[str, object] = {
                "schema": {"template": kind},
                "languages": language,
                "native_text": "off",
                "engines": ["E09"],
            }
            if field == "amount":
                options["dpi"] = 200
            ticket = sdk.submit(doc.pdf, filename=name, options=options, batch_key="installed-batch-0001")
            groups.add(ticket["batch_id"])
            if field == "contract_no":
                parent = ticket["job_id"]
                assert sdk.cancel(parent)["status"] == "cancelled"
                ticket = sdk.rerun(parent, idempotency_key="recover-contract")
                assert ticket["rerun_of"] == parent and ticket["job_id"] != parent and not ticket["replayed"]
                again = sdk.rerun(parent, idempotency_key="recover-contract")
                assert again["job_id"] == ticket["job_id"] and again["replayed"]
            jobs[ticket["job_id"]] = (name, field, doc.ground_truth["fields"][field], language)
        ctx.runner().run_until_idle(max_steps=500)
        assert sdk.job(parent)["status"] == "cancelled"
        assert {j["job_id"] for j in sdk.jobs()} == {*jobs, parent}
        assert len(groups) == 1
        group = groups.pop()
        latest = list(sdk.jobs(batch_id=group, page_size=1, include_steps=True))
        assert {j["job_id"] for j in latest} == set(jobs)
        for job in latest:
            steps = job["progress"]["steps"]
            assert len(steps) == job["progress"]["total"]
            assert any(s["stage"] == "recognize" and s["run_ms"] is not None for s in steps)
        assert {j["job_id"] for j in sdk.jobs(batch_id=group, batch_history=True)} == {*jobs, parent}
        (flagged,) = sdk.jobs(
            batch_id=group, amount_review="pending", include_review_counts=True, page_size=1
        )
        assert jobs[flagged["job_id"]][1] == "amount"
        assert flagged["amount_review"] == {"pending": 1, "second": 0, "closed": 0}
        assert not list(sdk.jobs(batch_id=group, amount_review="second"))
        archive = sdk.export_batch(list(jobs))
        manifest = verify_zip(archive)
        assert [f["job_id"] for f in manifest["files"]] == list(jobs)
        assert manifest["kind"] == "omniocr.batch-export.v1"
        combined = sdk.export_batch(list(jobs), workbook_locale="zh-CN")
        checked = verify_zip(combined)
        assert checked["files"] == manifest["files"] and checked["workbook"]["locale"] == "zh-CN"
        with zipfile.ZipFile(io.BytesIO(combined)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
        overview = list(book["批次总览"].values)
        details = list(book["字段明细"].values)
        evidence = list(book["证据定位"].values)
        assert [r[1] for r in overview[1:]] == [s[0] for s in samples]
        assert any("漏位" in r[4] and DIGIT_ALERT in r[5] for r in list(book["待审核"].values))
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            for entry in manifest["files"]:
                jid = entry["job_id"]
                name, field, truth, language = jobs[jid]
                result = sdk.result(jid)
                resolved = result["verification"]["drift"]["features"]["language"]
                assert resolved == ("chi_sim" if language == "auto" else language)
                exported = json.loads(z.read(entry["path"]))
                assert name == entry["source_filename"] and result["fields"] == exported["fields"]
                observed = next(v for v in result["fields"] if v["name"] == field)
                assert observed["evidence"]
                row = next(r for r in details if r[1:3] == (name, field))
                assert row[4:6] == (observed["normalized"] or "", observed["raw"])
                assert any(
                    r[1:3] == (name, field) and r[5] == observed["evidence"][0]["atom_id"] for r in evidence
                )
                if field == "amount":
                    assert observed["normalized"] is None and DIGIT_ALERT in observed["reasons"]
                    assert observed["raw"].endswith("35,788.40") and observed["disposition"] == "needs_review"
                    assert truth not in json.dumps(exported["fields"])
                    headers = {"Authorization": "Bearer " + reviewer}
                    review = http.get(f"/api/v1/jobs/{jid}/repairs", headers=headers).json()
                    item = next(i for i in review["human_review_queue"] if DIGIT_ALERT in i["reason_codes"])
                    doc_id = result["document"]["document_id"]
                    receipt = http.post(
                        f"/api/v1/documents/{doc_id}/evidence/query",
                        headers=headers,
                        json={"review_item_id": item["review_id"], "query": {"fields": ["amount"]}},
                    ).json()
                    proposals = [h["amount_reread"] for h in receipt["hits"] if "amount_reread" in h]
                    assert len(proposals) == 1 and proposals[0]["value"] == truth
                    check = {"amount_held_in_export": True, "review_only_proposal_matches_truth": True}
                else:
                    assert observed["normalized"] == truth
                    check = {"identity_matches_truth": True}
                files.append(
                    {
                        "file": name,
                        "receipts": receipts(jid),
                        "requested_language": language,
                        "resolved_language": resolved,
                        "pages": len(result["document"]["pages"]),
                        **check,
                        "evidence_refs": len(observed["evidence"]),
                    }
                )
        assert files[2]["receipts"]["roi_inputs"] > 0
        # Verify split reuse in an installed wheel against a pair of same-template PDFs.
        stream = io.BytesIO()
        pair = [purchase_receipt(seed=i) for i in (6713, 6714)]
        with closing(pdfium.PdfDocument.new()) as merged:
            for receipt in pair:
                with closing(pdfium.PdfDocument(receipt.pdf)) as original:
                    merged.import_pages(original)
            merged.save(stream)
        source = sdk.submit(
            stream.getvalue(),
            filename="receipts.pdf",
            options={"auto_template": True, "languages": "auto", "dpi": "auto", "native_text": "off"},
            batch_key="installed-batch-0002",
        )
        ctx.runner().run_until_idle()
        parent_ir = sdk.result(source["job_id"])
        assert parent_ir["partial"] and parent_ir["template_route"]["reason"] == "MULTIPLE_RECORDS"
        assert all(p["render_dpi"] == 250 for p in parent_ir["document"]["pages"])
        split = sdk.split(
            source["document_id"],
            revision=parent_ir["revision"],
            revision_sha256=parent_ir["revision_sha256"],
            ranges=[dict(start=i, end=i + 1, template="purchase_receipt") for i in range(2)],
        )
        ctx.runner().run_until_idle()
        record_job = split["job_id"]
        (current,) = sdk.jobs(batch_id=source["batch_id"], include_steps=True)
        assert current["job_id"] == record_job and current["record_summary"]["records"] == 2
        assert [step["stage"] for step in current["progress"]["steps"]] == ["extract", "verify", "finalize"]
        assert sdk.result(record_job)["page_artifacts"] == parent_ir["page_artifacts"]
        try:
            sdk.export_batch([source["job_id"]], require_latest=True)
        except ConflictError as exc:
            assert exc.code == "BATCH_CHANGED"
        else:
            raise AssertionError("old result unexpectedly exported as current")
        pair_data = sdk.export_batch([record_job], require_latest=True, workbook_locale="en")
        assert verify_zip(pair_data)["files"][0]["revision"] == 2
        with zipfile.ZipFile(io.BytesIO(pair_data)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
        headers, *records = book["Records"].values
        assert len(records) == 2
        for i, record in enumerate(records):
            assert record[4:7] == (str(i + 1),) * 3
            for k in ("receipt_no", "subtotal", "tax_rate", "tax_amount", "total"):
                column = next(j for j, v in enumerate(headers) if v.startswith(k + " · "))
                assert record[column] == pair[i].ground_truth["fields"][k]
        item_header, *lines = book["Line items"].values
        assert len(lines) == 6
        for i, line in enumerate(lines):
            index, row = divmod(i, 3)
            assert line[4] == str(index + 1) == line[8]
            assert line[7] == f"records[{index}].line_items[{row}]"
            for k in ("name", "quantity", "unit_price", "amount"):
                column = next(j for j, v in enumerate(item_header) if v.startswith(k + " · "))
                assert line[column] == pair[index].ground_truth["line_items"][row][k]
        # A merged contract has an unreadable prefix in the original 250 DPI reading.
        # Use the original four-page development packet, with the text layer disabled.
        stream = io.BytesIO()
        contract = generate(60443)
        packet = (
            contract,
            generate_invoice(60443, rows=4),
            purchase_receipt(seed=6717),
            purchase_receipt(seed=6718),
        )
        with closing(pdfium.PdfDocument.new()) as merged:
            for part in packet:
                with closing(pdfium.PdfDocument(part.pdf)) as original:
                    merged.import_pages(original)
            merged.save(stream)
        src = sdk.submit(
            stream.getvalue(),
            filename="mixed.pdf",
            options={"auto_template": True, "languages": "chi_sim", "dpi": 250, "native_text": "off"},
        )
        ctx.runner().run_until_idle()
        before = sdk.result(src["job_id"])
        assert not before["fields"]
        kinds = ["purchase_contract", "vat_invoice", "purchase_receipt", "purchase_receipt"]
        child = sdk.split(
            src["document_id"],
            revision=before["revision"],
            revision_sha256=before["revision_sha256"],
            ranges=[dict(start=i, end=i + 1, template=t) for i, t in enumerate(kinds)],
        )
        ctx.runner().run_until_idle()
        after = sdk.result(child["job_id"])
        assert after["page_artifacts"] == before["page_artifacts"]
        source_receipts = receipts(src["job_id"])
        child_receipts = receipts(child["job_id"])
        assert source_receipts["ocr_calls"] >= 4 and source_receipts["stages"] == 9
        assert child_receipts["raster_inputs_verified"] == 0
        assert child_receipts["ocr_calls"] == 0 and child_receipts["stages"] == 3
        path = "records[0].amount"
        amount = next(f for f in after["fields"] if f["name"] == path)
        assert PREFIX_ALERT in amount["reasons"] and amount["normalized"] is None
        assert "amount_rereads" not in json.dumps(after)
        auth = {"Authorization": "Bearer " + reviewer}
        queue = http.get(
            "/api/v1/reviews",
            headers=auth,
            params={"job_id": child["job_id"], "amount_alerts_only": True, "status": "pending"},
        ).json()
        item = next(r for r in queue["reviews"] if r["target"] == "field:" + path)
        evidence = http.post(
            f"/api/v1/documents/{src['document_id']}/evidence/query",
            headers=auth,
            json={"review_item_id": item["id"], "query": {"fields": [path]}},
        ).json()
        (hit,) = [h for h in evidence["hits"] if h.get("amount_reread")]
        assert hit["page_index"] == 0 and hit["amount_reread"]["polygon"]
        assert hit["amount_reread"]["value"] == contract.ground_truth["fields"]["amount"].replace(",", "")
        with zipfile.ZipFile(
            io.BytesIO(sdk.export_batch([child["job_id"]], require_latest=True, workbook_locale="en"))
        ) as z:
            workbook = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            columns, first, *_ = workbook["Records"].values
            idx = next(i for i, v in enumerate(columns) if v.startswith("amount · "))
            assert not first[idx] and first[idx + 1] == "Open"
            assert any(row[2:4] == ("field:" + path, "Open") for row in workbook["Pending"].values)
        # A page turn changes only the next revision. Keep the old job addressable.
        test_receipt = purchase_receipt(seed=50457)
        sideways = io.BytesIO()
        with closing(pdfium.PdfDocument(test_receipt.pdf)) as document:
            with closing(document[0]) as first_page:
                first_page.set_rotation(90)
            document.save(sideways)
        previous = sdk.submit(
            sideways.getvalue(),
            filename="sideways.pdf",
            options={"native_text": "off", "dpi": "auto", "languages": "auto", "auto_template": True},
        )["job_id"]
        ctx.runner().run_until_idle()
        original_result = sdk.result(previous)
        assert original_result["template_route"]["label"] is None
        corrected = sdk.turn_pages(previous, {0: 270}, idempotency_key="confirm-turn")["job_id"]
        ctx.runner().run_until_idle()
        assert sdk.turn_pages(previous, {0: 270}, idempotency_key="confirm-turn")["job_id"] == corrected
        assert original_result == sdk.result(previous)
        fixed_result = sdk.result(corrected)
        assert fixed_result["revision"] == 2 and fixed_result["template_route"]["label"] == "purchase_receipt"
        corrected_page = fixed_result["document"]["pages"][0]
        assert corrected_page["applied_turn"] == 270
        receipt_total = next(f for f in fixed_result["fields"] if f["name"] == "total")
        assert receipt_total["normalized"] == test_receipt.ground_truth["fields"]["total"].replace(",", "")
        assert receipt_total["evidence"] and all(e["page_index"] == 0 for e in receipt_total["evidence"])
        auto_job = sdk.submit(
            sideways.getvalue(),
            filename="automatic.pdf",
            options={
                "native_text": "off",
                "auto_template": True,
                "auto_orient": True,
                "languages": "auto",
                "dpi": "auto",
            },
        )["job_id"]
        ctx.runner().run_until_idle()
        automatic = sdk.result(auto_job)
        auto_page = automatic["document"]["pages"][0]
        assert (
            auto_page["orientation"]["original_sha256"]
            == original_result["document"]["pages"][0]["render_sha256"]
        )
        assert auto_page["applied_turn"] == 270 and auto_page["orientation"]["clockwise"] == 270
        assert automatic["orientation_summary"] == {"checked": 1, "corrected": 1, "unresolved": 0}
        assert automatic["template_route"]["label"] == "purchase_receipt"
        total = next(f for f in automatic["fields"] if f["name"] == "total")
        assert total["normalized"] == receipt_total["normalized"]
        assert total["evidence"] and all(e["page_index"] == 0 and e["polygon"] for e in total["evidence"])
    ctx.db.dispose()
    print(
        json.dumps(
            {
                "scope": "installed wheel, local CPU, synthetic only, native text disabled",
                "files": files,
                "cancelled_contract_recovered_once": True,
                "batch_latest_and_history_verified": True,
                "batch_amount_filter_verified": True,
                "batch_workbook_verified": True,
                "batch_steps_verified": True,
                "mixed_receipts": {"source": source_receipts, "split": child_receipts},
                "automatic_direction": dict(
                    applied_turn=auto_page["applied_turn"],
                    method=auto_page["orientation"]["method"],
                    original_preserved=True,
                    total_matched_with_citation=True,
                ),
                "confirmed_direction": dict(
                    original_preserved=True,
                    applied_turn=corrected_page["applied_turn"],
                    repeated_submission_reused=True,
                    total_matched_with_citation=True,
                ),
                "prefix_review": {
                    "source_sha256": hashlib.sha256(stream.getvalue()).hexdigest(),
                    "split_pages": len(packet),
                    "source_pages_reused": True,
                    "proposal_matches_truth": True,
                    "normalized_held": True,
                    "pending_in_workbook": True,
                    "auto_accepted": False,
                },
                "split_workbook": {
                    "source_pages_reused": True,
                    "records": len(records),
                    "rows": len(lines),
                    "stale_export_refused": True,
                    "matched_scalars": 10,
                    "matched_item_cells": 24,
                },
                "sha256": hashlib.sha256(archive).hexdigest(),
                "fixture_fonts": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in FONTS.values()},
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
