"""Current, batch-scoped review work through authenticated HTTP and real decision receipts."""

import io

import pytest
from fastapi.testclient import TestClient
from tests.integration.test_review_handoff import INVOICE, Api, _h, _item, _principal

from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


def _submit(app, seed, group="batch-review-test-01"):
    doc = generate_invoice(seed, rows=3)
    app.register(doc)
    return app.ctx.intake.submit(
        app.a.scope, f"发票-{seed}.pdf", io.BytesIO(doc.pdf), f"review-{seed}", INVOICE, batch_key=group
    )


def test_batch_visibility_counts_cursor_and_supersession(app_any):
    app = app_any
    one, two = _submit(app, 21), _submit(app, 22)
    _submit(app, 23, "batch-review-test-02")
    _, key = _principal(app, "auditor", {"reviewer"})
    _, view = _principal(app, "reader", {"viewer"})
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx)) as c:
        path = f"/api/v1/batches/{one.batch_id}/reviews"

        def query(actor=key, **filters):
            r = c.get(path, params=filters, headers=_h(actor))
            assert r.status_code == 200, r.text
            return r.json()

        first = query(limit=1)
        assert len(first["reviews"]) == 1 and first["next_cursor"]
        rest = query(cursor=first["next_cursor"])
        all_rows = first["reviews"] + rest["reviews"]
        counts = first["counts"]
        assert sum(first["kinds"].values()) == first["matched"]
        for kind, total in first["kinds"].items():
            assert query(kind=kind)["matched"] == total
        assert counts == rest["counts"] and counts["files"] == 2
        assert len({r["id"] for r in all_rows}) == len(all_rows) == counts["pending"] == first["matched"]
        assert {r["job_id"] for r in all_rows} == {one.job_id, two.job_id}
        assert {r["filename"] for r in all_rows} == {"发票-21.pdf", "发票-22.pdf"}
        assert all(r["access"] == "available" for r in all_rows)
        assert query(view, queue="available")["matched"] == 0
        assert query(app.a.api_key, queue="available")["matched"] == 0
        assert all(r["access"] == "read_only" for r in query(view)["reviews"])
        assert query(app.b.api_key)["counts"]["pending"] == 0
        assert all(r["job_id"] == one.job_id for r in query(document_id=one.document_id)["reviews"])
        assert c.get(path, params={"cursor": "!"}, headers=_h(key)).status_code == 400
        assert c.get(path, params={"kind": "unknown"}, headers=_h(key)).status_code == 422
        sdk = Client(str(c.base_url), key, http=c)
        assert sdk.batch_reviews(one.batch_id, limit=1) == first
        assert c.get(path, params={"focus": "unknown"}, headers=_h(key)).status_code == 422
        totals = [row for row in all_rows if row["target"] == "field:total"]
        assert len(totals) == first["focuses"]["amount"] == 2
        assert query(focus="amount")["reviews"] == totals
        assert not any(query(app.b.api_key)["focuses"].values())
        for focus, expected in first["focuses"].items():
            scoped = sdk.batch_reviews(one.batch_id, focus=focus)
            assert expected == scoped["matched"] == sum(scoped["kinds"].values())
            assert scoped["focuses"] == first["focuses"]
        narrowed = query(focus="amount", document_id=one.document_id, kind=totals[0]["kind"])
        assert narrowed["focuses"]["amount"] == 1
        assert narrowed["reviews"] == [
            row
            for row in totals
            if row["document_id"] == one.document_id and row["kind"] == totals[0]["kind"]
        ]
        job = c.post(f"/api/v1/jobs/{one.job_id}/rerun", headers=_h(app.a.api_key)).json()["job_id"]
        app.ctx.runner().run_until_idle()
        current = query()
        assert {r["job_id"] for r in current["reviews"]} == {job, two.job_id}
        assert {r["revision"] for r in current["reviews"] if r["job_id"] == job} == {2}
        assert c.delete(f"/api/v1/documents/{two.document_id}", headers=_h(app.a.api_key)).is_success
        assert query()["counts"]["files"] == 1
        assert not query(document_id=two.document_id)["reviews"]


def test_claims_second_review_and_arbitration_are_personalized(app_any):
    app = app_any
    job = _submit(app, 25)
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "field:total")
    keys = [_principal(app, "audit-" + str(i), {"reviewer"})[1] for i in range(3)]
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        path = f"/api/v1/batches/{job.batch_id}/reviews"

        def match(n, queue="pending"):
            result = c.get(path, headers=_h(keys[n]), params={"queue": queue})
            assert result.status_code == 200, result.text
            return next((r for r in result.json()["reviews"] if r["id"] == item), None)

        def decide(n, decision):
            k = keys[n]
            evidence = api.evidence(k, {"fields": ["total"]}, item).json()
            return api.decide(
                k,
                item,
                api.item(k, item).headers["etag"],
                decision=decision,
                receipt_id=evidence["receipt_id"],
            )

        headers = _h(keys[0], **{"If-Match": api.item(keys[0], item).headers["etag"]})
        assert c.post(f"/api/v1/reviews/{item}/claim", headers=headers).status_code == 200
        assert match(0, "mine")["access"] == "mine"
        assert not match(1, "available") and match(1)["access"] == "other"
        assert decide(0, "accept").status_code == 201
        assert not match(0, "available") and match(0, "second")["access"] == "independent"
        assert match(1, "available")["stage"] == "second"
        assert decide(1, "reject").status_code == 201
        assert not match(0, "available") and not match(1, "available")
        assert match(0, "arbitration")["access"] == "independent"
        assert match(2, "available")["stage"] == "arbitration"
        assert decide(2, "accept").status_code == 201
        assert not match(2) and match(2, "resolved")["status"] == "resolved"


