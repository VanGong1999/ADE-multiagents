from contextlib import closing
from io import BytesIO

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.invoice import generate_invoice
from omniocr.data_factory.receipt import purchase_receipt
from omniocr.data_factory.synth import SynthDoc, small_amount_contract

pytestmark = pytest.mark.integration


def merge(*docs):
    buffer = BytesIO()
    with closing(pdfium.PdfDocument.new()) as out:
        for doc in docs:
            with closing(pdfium.PdfDocument(doc.pdf)) as pdf:
                out.import_pages(pdf)
        out.save(buffer)
    return SynthDoc(buffer.getvalue(), {})


def test_mixed_auto_and_manual_revision(tmp_path):
    ctx = build_context(tmp_path / "cpu", profile="cpu")
    app = _make_app(ctx)
    for requested, expected in [("auto", "chi_sim"), ("chi_sim+eng", "chi_sim+eng"), ("eng", "eng")]:
        assert (
            ctx.intake.normalize_options({"auto_template": True, "languages": requested}, app.a.scope)[
                "languages"
            ]
            == expected
        )
    receipt = purchase_receipt(conflict=True)
    contract = small_amount_contract()
    invoice = generate_invoice(340)
    source = [
        (receipt, "purchase_receipt", "total"),
        (contract, "purchase_contract", "amount"),
        (invoice, "vat_invoice", "invoice_no"),
        (merge(receipt, contract), None, "MIXED_DOCUMENT"),
        (merge(receipt, purchase_receipt(seed=5)), None, "MULTIPLE_RECORDS"),
    ]
    jobs = []
    with TestClient(create_app(ctx)) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        for i, (doc, _, _) in enumerate(source):
            res = c.post(
                "/api/v1/jobs",
                headers={**h, "Idempotency-Key": f"auto-test-{i}"},
                files={"file": ("test.pdf", doc.pdf)},
                data={
                    "options": '{"auto_template":true,"native_text":"auto","languages":"auto"}',
                    "batch_key": "mixed-auto-test-01",
                },
            )
            assert res.status_code == 202, res.text
            jobs.append(res.json())
        assert len({j["batch_id"] for j in jobs}) == 1
        ctx.runner().run_until_idle()
        batch = c.get("/api/v1/jobs?include_progress=true&batch_id=" + jobs[0]["batch_id"], headers=h).json()[
            "jobs"
        ]
        summaries = {b["job_id"]: b["template_result"] for b in batch}
        assert summaries[jobs[0]["job_id"]]["label"] == "purchase_receipt"
        assert summaries[jobs[3]["job_id"]]["reason"] == "MIXED_DOCUMENT"
        for j, (_, label, check) in zip(jobs, source, strict=True):
            result = c.get("/api/v1/jobs/" + j["job_id"] + "/result", headers=h).json()
            route = result["template_route"]
            assert route["label"] == label, route
            if label:
                fields = {f["name"]: f for f in result["fields"]}
                assert fields[check]["raw"] and fields[check]["evidence"]
                if check == "total":
                    assert fields[check]["normalized"] is None and "RECEIPT_HOLD" in fields[check]["reasons"]
            else:
                assert route["reason"] == check and result["fields"] == [] and result["partial"]
        mixed = "/api/v1/documents/" + jobs[3]["document_id"] + "/extract"
        body = {"schema": {"template": "purchase_contract"}, "page_index": 1}
        assert c.post(mixed, headers=h, json=body).status_code == 422
        body["revision"] = 1
        assert c.post(mixed, headers=h, json=body | {"page_index": 2}).status_code == 422
        page = c.post(mixed, headers=h, json=body).json()
        assert page["persisted"] is False and page["page_index"] == 1
        assert next(f for f in page["fields"] if f["name"] == "amount")["raw"]
        assert all(e["page_index"] == 1 for f in page["fields"] for e in f["evidence"])
        other = c.post(mixed, headers=h, json=body | {"schema": {"template": "purchase_receipt"}}).json()
        assert not any(f["name"] == "receipt_no" and f["raw"] for f in other["fields"])
        assert not c.get("/api/v1/jobs/" + jobs[3]["job_id"] + "/result", headers=h).json()["fields"]
        path = "/api/v1/jobs/" + jobs[1]["job_id"] + "/rerun"
        h2 = {**h, "Idempotency-Key": "manual-override"}
        assert c.post(path + "?template=unknown", headers=h2).status_code == 409
        r = c.post(path + "?template=purchase_contract", headers=h2)
        assert r.status_code == 202, r.text
        assert c.post(path + "?template=purchase_contract", headers=h2).json()["job_id"] == r.json()["job_id"]
        ctx.runner().run_until_idle()
        new = c.get("/api/v1/jobs/" + r.json()["job_id"] + "/result", headers=h).json()
        assert new["revision"] == 2 and "template_route" not in new and new["fields"]
        old = c.get("/api/v1/jobs/" + jobs[1]["job_id"] + "/result", headers=h).json()
        assert old["revision"] == 1 and old["template_route"]["label"] == "purchase_contract"
    ctx.db.dispose()


def test_multi_page_with_annex_replays(app, tmp_path):
    from omniocr.data_factory.synth import generate
    from omniocr.observability.replay import deterministic_replay

    src = generate(406, pages=3, injection=True)
    job = app.submit(src, "annex-routing", options={"auto_template": True})
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        r = c.get(f"/api/v1/jobs/{job.job_id}/result", headers=h).json()
        assert r["template_route"]["label"] == "purchase_contract", r.get("template_route")
        assert [p["continuation"] for p in r["template_route"]["pages"]] == [False, True, True]
        assert r["fields"]
    assert deterministic_replay(app.ctx, app.a.scope, job.job_id, tmp_path / "auto").equal


def test_resolution_preset_respects_language_engine_and_explicit_choice(tmp_path):
    from omniocr.intake.service import OptionsRejected

    ctx = build_context(tmp_path / "dpi", profile="cpu")
    app = _make_app(ctx)

    def resolution(**options):
        config = {"dpi": "auto", "languages": "auto", "auto_template": True, **options}
        return ctx.intake.normalize_options(config, app.a.scope)["dpi"]

    try:
        assert resolution() == 250
        assert resolution(auto_template=False, schema={"template": "purchase_receipt"}) == 250
        assert resolution(auto_template=False, schema={"template": "purchase_contract"}) == 200
        assert resolution(languages="eng") == 200
        assert resolution(languages="chi_sim+eng") == 200
        assert resolution(high_res_roi=True) == 200
        assert resolution(dpi="300") == 300
        assert resolution(dpi=200) == 200
        for value in ([], None, True, "400.0", 401, 72.7):
            with pytest.raises(OptionsRejected):
                resolution(dpi=value)
    finally:
        ctx.db.dispose()
