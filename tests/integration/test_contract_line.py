"""Exercise E09 line repairs through submission, extraction, replay and the reviewer API."""

import hashlib
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_review_handoff import Api, _h, _item, _principal
from tools.evaluate_seal_contrast import cases

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.observability.replay import deterministic_replay
from omniocr.sdk import Client
from omniocr.storage.models import CandidateRow
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.integration


def test_contract_rereads_preserve_observations_and_review_limits(
    tmp_path, mac_first_pass, ubuntu_first_pass
):
    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    _, key = _principal(app, "line-check", {"reviewer"})
    _, viewer = _principal(app, "line-viewer", {"viewer"})
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        checked = []
        for name, data, truth in cases("holdout"):
            if name not in ("0-clear", "2-tilted"):
                continue
            jid = sdk.submit(
                data,
                filename=f"{name}.png",
                options={
                    "languages": "auto",
                    "scan_recovery": True,
                    "native_text": "off",
                    "dpi": 250,
                    "schema": {"template": "purchase_contract"},
                },
            )["job_id"]
            ctx.runner().run_until_idle()
            assert sdk.job(jid)["status"] == "succeeded", sdk.job(jid)
            result = sdk.result(jid)
            fields = {f["name"]: f for f in result["fields"]}
            out = _result(app, jid, "repair")
            with ctx.db.tenant_session(app.a.scope) as s:
                record = json.loads(
                    ctx.store.read(Repo(s, app.a.scope), out["record_artifact_id"], include_hidden=True)[1]
                )
                rows = [r.data for r in s.scalars(select(CandidateRow).where(CandidateRow.job_id == jid))]
            if name == "0-clear" and ubuntu_first_pass:
                amount = fields["amount"]
                assert amount["raw"] == "半18,600.00" and amount["normalized"] == truth["amount"]
                assert (
                    amount["disposition"] == "needs_review" and "LEADING_GLYPH_DROPPED" in amount["reasons"]
                )
                assert amount["evidence"][0]["polygon"]
                item = _item(app, jid, "field:amount")
                reply = Api(http, result["document_id"]).evidence(key, {"fields": ["amount"]}, item).json()
                assert not any(h.get("amount_reread") for h in reply["hits"])
            elif name == "0-clear":
                amount = fields["amount"]
                assert amount["raw"] == "半1L8,600.00" and amount["normalized"] is None
                assert "AMOUNT_PREFIX_AMBIGUOUS" in amount["reasons"], amount
                item = _item(app, jid, "field:amount")
                query = {"fields": ["amount"]}
                api = Api(http, result["document_id"])
                assert not any(h.get("amount_reread") for h in api.evidence(key, query).json()["hits"])
                reply = api.evidence(key, query, item).json()
                proposals = [h["amount_reread"] for h in reply["hits"] if h.get("amount_reread")]
                assert len(proposals) == 1, (reply, record)
                assert proposals[0]["inserted_mark"] == "L"
                assert proposals[0]["raw"] == "18,600.00" and proposals[0]["value"] == truth["amount"]
                etag = api.item(key, item).headers["ETag"]
                assert (
                    api.decide(key, item, etag, decision="accept", receipt_id=reply["receipt_id"]).status_code
                    == 422
                )
            elif mac_first_pass or ubuntu_first_pass:
                party = fields["party_b"]
                assert all(r["normalized"] == truth[r["name"]] for r in fields.values())
                assert party["disposition"] == "needs_review" and "COMPOUND_SCAN_NAME" in party["reasons"]
                assert party["raw"] == truth["party_b"]
                assert party["evidence"]
                for ref in party["evidence"]:
                    assert (
                        ref["polygon"]
                        and result["document"]["text"][slice(*ref["text_span"])] == party["raw"]
                    )
                assert all(d["kind"] != "party_line" for d in record["diagnoses"])
                assert all(a.get("reason") != "party_line_restored" for a in record["attempts"])
            else:
                f = fields["party_b"]
                assert f["normalized"] == truth["party_b"], record
                assert f["disposition"] == "needs_review" and "COMPOUND_SCAN_NAME" in f["reasons"]
                assert f["evidence"][0]["polygon"]
                assert all(r["normalized"] == truth[r["name"]] for r in fields.values())
                [d] = [d for d in record["diagnoses"] if d["kind"] == "party_line"]
                [act] = [a for a in record["attempts"] if a["diagnosis_id"] == d["diagnosis_id"]]
                assert act["reason"] == "party_line_restored" and act["status"] == "accepted"
                mapping = act["coordinate_mapping"]
                assert mapping["source_sha256"] == result["document"]["pages"][0]["deskew"]["ocr_sha256"]
                assert mapping["version"] == "contract-line-v1"
                uri = "/api/v1/artifacts/" + mapping["input_artifact_id"]
                # The cropped OCR input remains internal even after commitment.
                with ctx.db.tenant_session(app.a.scope) as session:
                    meta, sample = ctx.store.read(
                        Repo(session, app.a.scope), mapping["input_artifact_id"], include_hidden=True
                    )
                    assert not meta.visible and meta.parent_artifact_id == mapping["source_artifact_id"]
                    assert (
                        meta.job_id == jid and hashlib.sha256(sample).hexdigest() == mapping["input_sha256"]
                    )
                assert http.get(uri, headers=_h(key)).status_code == 404
                assert http.get(uri, headers=_h(viewer)).status_code == 404
                assert http.get(uri, headers=_h(app.b.api_key)).status_code == 404
                assert (
                    mapping["source_artifact_id"]
                    == result["document"]["pages"][0]["deskew"]["recovery_artifact_id"]
                )
                assert mapping["domain"][2] * 5 == (act["roi"][2] - act["roi"][0]) * 4
                assert mapping["domain"][3] * 5 == (act["roi"][3] - act["roi"][1]) * 4
                assert act["budget_after"]["page_calls_left"] == 4
                assert record["attempts"][0]["attempt_id"] == act["attempt_id"]
                assert len([a for a in record["attempts"] if a.get("engine")]) <= 5
                assert any(
                    c["candidate_id"] == d["evidence"]["source_candidate_id"] and c["text"] == "OA"
                    for c in rows
                )
                assert any(c.get("repair_accepted") and truth["party_b"] in c["text"] for c in rows)
            assert deterministic_replay(ctx, app.a.scope, jid, tmp_path / name).equal
            checked.append(name)
        assert checked == ["0-clear", "2-tilted"]
    ctx.db.dispose()


