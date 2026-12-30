"""New decimal and integer handoffs through two page engines and the regional worker."""

from io import BytesIO
from zipfile import ZipFile

import openpyxl
import pytest
from fastapi.testclient import TestClient
from tests.integration.test_gross_handoff import _gross_job
from tests.integration.test_review_handoff import Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.storage.models import CandidateRow

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["integer", "decimal", "stale"])
def test_ungrouped_scan_approval_and_export(tmp_path, monkeypatch, mode):
    cents = mode != "integer"
    words = "陆万贰仟玖佰壹拾伍元" + ("陆角伍分" if cents else "整")
    expected = "62915.65" if cents else "62915.00"
    top = "3.1 本合同价格为人民币（大写）" + words + "（￥62"
    tail = "915.65" if cents else "915"
    with _gross_job(tmp_path, monkeypatch, aligned=True, printed_rows=(top, tail + "）（含税）")) as (
        app,
        job,
        band,
    ):
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)

            def result(view):
                data = client.get(
                    f"/api/v1/jobs/{job.job_id}/result", params={"view": view}, headers=_h(app.a.api_key)
                ).json()
                return data, next(f for f in data["fields"] if f["name"] == "amount")

            _, before = result("extracted")
            assert before["normalized"] is None
            for n in range(2):
                _, key = _principal(app, "check-lines-" + str(n), {"reviewer"})
                etag = api.item(key, item).headers["ETag"]
                ids = [band["atom_id"]]
                view = api.evidence(key, {"atoms": ids, "adjacent": 2, "pages": [0]}, item).json()
                hit = next(h for h in view["hits"] if h["atom_id"] == ids[0])
                assert hit["split_check"].get("selectable"), hit
                assert "amount_pair" not in view
                ids.append(hit["split_check"]["next_atom"])
                pinned = api.evidence(key, {"required": ids}, item).json()
                pair = pinned["amount_pair"]
                assert pair["value"] == expected and pair["verification"] == "cross_checked"
                assert pair["engines"] == ["E09", "E10"]
                assert pinned["hits"][0]["price_band"]["comparison_rows"]["status"] == "same_digits"
                if mode == "stale":
                    with app.ctx.db.tenant_session(app.a.scope) as session:
                        c = session.get(CandidateRow, band["candidate_ids"][-1])
                        c.data = {**c.data, "text": "915.85）（含税）"}
                saved = api.decide(
                    key, item, etag, decision="correct", value=expected, receipt_id=pinned["receipt_id"]
                )
                if mode == "stale":
                    assert saved.status_code == 409
                    assert result("reviewed")[1] == before
                    return
                assert saved.status_code == 201, saved.text
                assert saved.json()["status"] == ("resolved" if n else "awaiting_second_review")
                if not n:
                    assert result("reviewed")[1] == before
            doc, approved = result("reviewed")
            assert approved["normalized"] == expected and approved["provenance"]["kind"] == "human_review"
            assert result("extracted")[1] == before
            refs = [*approved["evidence"], approved["review"]["amount_pair"]["words_citation"]]
            assert [doc["document"]["text"][slice(*r["text_span"])] for r in refs] == ["￥62", tail, words]
            archive = client.post(
                "/api/v1/exports/batch",
                headers=_h(app.a.api_key),
                json={"job_ids": [job.job_id], "format": "json", "workbook_locale": "zh-CN"},
            )
            with ZipFile(BytesIO(archive.content)) as z:
                sheet = openpyxl.load_workbook(BytesIO(z.read("summary.xlsx")))["证据定位"]
                loc = {r[3]: r[5] for r in sheet.values if r[2] == "amount"}
                assert [loc[k] for k in ("小写首段", "小写续行", "大写金额")] == [*ids, ids[0]]
