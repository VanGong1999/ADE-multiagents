"""FR-37.3 scoped evidence reads and FR-38.5 review handoff through the normal API, on synthetic invoices."""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DatabaseError
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice
from omniocr.domain.ids import TenantScope
from omniocr.exports.service import verify_zip
from omniocr.identity.service import IdentityService
from omniocr.storage.models import Job, ReviewDecisionRow, ReviewItem

pytestmark = pytest.mark.integration

INVOICE = {"schema": {"template": "vat_invoice"}}


def _h(key: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **extra}


def _admin(app: App) -> TenantScope:
    sc = app.a.scope
    return TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)


def _principal(app: App, name: str, roles: set[str]) -> tuple[str, str]:
    ids = IdentityService(app.ctx.db)
    pid = ids.create_principal(_admin(app), name, roles)
    return pid, ids.create_api_key(_admin(app), pid)


def _run(app: App, seed: int = 21, rows: int = 4) -> tuple[str, str]:
    res = app.submit(generate_invoice(seed, rows=rows), f"rv-{seed}", options=INVOICE, filename="invoice.pdf")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status in ("succeeded", "partial"), job.error_code
        return job.id, job.document_id


def _item(app: App, job_id: str, target: str) -> str:
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(
            select(ReviewItem.id).where(ReviewItem.job_id == job_id, ReviewItem.target == target)
        ).scalar_one()


class Api:
    def __init__(self, c: TestClient, doc_id: str) -> None:
        self.c = c
        self.doc = doc_id

    def item(self, key: str, item: str) -> Any:
        return self.c.get(f"/api/v1/reviews/{item}", headers=_h(key))

    def evidence(self, key: str, query: dict[str, Any], item: str | None = None, **kw: Any) -> Any:
        body = {"query": query, **({"review_item_id": item} if item else {}), **kw}
        return self.c.post(f"/api/v1/documents/{self.doc}/evidence/query", json=body, headers=_h(key))

    def decide(self, key: str, item: str, etag: str | None, **body: Any) -> Any:
        h = _h(key, **({"If-Match": etag} if etag else {}))
        return self.c.post(f"/api/v1/reviews/{item}/decisions", json=body, headers=h)

    def assign(self, key: str, item: str, etag: str | None, principal: str | None) -> Any:
        h = _h(key, **({"If-Match": etag} if etag else {}))
        return self.c.post(f"/api/v1/reviews/{item}/assignment", json={"principal_id": principal}, headers=h)