def test_coverage_item_binds_only_its_page_and_all_regions(app):
    from omniocr.data_factory.synth import generate

    doc = generate(808, pages=2)
    for i in (3, 1):
        doc.ground_truth["pages"][1]["lines"].pop(i)
    app.register(doc)
    job = app.ctx.intake.submit(
        app.a.scope,
        "scans.pdf",
        io.BytesIO(doc.pdf),
        "two-gaps",
        {
            "native_text": "off",
            "repair": "off",
            "fields": [{"name": "annex", "critical": True, "aliases": ["附件首项"]}],
        },
        batch_key="batch-gap-review-01",
    )
    app.ctx.runner().run_until_idle()
    item = _item(app, job.job_id, "page:1")
    _, key = _principal(app, "audit", {"reviewer"})
    _, other = _principal(app, "alternative", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, job.document_id)
        path = f"/api/v1/batches/{job.batch_id}/reviews"
        result = c.get(path, headers=_h(key), params={"kind": "page"}).json()
        assert item in [r["id"] for r in result["reviews"]]
        missing = c.get(path, headers=_h(key), params={"kind": "missing"}).json()
        assert missing["matched"] == 1 and missing["reviews"][0]["target"] == "field:annex"
        etag = api.item(key, item).headers["etag"]
        assert api.evidence(key, {"pages": [0]}, item).status_code == 409
        q = {"pages": [1], "limit": 1}
        first = api.evidence(key, q, item).json()
        assert first["pages"] == [1]
        assert first["truncated"] and not first["coverage"]["complete"]
        assert len(first["regions"]) == 1
        assert first["regions"][0]["page_index"] == 1 and first["regions"][0]["gap_index"] == 0
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=first["receipt_id"]).status_code == 409
        )
        assert api.evidence(other, q, item, previous_receipt_id=first["receipt_id"]).status_code == 409
        last = api.evidence(
            key, {"pages": [1], "limit": 200}, item, previous_receipt_id=first["receipt_id"]
        ).json()
        assert last["regions"][0]["gap_index"] == 1
        assert last["coverage"]["complete"] and last["page_view"]["end"] == last["page_view"]["count"]
        assert last["digest"] != first["digest"]
        assert api.evidence(key, q, item, previous_receipt_id=last["receipt_id"]).status_code == 409
        assert (
            api.decide(key, item, etag, decision="accept", receipt_id=last["receipt_id"]).status_code == 201
        )


def test_batch_comparison_uses_committed_pages_and_matches_trace(app_any):
    app = app_any
    a, b = _submit(app, 41), _submit(app, 42)
    _, viewer = _principal(app, "batch-view-only", {"viewer"})
    with TestClient(create_app(app.ctx)) as c:
        client = Client(str(c.base_url), app.a.api_key, http=c)
        assert all(
            "comparison" not in row["progress"]
            for row in client.jobs(batch_id=a.batch_id, include_steps=True)
        )
        app.ctx.runner().run_until_idle()
        rows = list(client.jobs(batch_id=a.batch_id, include_steps=True, page_size=1))
        assert {row["job_id"] for row in rows} == {a.job_id, b.job_id}
        for row in rows:
            summary = row["progress"]["comparison"]
            nodes = c.get(f"/api/v1/jobs/{row['job_id']}/trace", headers=_h(app.a.api_key)).json()["nodes"]
            outcomes = next(n["page_outcomes"] for n in nodes if n["stage"] == "reconcile")
            assert summary["pages"] == len(outcomes) > 0
            for reason in ("agree", "conflict", "single_lineage", "optional_missing", "no_comparable_text"):
                assert summary[reason] == sum(p["comparison"] == reason for p in outcomes)
            assert summary["multiple_lineages"] == sum(p["sources"] >= 2 for p in outcomes)
        minimal = c.get("/api/v1/jobs", params={"include_progress": True}, headers=_h(app.a.api_key)).json()[
            "jobs"
        ]
        assert all("comparison" not in row["progress"] for row in minimal)
        assert all(
            "comparison" not in row["progress"]
            for row in Client(str(c.base_url), viewer, http=c).jobs(batch_id=a.batch_id, include_steps=True)
        )
        assert not list(
            Client(str(c.base_url), app.b.api_key, http=c).jobs(batch_id=a.batch_id, include_steps=True)
        )
