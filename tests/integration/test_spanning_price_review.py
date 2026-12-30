"""Original PDF text with upper-case amounts on two lines, including manual review and export."""

import io
import zipfile

import openpyxl
import pytest
from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas
from tests.conftest import _make_app
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import draw_text

pytestmark = pytest.mark.integration


def test_two_sources_required_followed_by_workbook_and_second_decision(tmp_path):
    buf = io.BytesIO()
    pdf = Canvas(buf, pagesize=(610, 510))
    for i, text in enumerate(
        ["金额核对", "3.1 本合同价格为人民币（大写）贰万肆仟伍佰元", "整（￥24,500.00）（含税）"]
    ):
        draw_text(pdf, 55, 410 - i * 26, text, 15)
    pdf.showPage()
    pdf.save()
    buf.seek(0)
    app = _make_app(build_context(tmp_path / "workspace", profile="cpu"))
    try:
        job = app.ctx.intake.submit(
            app.a.scope,
            "lines.pdf",
            buf,
            "lines",
            options={
                "engines": ["E09"],
                "native_text": "auto",
                "schema": {"template": "purchase_contract"},
                "languages": "chi_sim",
                "repair": "off",
                "dpi": 200,
            },
        )
        app.ctx.runner().run_until_idle()
        with TestClient(create_app(app.ctx)) as c:
            h = _h(app.a.api_key)
            item = _item(app, job.job_id, "field:amount")
            route = f"/api/v1/jobs/{job.job_id}/result"
            data = c.get(route, headers=h).json()
            amount = next(f for f in data["fields"] if f["name"] == "amount")
            assert amount["normalized"] == "24500.00" and not amount["alternatives"]
            check = amount["cny_check"]
            assert check["raw"] == "贰万肆仟伍佰元" and check["continuation"]["raw"] == "整"
            api = Api(c, job.document_id)
            for idx in range(2):
                _, key = _principal(app, f"independent-{idx}", {"reviewer"})
                detail = api.item(key, item)
                etag = detail.headers["ETag"]
                assert detail.json()["requires_second_review"]
                fragment = api.evidence(
                    key, {"atoms": [check["continuation"]["citation"]["atom_id"]]}, item
                ).json()
                assert "cny_check" not in fragment
                assert (
                    api.decide(
                        key, item, etag, decision="accept", receipt_id=fragment["receipt_id"]
                    ).status_code
                    == 409
                )
                observed = api.evidence(key, {"fields": ["amount"]}, item).json()
                shown = observed["cny_check"]
                assert shown["status"] == "match" and shown["continuation"]["raw"] == "整"
                assert {shown["words_atom"], shown["continuation"]["atom"], shown["digits_atom"]} <= {
                    hit["atom_id"] for hit in observed["hits"]
                }
                decision = api.decide(key, item, etag, decision="accept", receipt_id=observed["receipt_id"])
                assert decision.status_code == 201, decision.text
                assert decision.json()["status"] == ("awaiting_second_review" if idx == 0 else "resolved")
            archive = c.post(
                "/api/v1/exports/batch",
                headers=h,
                json={"job_ids": [job.job_id], "format": "json", "workbook_locale": "zh-CN"},
            )
            with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                loc = {r[3]: r[5] for r in book["证据定位"].values if r[2] == "amount"}
                assert (
                    loc["大写金额"] == shown["words_atom"]
                    and loc["大写续行"] == shown["continuation"]["atom"]
                )
                assert any("贰万肆仟伍佰元\n整" in row for row in book["字段明细"].values)
    finally:
        app.ctx.db.dispose()


def test_wrapped_numeric_receipt_locates_each_actual_row(tmp_path, monkeypatch):
    from tests.integration.test_fr02_inputs import _result
    from tests.integration.test_mobile_band import run_page

    lead = "2.1 本合同价格为人民币（大写）"
    app, job, sent = run_page(
        tmp_path,
        monkeypatch,
        lead,
        [lead + "叁万零壹元整（￥30,0", "01.00）（含税），其中，不含税人民币贰万元"],
    )
    try:
        band = _result(app, job.job_id, "repair")["price_bands"][0]
        _, key = _principal(app, "pair-locator", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as http:
            api = Api(http, job.document_id)
            seen = api.evidence(key, {"atoms": [band["atom_id"]], "pages": [0], "adjacent": 2}, item).json()
            shown = next(h["price_band"] for h in seen["hits"] if "price_band" in h)
            assert shown["digits"] == "30,0\n01.00" and shown["status"] == "match"
            assert not {"normalized", "first_read"} & shown.keys()
            assert [m["line"] for m in shown["markers"]] == [1, 2]
            assert [m["polygon"][0] for m in shown["markers"]] == [[100, 80], [100, 155]]
            assert (
                http.get(
                    f"/api/v1/reviews/{item}/receipts/{seen['receipt_id']}/bands/0", headers=_h(key)
                ).content
                == sent[0]
            )
    finally:
        app.ctx.db.dispose()
