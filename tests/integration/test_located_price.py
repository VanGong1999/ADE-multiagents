"""A bad primary read must not hide a separately printed pair on the same page."""

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_gross_handoff import _gross_job
from tests.integration.test_review_handoff import Api, _item, _principal

from omniocr.api.app import create_app

pytestmark = pytest.mark.integration
BAD = "合同总价：12,O00.00元"
FIRST = "3.2 本合同价格为人民币（大写）贰万贰仟叁佰壹拾元整（￥22，3"
REST = "）（含税），其中，不含税人民币贰万元"


@pytest.mark.parametrize(("tail", "status"), [("10", "match"), ("19", "mismatch")])
def test_located_bad_price_shows_exact_lines_for_review(tmp_path, monkeypatch, tail, status):
    rows = [FIRST, tail + REST]
    with _gross_job(tmp_path, monkeypatch, printed_rows=rows, preface=BAD) as (app, job, band):
        _, key = _principal(app, "located-review", {"reviewer"})
        item = _item(app, job.job_id, "field:amount")
        with TestClient(create_app(app.ctx)) as client:
            api = Api(client, job.document_id)
            info = api.item(key, item)
            detail = info.json()
            assert "NUMBER_UNPARSEABLE" in detail["reason_codes"]
            assert detail["source_field"]["normalized"] is None and not detail["missing_source"]
            query = {"fields": ["amount"], "atoms": [detail["atom_id"]]}
            receipt = api.evidence(key, query, item).json()
            by_text = {h["text"]: h for h in receipt["hits"]}
            assert set(by_text) == {BAD, *rows}
            head, end = (by_text[v] for v in rows)
            check = head["split_check"]
            assert check["next_atom"] == end["atom_id"]
            assert check["status"] == status and check["computed"] == "22310.00"
            assert check["head"] == "￥22，3" and check["tail"] == tail
            assert check["page_sources"] == ["E09", "E10"]
            assert not check.get("selectable") and "amount_pair" not in receipt
            assert not any(h.get("price_hint") or h.get("gross_draft") for h in receipt["hits"])
            assert receipt["coverage"]["complete"] and band["atom_id"] == head["atom_id"]
            assert "split_check" not in api.evidence(key, query).text
            assert "split_check" not in api.evidence(key, {**query, "limit": 1}, item).text
            assert api.item(app.b.api_key, item).status_code == 404
            assert (
                api.decide(
                    key, item, info.headers["ETag"], decision="accept", receipt_id=receipt["receipt_id"]
                ).status_code
                == 422
            )
