"""Review authority and evidence after a different worker publishes a new revision."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.integration.test_review_handoff import Api, _h, _item, _principal, _run

from omniocr.api.app import create_app
from omniocr.storage.models import ReviewDecisionRow, ReviewItem

pytestmark = pytest.mark.integration


def rerun(c, app, jid, key):
    res = c.post(f"/api/v1/jobs/{jid}/rerun", headers=_h(app.a.api_key, **{"Idempotency-Key": key}))
    assert res.status_code == 202, res.text
    app.ctx.runner().run_until_idle()
    return res.json()["job_id"]


def queue(c, key, **params):
    resp = c.get("/api/v1/reviews", params=params, headers=_h(key))
    assert resp.status_code == 200, resp.text
    return {r["id"]: r for r in resp.json()["reviews"]}


def test_revision_advanced_keeps_history_out_of_active_queue(app):
    jid, doc = _run(app, seed=36124)
    item = _item(app, jid, "field:total")
    key = app.a.api_key
    with TestClient(create_app(app.ctx)) as c:
        next_job = rerun(c, app, jid, "new-total")
        target = _item(app, next_job, "field:total")
        assert item not in queue(c, key, status="open")
        assert queue(c, key, status="stale")[item]["status"] == "stale"
        assert queue(c, key, status="all", job_id=jid)[item]["status"] == "stale"
        assert target in queue(c, key, status="pending")
        assert target not in queue(c, key, status="stale")
        view = Api(c, doc).item(key, item).json()
        assert view["latest_job_id"] == next_job and view["latest_review_id"] == target
        assert list(queue(c, key, status="all", job_id=next_job, review_id=target)) == [target]
        assert not queue(c, key, status="all", job_id=jid, review_id=target)
        assert not queue(c, app.b.api_key, status="all", job_id=next_job, review_id=target)


def test_reassignment_cannot_reset_pending_approval(app):
    jid, doc = _run(app, seed=36125)
    item = _item(app, jid, "field:total")
    who, first = _principal(app, "first", {"reviewer"})
    _, second = _principal(app, "second", {"reviewer"})
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, doc)
        receipt = api.evidence(first, {"fields": ["total"]}, item).json()["receipt_id"]
        proposal = api.decide(
            first, item, api.item(first, item).headers["etag"], decision="accept", receipt_id=receipt
        )
        assert proposal.status_code == 201 and proposal.json()["status"] == "awaiting_second_review"
        tag = proposal.headers["etag"]
        for person in (who, None):
            result = api.assign(app.a.api_key, item, tag, person)
            assert (result.status_code, result.json().get("code")) == (409, "AWAITING_SECOND_REVIEW")
        assert api.item(second, item).headers["etag"] == tag
        receipt = api.evidence(second, {"fields": ["total"]}, item).json()["receipt_id"]
        done = api.decide(second, item, tag, decision="accept", receipt_id=receipt)
        assert [d["stage"] for d in done.json()["decisions"]] == ["proposal", "approval"]


@pytest.mark.parametrize("duplicate", [False, True], ids=["independent", "retry"])
def test_interrupted_double_submission(app, duplicate):
    jid, doc = _run(app, seed=36126 + int(duplicate))
    item = _item(app, jid, "field:total")
    principals = [_principal(app, f"party-{i}", {"reviewer"}) for i in range(3)]
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, doc)
        first = principals[0][1]
        tag = api.item(first, item).headers["etag"]

        def observe(key):
            return api.evidence(key, {"fields": ["total"]}, item).json()["receipt_id"]

        rc = [observe(k) for _, k in principals[:2]]
        barrier = Barrier(2, timeout=10)

        def submit(i, wait=True):
            if wait:
                barrier.wait()
            return c.post(
                f"/api/v1/reviews/{item}/decisions",
                headers=_h(principals[i][1], **{"If-Match": tag, "Idempotency-Key": "retry-total"}),
                json={"decision": "accept", "receipt_id": rc[i]},
            )

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(submit, [0, 0 if duplicate else 1]))
        with app.ctx.db.tenant_session(app.a.scope) as s:
            assert (
                len(
                    s.scalars(select(ReviewDecisionRow).where(ReviewDecisionRow.review_item_id == item)).all()
                )
                == 1
            )
        if duplicate:
            assert sorted(r.status_code for r in responses) == [200, 201]
            assert sum(bool(r.json().get("replayed")) for r in responses) == 1
            rerun(c, app, jid, "replacement")
            latest = rerun(c, app, jid, "replacement2")
            replay = submit(0, False).json()
            assert replay["replayed"] and replay["status"] == "stale"
            assert replay["latest_review_id"] == _item(app, latest, "field:total")
            assert not replay["decisions"][0]["effective"]
            assert item not in queue(c, first, status="awaiting_second_review")
            cursor = None
            ids = []
            for _ in range(100):
                params = {"status": "stale", "limit": 1}
                if cursor:
                    params["cursor"] = cursor
                page = c.get("/api/v1/reviews", params=params, headers=_h(first)).json()
                ids.extend(r["id"] for r in page["reviews"])
                cursor = page["next_cursor"]
                if not cursor:
                    break
            assert not cursor and item in ids and len(ids) == len(set(ids)) > 1
            assert set(ids) == set(queue(c, first, status="stale"))
            return
        assert sorted(r.status_code for r in responses) == [201, 412]
        loser = next(i for i, r in enumerate(responses) if r.status_code == 412)
        second = principals[loser][1]
        tag = api.item(second, item).headers["etag"]
        old = api.decide(second, item, tag, decision="accept", receipt_id=rc[loser])
        assert old.json()["code"] == "EVIDENCE_NOT_OBSERVED"
        conflict = api.decide(second, item, tag, decision="reject", receipt_id=observe(second))
        assert conflict.json()["decisions"][-1]["stage"] == "disagreement"
        tag = conflict.headers["etag"]
        for party, _ in principals[:2]:
            result = api.assign(app.a.api_key, item, tag, party)
            assert (result.status_code, result.json()["code"]) == (403, "ARBITER_NOT_INDEPENDENT")
        arbiter, key = principals[2]
        assigned = api.assign(app.a.api_key, item, tag, arbiter)
        final = api.decide(key, item, assigned.headers["etag"], decision="accept", receipt_id=observe(key))
        assert final.json()["decisions"][-1]["stage"] == "arbitration"


def test_ambiguous_successor_and_old_approved_proposal(app):
    from omniocr.domain.ids import new_id

    jid, doc = _run(app, seed=36128, rows=40)
    item = _item(app, jid, "field:total")
    key = app.a.api_key
    with TestClient(create_app(app.ctx)) as c:
        api = Api(c, doc)
        for label in ("first", "second"):
            _, rk = _principal(app, label, {"reviewer"})
            rc = api.evidence(rk, {"fields": ["total"]}, item).json()["receipt_id"]
            decision = api.decide(
                rk, item, api.item(rk, item).headers["etag"], decision="accept", receipt_id=rc
            )
            assert decision.status_code == 201
        assert decision.json()["decisions"][-1]["effective"]
        new_job = rerun(c, app, jid, "new-continued")
        target = _item(app, new_job, "field:total")
        with app.ctx.db.tenant_session(app.a.scope) as s:
            candidate = s.get(ReviewItem, target)
            s.add(
                ReviewItem(
                    id=new_id("rvw"),
                    workspace_id=candidate.workspace_id,
                    tenant_id=candidate.tenant_id,
                    document_id=doc,
                    job_id=new_job,
                    revision=candidate.revision,
                    target=candidate.target,
                    status="open",
                )
            )
        assert item not in queue(c, key, status="stale")
        history = api.item(key, item).json()
        assert history["status"] == decision.json()["status"]
        assert history["latest_job_id"] == new_job and "latest_review_id" not in history
        assert all(
            not d["effective"] and d["stale_reason"] == "REVISION_SUPERSEDED" for d in history["decisions"]
        )
        assert not api.item(key, target).json()["decisions"]
        resp = c.get("/api/v1/reviews", headers=_h(key), params={"review_id": target})
        assert resp.status_code == 422