def test_decision_needs_if_match_observed_evidence_and_a_second_principal(app_any: App) -> None:
    app = app_any
    job_id, doc_id = _run(app)
    item = _item(app, job_id, "field:total")
    other = _item(app, job_id, "field:invoice_no")
    _, rk = _principal(app, "reviewer-1", {"reviewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)
        g = api.item(rk, item)
        assert g.status_code == 200, g.text
        view, etag = g.json(), g.headers["ETag"]
        assert view["status"] == "open" and view["version"] == 0 and view["latest_revision"] == 1
        atom = view["atom_id"]

        own = api.evidence(app.a.api_key, {"fields": ["total"]}, item).json()["receipt_id"]
        r = api.decide(app.a.api_key, item, etag, decision="accept", receipt_id=own)
        assert (r.status_code, r.json()["code"]) == (403, "SELF_REVIEW")

        blind = api.evidence(rk, {"text": "不存在的文字"}, item)
        assert blind.status_code == 200 and blind.json()["hits"] == []
        r = api.decide(rk, item, etag, decision="accept", receipt_id=blind.json()["receipt_id"])
        assert (r.status_code, r.json()["code"]) == (409, "EVIDENCE_NOT_OBSERVED")

        seen = api.evidence(rk, {"fields": ["total"], "required": [atom], "adjacent": 1}, item).json()
        assert seen["coverage"]["complete"] and f"{doc_id}@1#{atom}" in [h["handle"] for h in seen["hits"]]
        assert api.decide(rk, item, None, decision="accept", receipt_id=seen["receipt_id"]).status_code == 412
        r = api.decide(rk, item, '"9.1"', decision="accept", receipt_id=seen["receipt_id"])
        assert r.status_code == 412
        r = api.decide(rk, item, etag, decision="correct", receipt_id=seen["receipt_id"])
        assert (r.status_code, r.json()["code"]) == (422, "INVALID_DECISION")
        r = api.decide(
            rk, other, api.item(rk, other).headers["ETag"], decision="accept", receipt_id=seen["receipt_id"]
        )
        assert (r.status_code, r.json()["code"]) == (409, "EVIDENCE_NOT_OBSERVED")

        prop = api.decide(rk, item, etag, decision="correct", value="999.00", receipt_id=seen["receipt_id"])
        assert prop.status_code == 201, prop.text
        pending = prop.json()
        assert pending["status"] == "awaiting_second_review" and pending["requires_second_review"]
        (p,) = pending["decisions"]
        assert p["stage"] == "proposal" and not p["effective"] and p["invalidated"]["fields"] == []
        result_url = f"/api/v1/jobs/{job_id}/result"

        def total(view: str) -> dict:
            response = c.get(result_url, params={"view": view}, headers=_h(rk))
            assert response.status_code == 200
            return next(f for f in response.json()["fields"] if f["name"] == "total")

        original = total("extracted")
        assert total("reviewed") == original
        assert pending["source_field"] == {k: original[k] for k in ("raw", "normalized", "unit")}
        etag2 = prop.headers["ETag"]
        mine = api.evidence(rk, {"fields": ["total"], "required": [atom]}, item).json()["receipt_id"]
        r = api.decide(rk, item, etag2, decision="correct", value="999.00", receipt_id=mine)
        assert (r.status_code, r.json()["code"]) == (403, "SECOND_REVIEWER_REQUIRED")
        _, rk2 = _principal(app, "reviewer-2", {"reviewer"})
        stale_receipt = api.decide(
            rk2, item, etag2, decision="correct", value="999.00", receipt_id=seen["receipt_id"]
        )
        assert (stale_receipt.status_code, stale_receipt.json()["code"]) == (409, "EVIDENCE_NOT_OBSERVED")
        seen2 = api.evidence(rk2, {"fields": ["total"], "required": [atom]}, item).json()
        ok = api.decide(rk2, item, etag2, decision="correct", value="999.00", receipt_id=seen2["receipt_id"])
        assert ok.status_code == 201, ok.text
        done = ok.json()
        assert done["status"] == "resolved" and done["version"] == 2 and ok.headers["ETag"] != etag2
        p, d = done["decisions"]
        assert p["stage"] == "proposal" and d["stage"] == "approval"
        assert d["effective"] and d["value"] == "999.00" and d["invalidated"]["fields"] == ["total"]
        assert d["invalidated"]["graph_edges"] and d["invalidated"]["graph_revision"] == 2
        approved = total("reviewed")
        assert approved["normalized"] == "999.00" and approved["review"]["source_raw"] == original["raw"]
        assert approved["evidence"] == [] and approved["p_correct"] is None
        assert approved["review"]["source_evidence"] == original["evidence"]
        assert approved["review"]["source_provenance"] == original.get("provenance")
        assert approved["review"]["source_normalized"] == original["normalized"]
        assert approved["review"]["decision_id"] == d["id"] and total("extracted") == original
        ex = c.post(
            f"/api/v1/documents/{doc_id}/exports", json={"format": "json"}, headers=_h(app.a.api_key)
        ).json()
        exported = c.get(ex["download_url"], headers=_h(app.a.api_key)).json()
        assert next(f for f in exported["fields"] if f["name"] == "total") == approved

        graph = c.get(f"/api/v1/documents/{doc_id}/graph", headers=_h(rk)).json()
        assert graph["graph_revision"] == 2
        touching = [e for e in graph["graph"]["edges"] if "field:total" in (e["src"], e["dst"])]
        assert touching and all(e["status"] == "stale" for e in touching)
        assert {e["edge_id"] for e in touching} == set(d["invalidated"]["graph_edges"])

        again = api.decide(rk, item, ok.headers["ETag"], decision="accept", receipt_id=seen["receipt_id"])
        assert (again.status_code, again.json()["code"]) == (409, "REVIEW_CLOSED")
        closed = api.evidence(rk, {"fields": ["total"]}, item)
        assert (closed.status_code, closed.json()["code"]) == (409, "REVIEW_CLOSED")

    with app.ctx.db.tenant_session(app.a.scope) as s, pytest.raises(DatabaseError):
        s.execute(text("UPDATE review_decisions SET value = '1'"))
        s.flush()
    with app.ctx.db.tenant_session(app.a.scope) as s, pytest.raises(DatabaseError):
        s.execute(text("DELETE FROM evidence_receipts"))
        s.flush()


def test_exports_rendered_before_a_decision_are_superseded_not_reused(app: App) -> None:
    job_id, doc_id = _run(app, seed=22)
    item = _item(app, job_id, "field:invoice_no")
    _, rk = _principal(app, "reviewer-1", {"reviewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)
        ex = f"/api/v1/documents/{doc_id}/exports"
        before = c.post(ex, json={"format": "json"}, headers=_h(app.a.api_key)).json()
        rc = api.evidence(rk, {"fields": ["invoice_no"]}, item).json()["receipt_id"]
        etag = api.item(rk, item).headers["ETag"]
        r = api.decide(rk, item, etag, decision="reject", receipt_id=rc)
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "awaiting_second_review"
        assert c.post(ex, json={"format": "json"}, headers=_h(app.a.api_key)).json() == before
        _, rk2 = _principal(app, "reviewer-2", {"reviewer"})
        rc2 = api.evidence(rk2, {"fields": ["invoice_no"]}, item).json()["receipt_id"]
        r = api.decide(rk2, item, r.headers["ETag"], decision="reject", receipt_id=rc2)
        assert r.status_code == 201, r.text
        assert r.json()["decisions"][1]["invalidated"]["exports"] == [before["export_id"]]
        after = c.post(ex, json={"format": "json"}, headers=_h(app.a.api_key)).json()
        assert after["export_id"] != before["export_id"]
        assert c.post(ex, json={"format": "json"}, headers=_h(app.a.api_key)).json() == after
        old = json.loads(c.get(before["download_url"], headers=_h(app.a.api_key)).content)
        new = json.loads(c.get(after["download_url"], headers=_h(app.a.api_key)).content)
        batch = c.post(
            "/api/v1/exports/batch", json={"format": "json", "job_ids": [job_id]}, headers=_h(app.a.api_key)
        )
        assert batch.status_code == 200
        member = verify_zip(batch.content)["files"][0]
        assert member["export_id"] == after["export_id"] and member["review_decisions"]
        with zipfile.ZipFile(io.BytesIO(batch.content)) as archive:
            assert json.loads(archive.read(member["path"])) == new
    f_old = next(f for f in old["fields"] if f["name"] == "invoice_no")
    f_new = next(f for f in new["fields"] if f["name"] == "invoice_no")
    assert f_old["raw"] is not None and "review" not in f_old
    assert (
        f_new["raw"] is None and f_new["disposition"] == "missing" and "REVIEW_REJECTED" in f_new["reasons"]
    )
    assert f_new["review"]["decision"] == "reject"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        prop, appr = (
            s.execute(select(ReviewDecisionRow).order_by(ReviewDecisionRow.item_version)).scalars().all()
        )
    assert (prop.stage, prop.receipt_id, prop.revision) == ("proposal", rc, 1)
    assert (appr.stage, appr.receipt_id, appr.revision) == ("approval", rc2, 1)
    assert prop.decided_by != appr.decided_by


def test_assignment_and_role_changes_take_effect_on_the_next_request(app: App) -> None:
    job_id, doc_id = _run(app, seed=23)
    item = _item(app, job_id, "field:invoice_code")
    p1, k1 = _principal(app, "reviewer-1", {"reviewer"})
    p2, k2 = _principal(app, "reviewer-2", {"reviewer"})
    pv, kv = _principal(app, "viewer", {"viewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)
        etag = api.item(k1, item).headers["ETag"]
        assert api.assign(app.a.api_key, item, None, p1).status_code == 412
        assert api.assign(k1, item, etag, p1).status_code == 403  # reviewers cannot assign
        bad = api.assign(app.a.api_key, item, etag, pv)
        assert (bad.status_code, bad.json()["code"]) == (422, "ASSIGNEE_NOT_REVIEWER")
        a1 = api.assign(app.a.api_key, item, etag, p1)
        assert (
            a1.status_code == 200 and a1.json()["assigned_to"] == p1 and a1.json()["status"] == "in_progress"
        )
        etag = a1.headers["ETag"]

        denied = api.evidence(k2, {"fields": ["invoice_code"]}, item)
        assert (denied.status_code, denied.json()["code"]) == (403, "NOT_ASSIGNED")
        assert api.evidence(kv, {"fields": ["invoice_code"]}, item).status_code == 403
        rc1 = api.evidence(k1, {"fields": ["invoice_code"]}, item).json()["receipt_id"]

        a2 = api.assign(app.a.api_key, item, etag, p2)
        assert a2.status_code == 200
        etag = a2.headers["ETag"]
        late = api.evidence(k1, {"fields": ["invoice_code"]}, item)
        assert (late.status_code, late.json()["code"]) == (403, "NOT_ASSIGNED")
        r = api.decide(k1, item, etag, decision="accept", receipt_id=rc1)
        assert (r.status_code, r.json()["code"]) == (403, "NOT_ASSIGNED")
        r = api.decide(k2, item, etag, decision="accept", receipt_id=rc1)
        assert (r.status_code, r.json()["code"]) == (409, "EVIDENCE_NOT_OBSERVED")
        rc2 = api.evidence(k2, {"fields": ["invoice_code"]}, item).json()["receipt_id"]

        IdentityService(app.ctx.db).set_roles(_admin(app), p2, {"viewer"})
        assert api.decide(k2, item, etag, decision="accept", receipt_id=rc2).status_code == 403
        assert api.evidence(k2, {"fields": ["invoice_code"]}, item).status_code == 403
        IdentityService(app.ctx.db).set_roles(_admin(app), p2, {"reviewer"})
        ok = api.decide(k2, item, etag, decision="accept", receipt_id=rc2)
        assert ok.status_code == 201, ok.text
        assert ok.json()["decisions"][0]["invalidated"]["graph_edges"] == []  # accept keeps the graph


def test_new_revision_makes_items_and_decisions_stale(app: App) -> None:
    job_id, doc_id = _run(app, seed=24)
    decided = _item(app, job_id, "field:total")
    pending = _item(app, job_id, "field:invoice_no")
    _, rk = _principal(app, "reviewer-1", {"reviewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)
        rc = api.evidence(rk, {"fields": ["total"]}, decided).json()["receipt_id"]
        r = api.decide(rk, decided, api.item(rk, decided).headers["ETag"], decision="accept", receipt_id=rc)
        assert r.status_code == 201
        rc_pending = api.evidence(rk, {"fields": ["invoice_no"]}, pending).json()["receipt_id"]
        etag = api.item(rk, pending).headers["ETag"]

        rr = c.post(f"/api/v1/jobs/{job_id}/rerun", headers=_h(app.a.api_key, **{"Idempotency-Key": "rr-24"}))
        assert rr.status_code == 202, rr.text
        app.ctx.runner().run_until_idle()

        view = api.item(rk, pending).json()
        assert view["status"] == "stale" and view["latest_revision"] == 2
        r = api.decide(rk, pending, etag, decision="accept", receipt_id=rc_pending)
        assert (r.status_code, r.json()["code"]) == (409, "REVISION_SUPERSEDED")
        r = api.evidence(rk, {"fields": ["invoice_no"]}, pending)
        assert (r.status_code, r.json()["code"]) == (409, "REVISION_SUPERSEDED")
        (d,) = api.item(rk, decided).json()["decisions"]
        assert not d["effective"] and d["stale_reason"] == "REVISION_SUPERSEDED"
        ex = c.post(f"/api/v1/documents/{doc_id}/exports", json={"format": "json"}, headers=_h(app.a.api_key))
        body = json.loads(c.get(ex.json()["download_url"], headers=_h(app.a.api_key)).content)
    assert body["document"]["revision"] == 2
    assert all("review" not in f for f in body["fields"])  # decisions never carry to a new revision


def test_evidence_reads_respect_tenant_tombstone_and_document_scope(app_any: App) -> None:
    app = app_any
    job_id, doc_id = _run(app, seed=25, rows=40)
    item = _item(app, job_id, "field:total")
    _, rk = _principal(app, "reviewer-1", {"reviewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)
        free = api.evidence(rk, {"text": "发票", "limit": 3}, revision=1).json()
        assert free["review_item_id"] is None and len(free["hits"]) <= 3
        assert all(h["handle"].startswith(f"{doc_id}@1#") for h in free["hits"])
        mixed = api.evidence(rk, {"atoms": ["p0-l1"], "pages": [1], "required": ["p0-l1", "p7-l1"]})
        assert mixed.json()["coverage"]["missing"] == {"p0-l1": "OUT_OF_SCOPE", "p7-l1": "NOT_FOUND"}
        r = api.evidence(rk, {"atoms": ["p0-l1"]}, item, revision=2)
        assert (r.status_code, r.json()["code"]) == (409, "REVISION_MISMATCH")
        r = api.evidence(rk, {"fields": ["total"]}, "rvw_missing")
        assert r.status_code == 404

        b = Api(c, doc_id)
        assert b.evidence(app.b.api_key, {"atoms": ["p0-l1"]}).status_code == 404
        assert b.item(app.b.api_key, item).status_code == 404
        assert b.evidence(app.b.api_key, {"atoms": ["p0-l1"]}, item).status_code == 404

        assert c.delete(f"/api/v1/documents/{doc_id}", headers=_h(app.a.api_key)).status_code == 202
        assert api.item(rk, item).status_code == 404
        assert api.evidence(rk, {"atoms": ["p0-l1"]}).status_code == 404


def test_claims_expire_release_and_decisions_replay_idempotently(app: App, monkeypatch: Any) -> None:
    job_id, doc_id = _run(app, seed=25)
    item = _item(app, job_id, "field:total")
    _, k1 = _principal(app, "reviewer-1", {"reviewer"})
    _, k2 = _principal(app, "reviewer-2", {"reviewer"})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        api = Api(c, doc_id)

        def claim(key: str, etag: str | None) -> Any:
            return c.post(
                f"/api/v1/reviews/{item}/claim", headers=_h(key, **({"If-Match": etag} if etag else {}))
            )

        etag = api.item(k1, item).headers["ETag"]
        assert claim(k1, None).status_code == 412
        r = claim(k1, etag)
        assert r.status_code == 200 and r.json()["status"] == "claimed" and r.json()["claim_expires_at"]
        etag = r.headers["ETag"]
        assert (claim(k2, etag).status_code, claim(k2, etag).json()["code"]) == (409, "CLAIMED_BY_OTHER")
        rel = c.post(f"/api/v1/reviews/{item}/release", headers=_h(k2, **{"If-Match": etag}))
        assert (rel.status_code, rel.json()["code"]) == (403, "NOT_CLAIMANT")
        rel = c.post(f"/api/v1/reviews/{item}/release", headers=_h(k1, **{"If-Match": etag}))
        assert rel.status_code == 200 and rel.json()["status"] == "open"
        etag = rel.headers["ETag"]

        monkeypatch.setenv("OMNIOCR_REVIEW_CLAIM_TTL_S", "0")
        r = claim(k1, etag)
        assert r.status_code == 200
        etag = r.headers["ETag"]
        monkeypatch.setenv("OMNIOCR_REVIEW_CLAIM_TTL_S", "900")
        r2 = claim(k2, etag)  # the first claim has already lapsed
        assert r2.status_code == 200 and r2.json()["assigned_to"] != r.json()["assigned_to"]
        etag = r2.headers["ETag"]
        late = api.evidence(k1, {"fields": ["total"]}, item)
        assert (late.status_code, late.json()["code"]) == (403, "NOT_ASSIGNED")

        rc2 = api.evidence(k2, {"fields": ["total"]}, item).json()["receipt_id"]
        h = _h(k2, **{"If-Match": etag, "Idempotency-Key": "dec-1"})
        body = {"decision": "correct", "value": "1.00", "receipt_id": rc2}
        first = c.post(f"/api/v1/reviews/{item}/decisions", json=body, headers=h)
        assert first.status_code == 201 and first.json()["status"] == "awaiting_second_review"
        again = c.post(f"/api/v1/reviews/{item}/decisions", json=body, headers=h)
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert len(again.json()["decisions"]) == 1
        clash = c.post(f"/api/v1/reviews/{item}/decisions", json={**body, "value": "2.00"}, headers=h)
        assert (clash.status_code, clash.json()["code"]) == (409, "IDEMPOTENCY_CONFLICT")
        assert claim(k1, first.headers["ETag"]).json()["code"] == "AWAITING_SECOND_REVIEW"

        rc1 = api.evidence(k1, {"fields": ["total"]}, item).json()["receipt_id"]
        dis = api.decide(k1, item, first.headers["ETag"], decision="reject", receipt_id=rc1)
        assert dis.status_code == 201, dis.text
        out = dis.json()
        assert out["status"] == "open" and out["decisions"][-1]["stage"] == "disagreement"
        assert not out["decisions"][-1]["effective"] and out["decisions"][-1]["invalidated"]["fields"] == []
        assert out["requires_arbitration"] and len(out["conflict_parties"]) == 2

        # FR-19.7: neither party may settle the conflict; a third reviewer arbitrates and it takes effect.
        etag = dis.headers["ETag"]
        for k in (k1, k2):
            r = claim(k, etag)
            assert (r.status_code, r.json()["code"]) == (403, "ARBITER_NOT_INDEPENDENT")
            rc = api.evidence(k, {"fields": ["total"]}, item).json()["receipt_id"]
            r = api.decide(k, item, etag, decision="accept", receipt_id=rc)
            assert (r.status_code, r.json()["code"]) == (403, "ARBITER_NOT_INDEPENDENT")
        _, k3 = _principal(app, "arbiter", {"reviewer"})
        rc3 = api.evidence(k3, {"fields": ["total"]}, item).json()["receipt_id"]
        arb = api.decide(k3, item, etag, decision="correct", value="1.00", receipt_id=rc3)
        assert arb.status_code == 201, arb.text
        last = arb.json()
        assert last["status"] == "resolved" and not last["requires_arbitration"]
        assert last["decisions"][-1]["stage"] == "arbitration" and last["decisions"][-1]["effective"]
        assert last["decisions"][-1]["invalidated"]["fields"] == ["total"]


def test_conflict_receipt_covers_alternate_without_opening_distant_pages(app: App) -> None:
    from omniocr.data_factory.synth import generate

    job = app.submit(
        generate(208, pages=4, annex_amount="18,600.00"),
        "annex",
        options={"schema": {"template": "purchase_contract"}},
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "annex-reviewer", {"reviewer"})
    _, second = _principal(app, "annex-second", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(reviewer, item)
        assert "FIELD_CONFLICT" in view.json()["reason_codes"]
        query = {"fields": ["amount"], "text": "附件条款"}
        partial = api.evidence(reviewer, {**query, "pages": [0]}, item).json()
        assert not partial["coverage"]["complete"] and not partial["alternatives"]
        refused = api.decide(
            reviewer, item, view.headers["etag"], decision="accept", receipt_id=partial["receipt_id"]
        )
        assert refused.json()["code"] == "EVIDENCE_NOT_OBSERVED"
        receipt = api.evidence(reviewer, query, item).json()
        assert receipt["coverage"]["complete"]
        (alternate,) = receipt["alternatives"]
        assert alternate["value"] == "18600.00"
        assert [h["atom_id"] for h in receipt["hits"] if h["page_index"] >= 2] == [alternate["atom_id"]]
        proposal = api.decide(
            reviewer,
            item,
            view.headers["etag"],
            decision="correct",
            value=alternate["value"],
            receipt_id=receipt["receipt_id"],
        )
        assert proposal.json()["status"] == "awaiting_second_review"
        other = api.evidence(second, query, item).json()
        approved = api.decide(
            second,
            item,
            proposal.headers["etag"],
            decision="correct",
            value=alternate["value"],
            receipt_id=other["receipt_id"],
        )
        assert approved.status_code == 201
        url = f"/api/v1/jobs/{job.job_id}/result"

        def amount(mode: str) -> dict:
            fields = c.get(url, params={"view": mode}, headers=_h(app.a.api_key)).json()["fields"]
            return next(f for f in fields if f["name"] == "amount")

        reviewed, source = amount("reviewed"), amount("extracted")
        assert reviewed["normalized"] == alternate["value"]
        assert source["normalized"] == view.json()["source_field"]["normalized"]
        assert reviewed["review"]["source_evidence"] == source["evidence"]
        assert source["evidence"][0]["page_index"] == 0
        assert reviewed["evidence"] == [source["alternatives"][0]["citation"]]
        assert reviewed["evidence"][0]["page_index"] == 3
        assert reviewed["evidence"][0]["atom_id"] == alternate["atom_id"]
        ex = c.post(
            f"/api/v1/documents/{job.document_id}/exports", json={"format": "json"}, headers=_h(app.a.api_key)
        ).json()
        exported = c.get(ex["download_url"], headers=_h(app.a.api_key)).json()
        assert next(f for f in exported["fields"] if f["name"] == "amount") == reviewed


@pytest.mark.parametrize("scenario", ["literal", "transcription", "substring", "different_line", "reject"])
def test_missing_critical_needs_selected_line_and_independent_review(app: App, scenario: str) -> None:
    from omniocr.domain.evidence import EvidenceRef, resolve_evidence
    from omniocr.domain.ir import DocumentRevision

    result = app.submit(
        generate_invoice(21),
        options={
            "fields": [
                {"name": "receipt_no", "aliases": ["未知收据标签"], "type": "identifier", "critical": True}
            ]
        },
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, result.job_id, "field:receipt_no")
    _, k1 = _principal(app, "missing-1", {"reviewer"})
    _, k2 = _principal(app, "missing-2", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        url = f"/api/v1/jobs/{result.job_id}/result"
        base = c.get(url, headers=_h(k1)).json()
        api = Api(c, base["document_id"])
        first = api.item(k1, item)
        assert first.json()["missing_source"] and first.json()["requires_second_review"]
        tag = first.headers["etag"]
        empty = api.evidence(k1, {"fields": ["receipt_no"]}, item).json()
        assert not empty["hits"]
        assert api.decide(k1, item, tag, decision="accept", receipt_id=empty["receipt_id"]).status_code == 422
        assert (
            api.decide(
                k1, item, tag, decision="correct", value="123", receipt_id=empty["receipt_id"]
            ).status_code
            == 409
        )

        def find(key: str, text: str) -> dict[str, Any]:
            hits = api.evidence(key, {"text": text}, item).json()["hits"]
            return next(h for h in hits if h["kind"] == "line")

        source = find(k1, "发票号码")
        browse = api.evidence(k1, {"fields": ["receipt_no"], "pages": [0]}, item).json()
        assert source["atom_id"] in [h["atom_id"] for h in browse["hits"]]
        assert all(h["kind"] == "line" and h["page_index"] == 0 for h in browse["hits"])
        assert (
            api.decide(
                k1, item, tag, decision="correct", value="123", receipt_id=browse["receipt_id"]
            ).status_code
            == 409
        )
        value = source["text"].split("：")[-1].strip() if scenario != "transcription" else "manual-987"

        if scenario == "substring":
            value = value[-3:]

        def submit(key: str, etag: str, hit: dict[str, Any]) -> Any:
            query = {"required": [hit["atom_id"]]} if scenario != "reject" else {"fields": ["receipt_no"]}
            receipt = api.evidence(key, query, item).json()
            action = (
                {"decision": "reject"} if scenario == "reject" else {"decision": "correct", "value": value}
            )
            return api.decide(key, item, etag, receipt_id=receipt["receipt_id"], **action)

        prop = submit(k1, tag, source)
        assert prop.status_code == 201, prop.text
        assert prop.json()["status"] == "awaiting_second_review"
        done = submit(
            k2, prop.headers["etag"], find(k2, "发票代码" if scenario == "different_line" else "发票号码")
        )
        assert done.status_code == 201, done.text
        if scenario == "different_line":
            assert done.json()["requires_arbitration"]
        reviewed = c.get(url + "?view=reviewed", headers=_h(k2)).json()
        field = reviewed["fields"][0]
        cell = c.get(url + "?view=reviewed&projection=preview", headers=_h(k2)).json()["fields"][0]
        assert cell["normalized"] == field["normalized"]
        assert cell["decision"] == (field.get("review") or {}).get("decision")
        assert c.get(url, headers=_h(k2)).json()["fields"][0]["raw"] is None
        if scenario in ("reject", "different_line"):
            assert field["disposition"] == "missing" and field["normalized"] is None
            return
        assert field["normalized"] == value and field["provenance"]["kind"] == "human_review"
        if scenario == "literal":
            (ref,) = field["evidence"]
            resolved = resolve_evidence(
                EvidenceRef.model_validate(ref),
                DocumentRevision.model_validate(base["document"]),
                {int(k): v for k, v in base["page_artifacts"].items()},
            )
            assert resolved.ok and resolved.text == value and ref["atom_id"] == source["atom_id"]
        else:
            assert not field["evidence"]
            assert field["review"]["visual_region"]["atom_id"] == source["atom_id"]
        ex = c.post(
            f"/api/v1/documents/{api.doc}/exports", json={"format": "json"}, headers=_h(app.a.api_key)
        ).json()
        assert c.get(ex["download_url"], headers=_h(app.a.api_key)).json()["fields"][0] == field


def test_verification_gap_is_image_only_and_bound_to_source(app: App) -> None:
    from omniocr.data_factory.synth import generate

    doc = generate(808, pages=2)
    doc.ground_truth["pages"][1]["lines"].pop(1)
    options = {
        "repair": "off",
        "native_text": "off",
        "fields": [{"name": "annex", "critical": True, "aliases": ["附件首项"]}],
    }
    result = app.submit(doc, options=options)
    app.ctx.runner().run_until_idle()
    item = _item(app, result.job_id, "field:annex")
    _, k1 = _principal(app, "image-one", {"reviewer"})
    _, k2 = _principal(app, "image-two", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        url = f"/api/v1/jobs/{result.job_id}/result"
        base = c.get(url, headers=_h(k1)).json()
        api = Api(c, base["document_id"])
        query = {"pages": [1], "fields": ["annex"]}
        assert api.evidence(k1, query, item, gap_index=99999).status_code == 409
        assert api.evidence(k1, query, gap_index=0).status_code == 409
        assert api.evidence(k1, query, item, gap_index=0, polygon=[[0, 0]]).status_code == 422
        assert api.evidence(k1, {"fields": ["annex"], "pages": [3]}, item, gap_index=0).status_code == 409
        browse = api.evidence(k1, query, item).json()
        region = browse["regions"][0]
        assert region["page_index"] == 1 and region["artifact_id"] == base["page_artifacts"]["1"]
        x, y, r, b = base["verification"]["coverage"]["1"]["gap_regions"][0]
        assert region["polygon"] == [[x, y], [r, y], [r, b], [x, b]]
        for key in (k1, k2):
            tag = api.item(key, item).headers["etag"]
            rec = api.evidence(key, query, item, gap_index=0).json()
            assert rec["regions"] == [region] and rec["hits"] == []
            decision = api.decide(
                key, item, tag, receipt_id=rec["receipt_id"], decision="correct", value="1."
            )
            assert decision.status_code == 201, decision.text
            assert decision.json()["status"] == ("awaiting_second_review" if key == k1 else "resolved")
        field = c.get(url + "?view=reviewed", headers=_h(k2)).json()["fields"][0]
        assert field["evidence"] == [] and field["review"]["visual_region"] == region
        assert field["p_correct"] is None and field["provenance"]["kind"] == "human_review"
        ex = c.post(
            f"/api/v1/documents/{api.doc}/exports", json={"format": "json"}, headers=_h(app.a.api_key)
        ).json()
        assert c.get(ex["download_url"], headers=_h(app.a.api_key)).json()["fields"][0] == field


def test_missing_field_page_clues_require_sensitive_access_and_fresh_retrieval(app: App) -> None:
    job = app.submit(
        generate_invoice(21),
        options={
            "fields": [{"name": "amount", "aliases": ["未出现字段"], "type": "amount", "critical": True}]
        },
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "page-reviewer", {"reviewer"})
    _, viewer = _principal(app, "page-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        first = api.item(reviewer, item)
        assert first.json()["missing_source"]
        clues = first.json()["page_clues"]
        assert clues and set(clues[0]) == {"page_index", "term"}
        assert "receipt_id" not in first.json()
        masked = api.item(viewer, item)
        assert masked.status_code == 200 and "page_clues" not in masked.json()
        term = clues[0]["term"]
        page = clues[0]["page_index"]
        result = api.evidence(reviewer, {"pages": [page], "text": term}, item).json()
        assert any(
            h["kind"] == "line" and term in h["text"] and h["page_index"] == page for h in result["hits"]
        )


@pytest.mark.parametrize("valid_date", ["2024-02-29", "2024-02"])
def test_unparseable_date_cannot_be_accepted_or_replaced_by_impossible_calendar(
    app_any: App, valid_date: str
) -> None:
    app = app_any
    # Bind a numeric invoice identifier to a date field to reproduce a bad OCR reading.
    job = app.submit(
        generate_invoice(21),
        options={
            "fields": [{"name": "sign_date", "aliases": ["发票号码"], "type": "date", "critical": True}]
        },
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:sign_date")
    _, key = _principal(app, "date-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        view = api.item(key, item)
        field = view.json()["source_field"]
        assert field["raw"] and field["normalized"] is None
        evidence = api.evidence(key, {"fields": ["sign_date"]}, item).json()
        assert evidence["hits"] and evidence["coverage"]["complete"]
        for decision, value in [
            ("accept", None),
            ("correct", "2025-02-29"),
            ("correct", "2026-04-31"),
            ("correct", "0000-01"),
            ("correct", "2024-02-29T11:00"),
        ]:
            res = api.decide(
                key,
                item,
                view.headers["etag"],
                decision=decision,
                value=value,
                receipt_id=evidence["receipt_id"],
            )
            assert res.status_code == 422, res.text
            assert res.json()["code"] == "INVALID_DECISION"
        assert api.item(key, item).json()["version"] == view.json()["version"]
        assert view.json()["field_type"] == "date"
        res = api.decide(
            key,
            item,
            view.headers["etag"],
            decision="correct",
            value=valid_date,
            receipt_id=evidence["receipt_id"],
        )
        assert res.status_code == 201
        assert res.json()["status"] == "awaiting_second_review"
        _, verifier = _principal(app, "date-second", {"reviewer"})
        second = api.evidence(verifier, {"fields": ["sign_date"]}, item).json()
        confirmed = api.decide(
            verifier,
            item,
            res.headers["etag"],
            decision="correct",
            value=valid_date,
            receipt_id=second["receipt_id"],
        )
        assert confirmed.status_code == 201 and confirmed.json()["status"] == "resolved"
        url = f"/api/v1/jobs/{job.job_id}/result"

        def signing_date(mode: str) -> dict:
            fields = client.get(url, params={"view": mode}, headers=_h(app.a.api_key)).json()["fields"]
            return next(f for f in fields if f["name"] == "sign_date")

        reviewed, original = signing_date("reviewed"), signing_date("extracted")
        assert original["normalized"] is None and original["raw"] == field["raw"]
        assert reviewed["normalized"] == valid_date
        assert reviewed["review"]["source_evidence"] == original["evidence"]
        assert not reviewed["evidence"] and reviewed["provenance"]["kind"] == "human_review"


@pytest.mark.parametrize("unsupported", [False, True])
def test_split_amount_hint_needs_fresh_selection_for_a_correction(app_any: App, unsupported: bool) -> None:
    app = app_any
    invoice = generate_invoice(21)
    lines = invoice.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "人民币（大写）壹仟"
    lines[1]["text"] = "壹佰叁拾元整（￥1,130.00），税率13%"
    del lines[3:]
    lines[2]["text"] = "预付合同总价：100元" if unsupported else "备注"
    job = app.submit(invoice, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "price-reviewer", {"reviewer"})
    _, viewer = _principal(app, "price-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(reviewer, item)
        assert view.json()["missing_source"]
        assert ("UNSUPPORTED_NO_EVIDENCE" in view.json()["reason_codes"]) == unsupported
        clue = view.json()["page_clues"][0]
        assert clue["price_hint"] is True and "1,130" not in json.dumps(clue)
        assert "page_clues" not in api.item(viewer, item).json()
        req = {"atoms": [clue["context_atom"]], "pages": [clue["page_index"]], "adjacent": 2, "limit": 5}
        receipt = api.evidence(reviewer, req, item).json()
        (row,) = [h for h in receipt["hits"] if h.get("price_hint")]
        hint = row["price_hint"]
        assert hint == {"raw": "1,130.00", "value": "1130.00", "label_atom": clue["context_atom"]}
        refused = api.decide(
            reviewer,
            item,
            view.headers["etag"],
            decision="correct",
            value=hint["value"],
            receipt_id=receipt["receipt_id"],
        )
        assert refused.json()["code"] == "EVIDENCE_NOT_OBSERVED"
        selected = api.evidence(reviewer, {"required": [row["atom_id"]]}, item).json()
        assert len(selected["hits"]) == 1 and "price_hint" not in selected["hits"][0]
        proposal = api.decide(
            reviewer,
            item,
            view.headers["etag"],
            decision="correct",
            value=hint["value"],
            receipt_id=selected["receipt_id"],
        )
        assert proposal.status_code == 201 and proposal.json()["status"] == "awaiting_second_review"


@pytest.mark.parametrize("words", ["", "壹仟壹佰叁拾元整", "壹仟元整"])
def test_tax_breakdown_mismatch_never_accepts_printed_total(app_any: App, words: str) -> None:
    import openpyxl

    app = app_any
    invoice = generate_invoice(21)
    lines = invoice.ground_truth["pages"][0]["lines"]
    if words:
        lines[1]["text"] = "金额大写：" + words
    del lines[2 if words else 1 :]
    lines[0]["text"] = "合同总价：1130元，其中不含税金额1000元，税额13元"
    job = app.submit(invoice, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "price-auditor", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(reviewer, item)
        assert "CNY_TAX_MISMATCH" in view.json()["reason_codes"]
        assert view.json()["source_field"]["raw"] == "1130元"
        assert view.json()["source_field"]["normalized"] is None
        receipt = api.evidence(reviewer, {"fields": ["amount"]}, item).json()
        assert any("税额13元" in hit["text"] for hit in receipt["hits"])
        if words:
            mismatch = words == "壹仟元整"
            assert receipt["cny_check"]["status"] == ("mismatch" if mismatch else "match")
            headers = _h(app.a.api_key)
            data = c.get(f"/api/v1/jobs/{job.job_id}/result?projection=preview", headers=headers).json()
            cell = next(x for x in data["fields"] if x["path"] == "amount")
            assert "CNY_TAX_MISMATCH" in cell["alerts"]
            assert ("CNY_WORDS_MISMATCH" in cell["alerts"]) == mismatch
            archive = c.post(
                "/api/v1/exports/batch",
                headers=headers,
                json={"format": "json", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
            )
            with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                row = next(r for r in book["待审核"].values if r[2] == "field:amount")
                assert "不含税价与税额" in row[4]
                assert ("大小写金额不同" in row[4]) == mismatch
        refused = api.decide(
            reviewer, item, view.headers["etag"], decision="accept", receipt_id=receipt["receipt_id"]
        )
        assert refused.status_code == 422 and refused.json()["code"] == "INVALID_DECISION"


def test_wrapped_digits_are_two_observations_never_a_price_draft(app_any: App) -> None:
    app = app_any
    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "4.1.2本合同价格为人民币（大写）壹拾贰万叁仟元整（￥12"
    lines[1]["text"] = "3.000.00）（含税），该合同价格包括但不限于乙方提供咨询服务"
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "wrap-reviewer", {"reviewer"})
    _, viewer = _principal(app, "wrap-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(reviewer, item)
        assert view.json()["missing_source"]
        clue = view.json()["page_clues"][0]
        assert clue["wrapped_digits"] and "123000" not in json.dumps(clue)
        params = {"job_id": job.job_id, "status": "pending", "field_name": "amount", "limit": 1}
        result = c.get("/api/v1/reviews", params=params, headers=_h(reviewer)).json()
        assert [r["id"] for r in result["reviews"]] == [item]
        assert result["next_cursor"] is None
        params["field_name"] = "no_such_field"
        assert c.get("/api/v1/reviews", params=params, headers=_h(reviewer)).json()["reviews"] == []
        assert "page_clues" not in api.item(viewer, item).json()
        query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2, "limit": 5}
        receipt = api.evidence(reviewer, query, item).json()
        assert all("price_hint" not in h for h in receipt["hits"])
        (row,) = [h for h in receipt["hits"] if h.get("wrapped_digits")]
        check = row["wrapped_digits"]
        assert check["computed"] == "123000.00" and check["status"] == "separator"
        assert check["head"] == "￥12" and check["tail"] == "3.000.00"
        assert check["tail_atom"] != row["atom_id"] == clue["context_atom"]
        pair = api.evidence(reviewer, {"required": [row["atom_id"], check["tail_atom"]]}, item).json()
        assert "wrapped_selection" not in pair
        invalid = api.decide(
            reviewer,
            item,
            view.headers["etag"],
            decision="correct",
            value=check["computed"],
            receipt_id=pair["receipt_id"],
        )
        assert invalid.status_code == 409
        one = api.evidence(reviewer, {"required": [row["atom_id"]]}, item).json()
        assert "wrapped_digits" not in one["hits"][0]
        refused = api.decide(
            reviewer,
            item,
            view.headers["etag"],
            decision="correct",
            value=check["computed"],
            receipt_id=receipt["receipt_id"],
        )
        assert refused.json()["code"] == "EVIDENCE_NOT_OBSERVED"


@pytest.mark.parametrize(
    "head,tail,role,status",
    [
        (
            "服务报酬总额为：人民币（大写）壹仟元整_（￥1000.0",
            "0）（含税），其中，不含税价人民币玖佰元",
            "服务报酬总额",
            "agree",
        ),
        ("本合同价格为人民币（大写）壹拾贰万叁任元整（￥12", "3.000.00）（含税）", "合同价格", "unreadable"),
    ],
)
def test_review_split_amount_hints_require_both_lines(app_any: App, head, tail, role, status):
    app = app_any
    sample = generate_invoice(22)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"], lines[1]["text"] = head, tail
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "split-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(reviewer, item).json()
        assert view["missing_source"]
        clue = view["page_clues"][0]
        assert clue["wrapped_digits"] and clue["term"] == role
        assert head not in json.dumps(clue, ensure_ascii=False)
        atom = clue["context_atom"]
        params = {"atoms": [atom], "pages": [0], "adjacent": 2, "limit": 5}
        hits = api.evidence(reviewer, params, item).json()["hits"]
        assert not any("price_hint" in h for h in hits)
        (check,) = [h["wrapped_digits"] for h in hits if h.get("wrapped_digits")]
        assert check["status"] == status
        if status == "unreadable":
            assert "computed" not in check and "任" in check["words"]
        else:
            assert check["computed"] == "1000.00" and check["tail"] == "0"
        for key in (atom, check["tail_atom"]):
            (single,) = api.evidence(reviewer, {"required": [key]}, item).json()["hits"]
            assert "wrapped_digits" not in single


def test_amount_limit_has_a_warning_instead_of_a_draft(app: App) -> None:
    sample = generate_invoice(23)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "本项目费用限额为人民币（大写）壹仟"
    lines[1]["text"] = "贰佰元整（￥1,200.00元）（含税）"
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "limit-reviewer", {"reviewer"})
    _, viewer = _principal(app, "limit-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        view = api.item(reviewer, item).json()
        assert view["missing_source"]
        clue = view["page_clues"][0]
        assert clue["price_limit"] and "price_hint" not in clue
        assert "1,200" not in json.dumps(clue)
        assert "page_clues" not in api.item(viewer, item).json()
        query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2, "limit": 5}
        hits = api.evidence(reviewer, query, item).json()["hits"]
        assert len(hits) == 2 and all("price_hint" not in h for h in hits)
        assert all(h["price_limit"] for h in hits)
        tail = next(h for h in hits if h["atom_id"] != clue["context_atom"])
        for selection in ({"required": [tail["atom_id"]]}, {"text": "1,200"}):
            (single,) = api.evidence(reviewer, selection, item).json()["hits"]
            assert single["price_limit"] and "price_hint" not in single
            assert single["atom_id"] == tail["atom_id"]
            assert "费用限额" not in json.dumps(single, ensure_ascii=False)

        import openpyxl

        archive = client.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            sheet = book["缺失字段定位"]
            row = next(r for r in sheet.values if r[3] == "amount")
            assert row[4:6] == ("1", clue["term"]) and "限额" in row[6]
            assert row[-2:] == (item, job.job_id)
            assert all("1,200" not in str(cell.value) for line in sheet for cell in line)
            assert "跨行金额核对" not in book.sheetnames


def test_batch_split_amount_review(app_any: App) -> None:
    import openpyxl

    jobs = []
    for seed, (first, second) in enumerate(
        [
            ("服务报酬总额为：人民币（大写）壹仟元整_（￥1000.0", "0）（含税），其中，不含税价人民币玖佰元"),
            ("本合同价格为人民币（大写）壹拾贰万叁任元整（￥12", "3,000.00）（含税）"),
        ],
        21,
    ):
        sample = generate_invoice(seed)
        lines = sample.ground_truth["pages"][0]["lines"]
        lines[0]["text"], lines[1]["text"] = first, second
        del lines[2:]
        jobs.append(
            app_any.submit(
                sample, f"wrap-{seed}", options={"schema": {"template": "purchase_contract"}}
            ).job_id
        )
    app_any.ctx.runner().run_until_idle()
    with TestClient(create_app(app_any.ctx)) as c:
        for locale, sheet, details in [
            ("zh-CN", "跨行金额核对", "字段明细"),
            ("en", "Split amount review", "Fields"),
        ]:
            r = c.post(
                "/api/v1/exports/batch",
                headers=_h(app_any.a.api_key),
                json={"format": "json", "job_ids": jobs, "workbook_locale": locale},
            )
            assert r.status_code == 200
            assert len(verify_zip(r.content)["files"]) == 2
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                _, a, b = book[sheet].values
                assert a[5:7] == ("￥1000.0", "0") and a[8] == "1000.00"
                assert b[5:7] == ("￥12", "3,000.00") and not b[8]
                for row, jid in zip([a, b], jobs, strict=True):
                    assert row[3] == "1" and row[9] != row[10]
                    assert row[-2:] == (_item(app_any, jid, "field:amount"), jid)
                assert all(not r[4] for r in book[details].values if r[2] == "amount")


def test_contract_ids_preserve_party_labels_in_review_and_workbook(app: App) -> None:
    import openpyxl

    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "合同编号（甲方）：0000123"
    lines[1]["text"] = "乙方合同编号：EX2026-4052（B）"
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:contract_no")
    _, key = _principal(app, "id-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        receipt = api.evidence(key, {"fields": ["contract_no"]}, item).json()
        ids = {h["contract_number"]["party"]: h for h in receipt["hits"] if "contract_number" in h}
        assert ids["party_a"]["contract_number"]["raw"] == "0000123"
        assert ids["party_b"]["contract_number"]["raw"] == "EX2026-4052（B）"
        single = api.evidence(key, {"required": [ids["party_b"]["atom_id"]]}, item).json()
        assert "0000123" not in json.dumps(single)
        for locale, sheet, parties in [
            ("zh-CN", "各方合同编号", ["甲方", "乙方"]),
            ("en", "Party contract IDs", ["Party A", "Party B"]),
        ]:
            r = c.post(
                "/api/v1/exports/batch",
                headers=_h(app.a.api_key),
                json={"format": "json", "job_ids": [job.job_id], "workbook_locale": locale},
            )
            assert r.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                _, a, b = book[sheet].values
                assert [a[5], b[5]] == parties
                assert a[6:10] == ("合同编号（甲方）", "0000123", "1", ids["party_a"]["atom_id"])
                assert b[6:10] == ("乙方合同编号", "EX2026-4052（B）", "1", ids["party_b"]["atom_id"])


def test_prior_contract_date_review_keeps_warning_and_source(app: App) -> None:
    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "原合同的签订日期：2024-02-29"
    del lines[1:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:sign_date")
    _, key = _principal(app, "date-auditor", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(key, item).json()
        assert view["missing_source"] and view["page_clues"] == [
            {"page_index": 0, "term": "签订日期", "date_warning": True}
        ]
        receipt = api.evidence(key, {"fields": ["sign_date"], "pages": [0], "text": "签订日期"}, item).json()
        row = next(h for h in receipt["hits"] if h["kind"] == "line")
        assert row["text"] == lines[0]["text"] and row["date_warning"]


def test_prior_contract_number_review_keeps_warning_and_source(app: App) -> None:
    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "原合同的合同编号：EX-001"
    del lines[1:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:contract_no")
    _, key = _principal(app, "number-auditor", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(key, item).json()
        assert view["missing_source"] and view["page_clues"] == [
            {"page_index": 0, "term": "合同编号", "number_warning": True}
        ]
        receipt = api.evidence(
            key, {"fields": ["contract_no"], "pages": [0], "text": "合同编号"}, item
        ).json()
        row = next(h for h in receipt["hits"] if h["kind"] == "line")
        assert row["text"] == lines[0]["text"] and row["number_warning"]

        import openpyxl

        archive = c.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            sheet = book["缺失字段定位"]
            lookup = next(r for r in sheet.values if r[3] == "contract_no")
            assert lookup[4:6] == ("1", "合同编号") and "引用其他合同" in lookup[6]
            assert lookup[-2:] == (item, job.job_id)
            assert all("EX-001" not in str(cell.value) for line in sheet for cell in line)


def test_invoice_lines_hold_consistent_printed_totals(app: App) -> None:
    from decimal import Decimal

    sample = generate_invoice(820, rows=3)
    value = Decimal(sample.ground_truth["line_items"][0]["amount"])
    for line in sample.ground_truth["pages"][0]["lines"]:
        if line["text"] == f"{value:,.2f}":
            line["text"] = f"{value + Decimal('0.01'):,.2f}"
            break
    else:
        pytest.fail("missing synthetic amount")
    job = app.submit(sample, options=INVOICE)
    app.ctx.runner().run_until_idle()
    _, reviewer = _principal(app, "line-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        for name in ("amount_ex_tax", "total"):
            item = _item(app, job.job_id, "field:" + name)
            view = api.item(reviewer, item)
            assert "INVOICE_NET_MISMATCH" in view.json()["reason_codes"]
            rc = api.evidence(reviewer, {"fields": [name]}, item).json()["receipt_id"]
            result = api.decide(reviewer, item, view.headers["ETag"], decision="accept", receipt_id=rc)
            assert (result.status_code, result.json()["code"]) == (422, "INVALID_DECISION")


def test_unprinted_derived_invoice_total_needs_observed_source(app: App) -> None:
    sample = generate_invoice(100, rows=2)
    lines = sample.ground_truth["pages"][0]["lines"]
    assert lines.pop()["text"].startswith("价税合计")
    job = app.submit(sample, options=INVOICE)
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:total")
    _, reviewer = _principal(app, "derived-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        view = api.item(reviewer, item)
        assert view.json()["missing_source"]
        assert "DERIVED_NOT_OBSERVED" in view.json()["reason_codes"]
        proof = api.evidence(reviewer, {"fields": ["tax_amount", "amount_ex_tax"]}, item).json()
        for decision, value, code in (
            ("accept", None, "INVALID_DECISION"),
            ("correct", "3723.86", "EVIDENCE_NOT_OBSERVED"),
        ):
            res = api.decide(
                reviewer,
                item,
                view.headers["etag"],
                decision=decision,
                value=value,
                receipt_id=proof["receipt_id"],
            )
            assert res.json()["code"] == code


@pytest.mark.parametrize("tail,valid", [("0", True), ("1", False)])
def test_select_both_amount_fragments_for_independent_review(app_any: App, tail, valid):
    app = app_any
    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "服务报酬总额为：人民币（大写）壹仟元整_（￥1000.0"
    lines[1]["text"] = tail + "）（含税），其中，不含税价人民币玖佰元"
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, first = _principal(app, "pair-first", {"reviewer"})
    _, second = _principal(app, "pair-second", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(first, item)
        tag = view.headers["etag"]
        atom = view.json()["page_clues"][0]["context_atom"]
        browse = api.evidence(first, {"atoms": [atom], "adjacent": 2}, item).json()
        pair = next(h["wrapped_digits"] for h in browse["hits"] if h.get("wrapped_digits"))
        query = {"required": [atom, pair["tail_atom"]]}
        selected = api.evidence(first, query, item).json()
        assert bool(selected.get("wrapped_selection")) == valid

        def save(key, etag, receipt, amount):
            return api.decide(
                key, item, etag, decision="correct", value=amount, receipt_id=receipt["receipt_id"]
            )

        assert save(first, tag, selected, "1000.01").status_code == 409
        result = save(first, tag, selected, "1000.00")
        if not valid:
            assert result.status_code == 409
            return
        assert result.status_code == 201 and result.json()["status"] == "awaiting_second_review"
        other = api.evidence(second, query, item).json()
        done = save(second, result.headers["etag"], other, "1000.00")
        assert done.status_code == 201
        url = f"/api/v1/jobs/{job.job_id}/result"
        reviewed = c.get(url + "?view=reviewed", headers=_h(second)).json()
        field = next(f for f in reviewed["fields"] if f["name"] == "amount")
        assert field["normalized"] == "1000.00" and field["disposition"] == "accepted"
        refs = field["evidence"]
        assert [e["atom_id"] for e in refs] == query["required"]
        assert [reviewed["document"]["text"][slice(*e["text_span"])] for e in refs] == ["￥1000.0", "0"]
        original = c.get(url, headers=_h(second)).json()
        assert next(f for f in original["fields"] if f["name"] == "amount")["normalized"] is None

        import openpyxl

        from omniocr.domain.evidence import EvidenceRef, resolve_evidence
        from omniocr.domain.ir import DocumentRevision

        doc = DocumentRevision.model_validate(original["document"])
        renders = {int(k): v for k, v in original["page_artifacts"].items()}
        for ref, literal in zip(refs, ["￥1000.0", "0"], strict=True):
            resolved = resolve_evidence(EvidenceRef.model_validate(ref), doc, renders)
            assert resolved.ok and resolved.text == literal
        archive = c.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            cited = [r for r in book["证据定位"].values if r[2:4] == ("amount", "当前引用")]
            assert [r[5] for r in cited] == query["required"]
            for row, ref in zip(cited, refs, strict=True):
                assert row[4] == "1" and json.loads(row[8]) == ref["polygon"]
                assert row[10] == ref["artifact_id"]
                assert row[11].startswith(f"#/jobs/{job.job_id}/source/")


def test_service_fee_context_does_not_promote_percentage_or_net_amount(app: App) -> None:
    sample = generate_invoice(23)
    lines = sample.ground_truth["pages"][0]["lines"]
    for line, literal in zip(
        lines,
        [
            "合同金额说明",
            "服务费用人民币伍万元整（￥50000",
            "元），其中不含税金额为人民币肆万元整（￥40000元）。",
            "50%合同价款，即人民币贰万伍仟元整（￥25000.00元）",
        ],
        strict=False,
    ):
        line["text"] = literal
    del lines[4:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "fee-reviewer", {"reviewer"})
    _, viewer = _principal(app, "fee-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        view = api.item(reviewer, item).json()
        assert view["missing_source"]
        assert view["source_field"]["raw"] is None and view["source_field"]["normalized"] is None
        clue = view["page_clues"][0]
        assert clue["service_fee"] and "50000" not in json.dumps(clue)
        assert "page_clues" not in api.item(viewer, item).json()
        query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2, "limit": 5}
        hits = api.evidence(reviewer, query, item).json()["hits"]
        assert not any("price_hint" in h or "wrapped_digits" in h for h in hits)
        assert [h["service_fee"] for h in hits if "service_fee" in h] == [
            {"words": "伍万元整", "digits": "50000", "check": "match"}
        ]
        (selected,) = api.evidence(reviewer, {"required": [clue["context_atom"]]}, item).json()["hits"]
        assert "service_fee" not in selected

        import openpyxl

        archive = client.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            sheet = book["缺失字段定位"]
            row = next(r for r in sheet.values if r[3] == "amount")
            assert row[4:6] == ("1", clue["term"]) and "服务费" in row[6]
            assert row[-2:] == (item, job.job_id)
            assert all("50000" not in str(cell.value) for line in sheet for cell in line)
            assert "跨行金额核对" not in book.sheetnames


def test_referenced_invoice_is_not_acceptable_evidence_for_a_missing_number(app: App) -> None:
    sample = generate_invoice(829, rows=2)
    for line in sample.ground_truth["pages"][0]["lines"]:
        if line["text"].startswith("发票号码"):
            line["text"] = "原" + line["text"]
            break
    else:
        pytest.fail("missing synthetic invoice number")
    job = app.submit(sample, options=INVOICE)
    app.ctx.runner().run_until_idle()
    _, key = _principal(app, "invoice-reference-reviewer", {"reviewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        item = _item(app, job.job_id, "field:invoice_no")
        view = api.item(key, item)
        assert "INVOICE_REFERENCE" in view.json()["reason_codes"]
        assert view.json()["missing_source"] and view.json()["requires_second_review"]
        receipt = api.evidence(key, {"fields": ["invoice_no"]}, item).json()["receipt_id"]
        decision = api.decide(key, item, view.headers["etag"], decision="accept", receipt_id=receipt)
        assert decision.status_code == 422


def test_invoice_reference_survives_preview_review_and_batch_workbook(app: App) -> None:
    import openpyxl

    sample = generate_invoice(21400, rows=1, reference_line="原发票号码：87654321")
    job = app.submit(sample, options=INVOICE)
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:invoice_no")
    _, key = _principal(app, "reference-review", {"reviewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        preview = client.get(
            f"/api/v1/jobs/{job.job_id}/result?projection=preview", headers=_h(app.a.api_key)
        )
        row = next(f for f in preview.json()["fields"] if f["path"] == "invoice_no")
        assert row["normalized"] == sample.ground_truth["fields"]["invoice_no"]
        assert "INVOICE_REFERENCE" in row["alerts"]
        receipt = api.evidence(key, {"fields": ["invoice_no"]}, item).json()
        refs = receipt["alternatives"]
        assert len(refs) == 2
        assert all(a["invoice_reference"] and a["value"] == "87654321" for a in refs)
        single = api.evidence(key, {"required": [refs[0]["atom_id"]]}, item).json()
        assert single["alternatives"] == []
        for locale, sheet, hint in [("zh-CN", "待审核", "原票"), ("en", "Pending", "referenced")]:
            r = client.post(
                "/api/v1/exports/batch",
                headers=_h(app.a.api_key),
                json={"format": "json", "job_ids": [job.job_id], "workbook_locale": locale},
            )
            assert r.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                pending = next(row for row in book[sheet].values if "field:invoice_no" in row)
                assert hint in pending[pending.index("field:invoice_no") + 2]


@pytest.mark.parametrize(
    "words,warning,tip", [("壹仟", "mismatch", "不一致"), ("壹任", "unreadable", "无法核算")]
)
def test_adjacent_price_warning_withholds_draft_and_exported_value(app: App, words, warning, tip):
    import openpyxl

    sample = generate_invoice(23)
    lines = sample.ground_truth["pages"][0]["lines"]
    lines[0]["text"] = "人民币（大写）" + words
    lines[1]["text"] = "壹佰叁拾元整（￥1,180.00）（含税）"
    del lines[2:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:amount")
    _, reviewer = _principal(app, "adjacent-reviewer", {"reviewer"})
    _, viewer = _principal(app, "adjacent-viewer", {"viewer"})
    with TestClient(create_app(app.ctx)) as client:
        api = Api(client, job.document_id)
        view = api.item(reviewer, item).json()
        clue = view["page_clues"][0]
        assert view["missing_source"] and clue["price_warning"] == warning
        assert "price_hint" not in clue and "1,180" not in json.dumps(clue)
        assert "page_clues" not in api.item(viewer, item).json()
        query = {"atoms": [clue["context_atom"]], "pages": [0], "adjacent": 2, "limit": 5}
        hits = api.evidence(reviewer, query, item).json()["hits"]
        assert len(hits) == 2 and all("price_hint" not in h for h in hits)
        tail = next(h for h in hits if h["atom_id"] != clue["context_atom"])
        assert tail["price_label_atom"] == clue["context_atom"]
        assert tail["price_warning"] == warning
        (single,) = api.evidence(reviewer, {"required": [tail["atom_id"]]}, item).json()["hits"]
        assert (
            "price_warning" not in single and "price_hint" not in single and "price_label_atom" not in single
        )
        archive = client.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            row = next(r for r in book["缺失字段定位"].values if r[3] == "amount")
            assert tip in row[6] and "1,180" not in row[6]


def test_signature_date_links_keep_noisy_text_and_export_guidance(app: App) -> None:
    import openpyxl

    sample = generate_invoice(21)
    lines = sample.ground_truth["pages"][0]["lines"]
    texts = ["甲方授权代表（签字）：", "2025年03月01日", "乙方授权代表（签字）：", "2025年03月>2日"]
    for line, literal in zip(lines[:4], texts, strict=True):
        line["text"] = literal
    del lines[4:]
    job = app.submit(sample, options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:sign_date")
    _, key = _principal(app, "signature-date-auditor", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        view = api.item(key, item).json()
        assert view["missing_source"]
        links = view["page_clues"][0]["date_lines"]
        assert len(links) == 2
        for link, expected in zip(links, texts[1::2], strict=True):
            atom = link["context_atom"]
            query = {"fields": ["sign_date"], "pages": [0], "atoms": [atom], "adjacent": 2, "limit": 5}
            receipt = api.evidence(key, query, item).json()
            assert next(h["text"] for h in receipt["hits"] if h["atom_id"] == atom) == expected
        archive = c.post(
            "/api/v1/exports/batch",
            headers=_h(app.a.api_key),
            json={"format": "xlsx", "job_ids": [job.job_id], "workbook_locale": "zh-CN"},
        )
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
            row = next(r for r in book["缺失字段定位"].values if r[3] == "sign_date")
            assert "2 处日期" in row[6] and row[-2:] == (item, job.job_id)
            assert "2025" not in row[6]