def test_clean_name_and_total_alerts_are_limited_to_the_selected_field(
    tmp_path, ubuntu_reader, ubuntu_first_pass
):
    from tools.evaluate_line_repairs import cohort

    ctx = build_context(tmp_path / "state", profile="cpu")
    app = _make_app(ctx)
    _, key = _principal(app, "clear-check", {"reviewer"})
    with TestClient(create_app(ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        checked = []
        for name, data, truth in cohort("holdout"):
            if name not in {"1-clear", "4-clear"}:
                continue
            jid = sdk.submit(
                data,
                filename=f"{name}.png",
                options={
                    "languages": "auto",
                    "scan_recovery": True,
                    "native_text": "off",
                    "dpi": 250,
                    "schema": {"template": "purchase_contract"},
                },
            )["job_id"]
            ctx.runner().run_until_idle()
            result = sdk.result(jid)
            fields = {f["name"]: f for f in result["fields"]}
            api = Api(http, result["document_id"])
            path = "party_a" if name == "1-clear" else "amount"
            f = fields[path]
            assert f["disposition"] == "needs_review", f
            item = _item(app, jid, "field:" + path)
            query = {"fields": [path]}
            assert not any(
                h.get("name_words") or h.get("name_reread") or h.get("amount_reread")
                for h in api.evidence(key, query).json()["hits"]
            )
            reply = api.evidence(key, query, item).json()
            if path == "party_a" and ubuntu_reader:
                assert "LOW_SCORE_NAME" in f["reasons"] and f["raw"] == "人i达电气有限公司"
                assert "LOW_SCORE_NAME" not in fields["party_b"]["reasons"]
                [words] = [h["name_words"] for h in reply["hits"] if h.get("name_words")]
                assert [w["text"] for w in words] == ["人", "i"]
                assert all(w["polygon"] for w in words)
                assert not any(h.get("name_reread") for h in reply["hits"])
            elif path == "amount" and ubuntu_first_pass:
                assert f["raw"] == "站19,567.29" and f["normalized"] == truth[path]
                assert "LEADING_GLYPH_DROPPED" in f["reasons"] and f["evidence"][0]["polygon"]
                assert not any(h.get("amount_reread") for h in reply["hits"])
            elif path == "party_a":
                assert "LOW_SCORE_NAME" in f["reasons"] and f["raw"] == "人达电气有限公司"
                assert "LOW_SCORE_NAME" not in fields["party_b"]["reasons"]
                [words] = [h["name_words"] for h in reply["hits"] if h.get("name_words")]
                assert [w["text"] for w in words] == ["人", "达"]
                assert all(w["polygon"] for w in words)
                [proposal] = [h["name_reread"] for h in reply["hits"] if h.get("name_reread")]
                assert proposal["value"] == truth[path] and proposal["original"] == f["raw"]
                assert proposal["index"] == 0 and proposal["polygon"]
            else:
                assert "AMOUNT_PREFIX_AMBIGUOUS" in f["reasons"] and f["normalized"] is None, f
                [draft] = [h["amount_reread"] for h in reply["hits"] if h.get("amount_reread")]
                assert draft["value"] == truth["amount"]
            assert deterministic_replay(ctx, app.a.scope, jid, tmp_path / name).equal
            checked.append(name)
        assert checked == ["1-clear", "4-clear"]
    ctx.db.dispose()
