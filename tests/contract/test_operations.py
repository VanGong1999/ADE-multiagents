"""FR-09 operation endpoints, FR-28.4 capabilities, FR-32.4 usage and cursor pagination."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import CONTRACT_FIELDS

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.storage.models import RevisionRow

pytestmark = pytest.mark.contract


@pytest.fixture
def client(app):
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        c.app_fixture = app  # type: ignore[attr-defined]
        yield c


def H(t, **extra):
    return {"Authorization": f"Bearer {t.api_key}", **extra}


def _done(client, seed=7, key="k1"):
    app = client.app_fixture
    doc = generate(seed)
    app.register(doc)
    r = client.post(
        "/api/v1/jobs",
        headers=H(app.a, **{"Idempotency-Key": key}),
        files={"file": ("contract.pdf", doc.pdf, "application/pdf")},
        data={"options": json.dumps({"fields": CONTRACT_FIELDS})},
    )
    assert r.status_code == 202, r.text
    app.ctx.runner().run_until_idle()
    return r.json(), doc


def _revisions(app, document_id):
    with app.ctx.db.tenant_session(app.a.scope) as s:
        return s.execute(
            select(RevisionRow.revision, RevisionRow.ir_sha256).where(RevisionRow.document_id == document_id)
        ).all()


def _viewer(app):
    ids = IdentityService(app.ctx.db)
    boot = ids.bootstrap("tenant-v")
    admin = ids.authenticate(boot.api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "viewer", {"viewer"}))

    class T:
        api_key = key

    return T


def test_inspect_reports_pages_without_names(client) -> None:
    job, doc = _done(client)
    app = client.app_fixture
    r = client.get(f"/api/v1/documents/{job['document_id']}/inspect", headers=H(app.a))
    assert r.status_code == 200, r.text
    body = r.json()
    assert "filename" not in body and "contract.pdf" not in r.text
    assert body["revisions"][0]["revision"] == 1
    assert len(body["pages"]) == len(doc.ground_truth["pages"])
    assert all(p["page_number"] == p["page_index"] + 1 for p in body["pages"])
    assert sum(p["atoms"].get("line", 0) for p in body["pages"]) > 0
    other = client.get(f"/api/v1/documents/{job['document_id']}/inspect", headers=H(app.b))
    assert other.status_code == 404


def test_verify_summarises_evidence(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    url = f"/api/v1/documents/{job['document_id']}/verify"
    r = client.post(url, headers=H(app.a), json={})
    assert r.status_code == 200, r.text
    fields = {f["field"]: f for f in r.json()["fields"]}
    assert fields["contract_no"]["status"] == "verified"
    assert fields["contract_no"]["verified"] == fields["contract_no"]["evidence"] >= 1
    assert client.post(url, headers=H(app.a), json={"fields": ["nope"]}).json()["code"] == "UNKNOWN_FIELD"
    assert client.post(url, headers=H(app.a), json={"bogus": 1}).status_code == 422


def test_extract_on_pinned_revision_does_not_mutate(client) -> None:
    job, doc = _done(client)
    app = client.app_fixture
    before = _revisions(app, job["document_id"])
    url = f"/api/v1/documents/{job['document_id']}/extract"
    a = client.post(url, headers=H(app.a), json={"revision": 1, "schema": {"template": "purchase_contract"}})
    assert a.status_code == 200, a.text
    inline = {
        "title": "only_no",
        "type": "object",
        "additionalProperties": False,
        "properties": {"contract_no": {"type": "string", "x-omniocr": {"aliases": ["合同编号"]}}},
    }
    b = client.post(url, headers=H(app.a), json={"revision": 1, "schema": {"inline": inline}})
    assert b.status_code == 200, b.text
    ja, jb = a.json(), b.json()
    assert ja["revision_sha256"] == jb["revision_sha256"] and ja["persisted"] is False
    assert ja["schema"]["digest"] != jb["schema"]["digest"]
    fa = {f["name"]: f for f in ja["fields"]}
    assert fa["contract_no"]["raw"] == doc.ground_truth["fields"]["contract_no"]
    assert [f["name"] for f in jb["fields"]] == ["contract_no"]
    assert all(f["disposition"] != "accepted" for f in ja["fields"])
    assert _revisions(app, job["document_id"]) == before
    bad = client.post(url, headers=H(app.a), json={"schema": {"template": "nope"}})
    assert bad.status_code == 422 and bad.json()["code"] == "UNKNOWN_TEMPLATE"
    viewer = _viewer(app)
    assert (
        client.post(url, headers=H(viewer), json={"schema": {"template": "vat_invoice"}}).status_code == 403
    )


def test_classify_split_section(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    r = client.post(f"/api/v1/documents/{job['document_id']}/classify", headers=H(app.a), json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["document_label"] == "purchase_contract", body["pages"]
    ranges = body["ranges"]
    assert ranges[0]["start"] == 0 and ranges[-1]["end"] == len(body["pages"])
    assert all(x["end"] == y["start"] for x, y in zip(ranges, ranges[1:], strict=False))
    assert all(s["end_page"] > s["page_index"] for s in body["sections"])
    bad = client.post(
        f"/api/v1/documents/{job['document_id']}/classify", headers=H(app.a), json={"templates": ["x"]}
    )
    assert bad.json()["code"] == "UNKNOWN_TEMPLATE"


def test_evaluate_needs_ground_truth_for_accuracy(client) -> None:
    job, doc = _done(client)
    app = client.app_fixture
    url = f"/api/v1/documents/{job['document_id']}/evaluate"
    r = client.post(url, headers=H(app.a), json={}).json()
    assert r["accuracy"] is None and r["accuracy_reason"] == "NO_GROUND_TRUTH" and r["coverage"] is not None
    truth = {"contract_no": doc.ground_truth["fields"]["contract_no"], "amount": "1"}
    r = client.post(url, headers=H(app.a), json={"ground_truth": truth}).json()
    per = {p["field"]: p["outcome"] for p in r["per_field"]}
    assert per == {"contract_no": "correct", "amount": "wrong"} and r["accuracy"] == 0.5


def test_parse_creates_next_revision_and_compare(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    doc_id = job["document_id"]
    r = client.post(
        f"/api/v1/documents/{doc_id}/parse",
        headers=H(app.a, **{"Idempotency-Key": "re1"}),
        json={"options": {"fields": CONTRACT_FIELDS}},
    )
    assert r.status_code == 202, r.text
    again = client.post(
        f"/api/v1/documents/{doc_id}/parse",
        headers=H(app.a, **{"Idempotency-Key": "re1"}),
        json={"options": {"fields": CONTRACT_FIELDS}},
    )
    assert again.status_code == 200 and again.json()["job_id"] == r.json()["job_id"]
    app.ctx.runner().run_until_idle()
    assert sorted(x[0] for x in _revisions(app, doc_id)) == [1, 2]
    c = client.get(f"/api/v1/documents/{doc_id}/compare?base=1&other=2", headers=H(app.a))
    assert c.status_code == 200, c.text
    assert c.json()["base"]["revision"] == 1 and c.json()["other"]["revision"] == 2
    missing = client.post("/api/v1/documents/doc_missing/parse", headers=H(app.a), json={})
    assert missing.status_code == 404


def test_compare_reports_both_values_for_changed_fields(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    doc_id = job["document_id"]
    r = client.post(
        f"/api/v1/documents/{doc_id}/parse",
        headers=H(app.a, **{"Idempotency-Key": "re-narrow"}),
        json={"options": {"fields": CONTRACT_FIELDS[:1]}},
    )
    assert r.status_code == 202, r.text
    app.ctx.runner().run_until_idle()
    base = client.get(f"/api/v1/jobs/{job['job_id']}/result", headers=H(app.a)).json()
    before = {f["name"]: f["normalized"] for f in base["fields"]}
    c = client.get(f"/api/v1/documents/{doc_id}/compare?base=1&other=2", headers=H(app.a)).json()
    removed = {x["field"]: x for x in c["field_changes"] if x["change"] == "removed"}
    kept = CONTRACT_FIELDS[0]["name"]
    assert removed and kept not in removed
    assert c["readings"]["counts"] == {"same": 1, "different": 0, "only_base": 2, "only_other": 0, "empty": 0}
    (review,) = c["readings"]["field_review"]
    assert review["base"] == review["other"] == kept and review["status"] != "dual"
    assert c["readings"]["base"] == c["readings"]["other"] and c["readings"]["base"]
    viewer = client.get(f"/api/v1/documents/{doc_id}/compare?base=1&other=2", headers=H(_viewer(app)))
    assert viewer.status_code == 404  # _viewer bootstraps a different tenant
    from tests.integration.test_review_handoff import _principal

    _, key = _principal(app, "local-viewer", {"viewer"})
    same_workspace = client.get(
        f"/api/v1/documents/{doc_id}/compare?base=1&other=2", headers={"Authorization": f"Bearer {key}"}
    )
    assert same_workspace.status_code == 200 and "readings" not in same_workspace.json()
    for name, change in removed.items():
        assert change["values"] == [before[name], None]


def test_capabilities_reflect_principal(client) -> None:
    app = client.app_fixture
    body = client.get("/api/v1/capabilities", headers=H(app.a)).json()
    ops = {o["op"]: o for o in body["operations"]}
    assert ops["extract"]["allowed"] and ops["submit"]["allowed"]
    assert body["content_grants_authority"] is False
    assert all(d["status"] != "enabled" for d in body["external_validation"]) or body["external_validation"]
    viewer = client.get("/api/v1/capabilities", headers=H(_viewer(app))).json()
    vops = {o["op"]: o for o in viewer["operations"]}
    assert not vops["extract"]["allowed"] and vops["inspect"]["allowed"]


def test_usage_manifest_marks_unknowns(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    u = client.get(f"/api/v1/jobs/{job['job_id']}/usage", headers=H(app.a)).json()
    assert u["pages"]["total"] >= 1 and u["artifacts"]["count"] > 0
    assert u["tokens"] is None and u["tokens_reason"] == "NOT_METERED_PER_JOB"
    assert u["duration_s"] is not None and u["duration_s"] >= 0
    assert client.get(f"/api/v1/jobs/{job['job_id']}/usage", headers=H(app.b)).status_code == 404


def test_cursor_pagination(client) -> None:
    for i in range(3):
        _done(client, seed=30 + i, key=f"page{i}")
    app = client.app_fixture
    p1 = client.get("/api/v1/jobs?limit=2", headers=H(app.a)).json()
    assert len(p1["jobs"]) == 2 and p1["next_cursor"]
    p2 = client.get(f"/api/v1/jobs?limit=2&cursor={p1['next_cursor']}", headers=H(app.a)).json()
    assert len(p2["jobs"]) == 1 and p2["next_cursor"] is None
    assert not {j["job_id"] for j in p1["jobs"]} & {j["job_id"] for j in p2["jobs"]}
    chosen = p1["jobs"][0]["job_id"]
    batch_params = [("job_id", chosen), ("include_review_counts", "true")]
    visible = client.get("/api/v1/jobs", params=batch_params, headers=H(app.a)).json()["jobs"]
    assert len(visible) == 1 and visible[0]["job_id"] == chosen
    assert visible[0]["filename"] == "contract.pdf" and visible[0]["pending_reviews"] > 0
    pending = client.get("/api/v1/reviews", params={"job_id": chosen, "status": "pending"}, headers=H(app.a))
    assert len(pending.json()["reviews"]) == visible[0]["pending_reviews"]
    assert client.get("/api/v1/jobs", params=batch_params, headers=H(app.b)).json()["jobs"] == []
    # A newer queued document has no review work and must not consume a filtered page.
    queued = client.post(
        "/api/v1/jobs",
        headers=H(app.a, **{"Idempotency-Key": "unprocessed"}),
        files={"file": ("unprocessed.pdf", generate(100).pdf, "application/pdf")},
    )
    assert queued.status_code == 202
    filters = {"pending_review_only": "true", "limit": 1}
    review_page = client.get("/api/v1/jobs", params=filters, headers=H(app.a)).json()
    assert [j["job_id"] for j in review_page["jobs"]] == [chosen]
    assert review_page["next_cursor"]
    review_next = client.get(
        "/api/v1/jobs", params=filters | {"cursor": review_page["next_cursor"]}, headers=H(app.a)
    ).json()
    assert review_next["jobs"][0]["job_id"] == p1["jobs"][1]["job_id"]
    assert client.get("/api/v1/jobs", params=filters, headers=H(app.b)).json()["jobs"] == []
    bad = client.get("/api/v1/jobs?cursor=%%%%", headers=H(app.a))
    assert bad.status_code == 400 and bad.json()["code"] == "INVALID_CURSOR"
    rv = client.get("/api/v1/reviews?limit=1", headers=H(app.a)).json()
    assert "next_cursor" in rv


def test_graph_views_filter_edge_kinds(client) -> None:
    job, _ = _done(client)
    app = client.app_fixture
    for view in ("physical", "logical"):
        r = client.get(f"/api/v1/documents/{job['document_id']}/graph/views/{view}", headers=H(app.a))
        if r.status_code == 404:
            continue
        assert r.status_code == 200, r.text
        body = r.json()
        assert {e["kind"] for e in body["graph"]["edges"]} <= set(body["edge_kinds"])
    assert (
        client.get(f"/api/v1/documents/{job['document_id']}/graph/views/x", headers=H(app.a)).status_code
        == 422
    )


def test_new_export_formats_share_one_revision(client) -> None:
    import io

    import openpyxl

    job, doc = _done(client)
    app = client.app_fixture
    url = f"/api/v1/documents/{job['document_id']}/exports"
    got = {}
    for fmt in ("txt", "html", "xlsx", "jsonl"):
        r = client.post(url, headers=H(app.a), json={"format": fmt})
        assert r.status_code == 201, r.text
        assert r.json()["revision"] == 1
        body = client.get(r.json()["download_url"], headers=H(app.a))
        assert body.status_code == 200
        got[fmt] = body.content
    assert (
        client.get(
            client.post(url, headers=H(app.a), json={"format": "html"}).json()["download_url"],
            headers=H(app.a),
        )
        .headers["content-type"]
        .startswith("application/octet-stream")
    )
    wb = openpyxl.load_workbook(io.BytesIO(got["xlsx"]))
    rows = {r[0].value: r for r in wb["fields"].iter_rows(min_row=2)}
    assert rows["contract_no"][1].value == doc.ground_truth["fields"]["contract_no"]
    chunks = [json.loads(x) for x in got["jsonl"].decode().splitlines()]
    assert chunks and all(c["revision"] == 1 and c["page_number"] == c["page_index"] + 1 for c in chunks)
    assert all(c["mode"] == "strict_transcription" for c in chunks)
    import hashlib

    lines = [c for c in chunks if c["kind"] == "line"]
    assert all(hashlib.sha256(c["text"].encode()).hexdigest() == c["text_sha256"] for c in lines)
    assert doc.ground_truth["fields"]["contract_no"] in got["txt"].decode()
    assert client.post(url, headers=H(app.a), json={"format": "docx"}).status_code == 422


def test_search_jobs_before_pagination_and_within_workspace(client) -> None:
    app = client.app_fixture
    doc = generate(22)
    names = ["Été_合同100%.pdf", "预算_合同100%.pdf", "合同1000.pdf"]
    jobs = [app.submit(doc, f"search-{i}", filename=name) for i, name in enumerate(names)]
    app.submit(doc, "other", filename=names[0], tenant=app.b)

    def listing(term, **params):
        response = client.get("/api/v1/jobs", params={"q": term, "limit": 1, **params}, headers=H(app.a))
        assert response.status_code == 200, response.text
        return response.json()

    assert listing("")["jobs"][0]["job_id"] == jobs[2].job_id
    assert listing(" été_合同 ")["jobs"][0]["job_id"] == jobs[0].job_id
    first = listing("_合同100%")
    assert first["jobs"][0]["job_id"] == jobs[1].job_id
    last = listing("_合同100%", cursor=first["next_cursor"])
    assert [j["job_id"] for j in last["jobs"]] == [jobs[0].job_id] and last["next_cursor"] is None
    assert listing(jobs[0].document_id, status="failed")["jobs"] == []
    assert listing(jobs[0].job_id.upper(), status="queued")["jobs"][0]["filename"] == names[0]


def test_rerun_keeps_original_template_after_template_and_profile_change(client, monkeypatch) -> None:
    from omniocr.schema.templates import TEMPLATES
    from omniocr.storage.models import WorkItem

    app = client.app_fixture
    job = app.submit(generate(23), "original-rule", options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    headers = H(app.a)
    original = client.get(f"/api/v1/jobs/{job.job_id}/result", headers=headers).json()
    old_values = {f["path"]: f["normalized"] for f in original["fields"]}
    assert old_values["contract_no"]

    monkeypatch.setitem(TEMPLATES, "purchase_contract", TEMPLATES["vat_invoice"])
    intake = app.ctx.intake
    changed_profile = intake.profile.model_copy(update={"native_text": "auto", "repair": "off"})
    monkeypatch.setattr(intake, "profile", changed_profile)
    response = client.post(f"/api/v1/jobs/{job.job_id}/rerun", headers=headers)
    assert response.status_code == 202, response.text
    new_id = response.json()["job_id"]
    with app.ctx.db.tenant_session(app.a.scope) as session:

        def options(jid):
            stmt = select(WorkItem).where(WorkItem.job_id == jid, WorkItem.node_id == "inspect")
            return session.scalars(stmt).one().payload["options"]

        before, after = options(job.job_id), options(new_id)
        assert after["schema"]["digest"] == before["schema"]["digest"]
        assert after.get("native_text", "off") == before.get("native_text", "off") == "off"
        assert after.get("repair", "auto") == before.get("repair", "auto") == "auto"
    app.ctx.runner().run_until_idle()
    rerun = client.get(f"/api/v1/jobs/{new_id}/result", headers=headers).json()
    assert rerun["document_id"] == original["document_id"] and rerun["revision"] > original["revision"]
    assert {f["path"]: f["normalized"] for f in rerun["fields"]} == old_values


def test_batch_progress_tracks_current_attempt_and_tenant(client):
    from omniocr.domain.states import NodeStatus

    app = client.app_fixture
    job = app.submit(generate(150), key="batch-progress")
    params = [("job_id", job.job_id), ("include_progress", "true")]

    def progress():
        response = client.get("/api/v1/jobs", params=params, headers=H(app.a))
        assert response.status_code == 200
        return response.json()["jobs"][0]["progress"]

    queued = progress()
    assert queued["total"] >= 2 and queued["finished"] == 0
    assert queued["stages"]["ready"] == ["inspect"]
    assert client.get("/api/v1/jobs", params=params, headers=H(app.b)).json()["jobs"] == []
    q = app.ctx.runner().q
    lease = q.claim()
    assert lease is not None and progress()["stages"]["running"] == ["inspect"]
    q.complete(lease, NodeStatus.FAILED, error_code="TEMPORARY")
    assert progress() == queued
    assert "steps" not in queued
    params.append(("include_steps", "true"))
    steps = progress()["steps"]
    assert len(steps) == queued["total"]
    assert [s for s in steps if s["stage"] == "inspect"] == [
        {"stage": "inspect", "node_id": "inspect", "status": "ready", "attempt": 2, "run_ms": None}
    ]
    assert client.get("/api/v1/jobs", params=params, headers=H(app.b)).json()["jobs"] == []


def test_batch_steps_match_trace_of_each_job(app_any):
    jobs = [app_any.submit(generate(seed), key=f"step-{seed}") for seed in (207, 208)]
    app_any.ctx.runner().run_until_idle()
    headers = H(app_any.a)
    with TestClient(create_app(app_any.ctx)) as c:
        rows = c.get("/api/v1/jobs", headers=headers, params={"include_steps": True}).json()["jobs"]
        assert {r["job_id"] for r in rows} == {j.job_id for j in jobs}
        for row in rows:
            nodes = c.get(f"/api/v1/jobs/{row['job_id']}/trace", headers=headers).json()["nodes"]
            latest = {n["node_id"]: n for n in nodes}
            steps = row["progress"]["steps"]
            assert len(steps) == len(latest) >= 9
            assert any(s["run_ms"] is not None for s in steps)
            for step in steps:
                assert set(step) == {"node_id", "stage", "attempt", "status", "run_ms"}
                assert step == {k: latest[step["node_id"]][k] for k in step}


def test_rerun_event_failure_rolls_back_new_job(client, monkeypatch):
    from omniocr.intake import service
    from omniocr.storage.models import Job

    original, _ = _done(client)
    app = client.app_fixture
    url = f"/api/v1/jobs/{original['job_id']}/rerun"
    headers = H(app.a, **{"Idempotency-Key": "rerun-transaction"})
    real_emit = service.emit

    def reject_link(session, tenant, job, kind, payload):
        if kind == "job.rerun":
            raise RuntimeError("simulated failure writing parent event")
        return real_emit(session, tenant, job, kind, payload)

    with monkeypatch.context() as patch:
        patch.setattr(service, "emit", reject_link)
        assert client.post(url, headers=headers).status_code == 500
    with app.ctx.db.tenant_session(app.a.scope) as session:
        assert session.scalar(select(Job).where(Job.idempotency_key == "rerun-transaction")) is None
    result = client.post(url, headers=headers)
    assert result.status_code == 202 and result.json()["replayed"] is False


def test_batch_membership_survives_replay_and_scopes_latest_before_filters(client):
    app = client.app_fixture
    doc = generate(423)
    app.register(doc)
    key = "upload-batch-0001"

    def upload(item, group=key, who=app.a):
        return client.post(
            "/api/v1/jobs",
            headers=H(who, **{"Idempotency-Key": item}),
            files={"file": (item + ".pdf", doc.pdf, "application/pdf")},
            data={"batch_key": group},
        )

    assert upload("bad", "short").status_code == 422
    a = upload("one").json()
    b = upload("two").json()
    batch = a["batch_id"]
    assert key not in batch and b["batch_id"] == batch
    assert upload("one").json() == {**a, "replayed": True}
    assert upload("one", "upload-batch-0002").status_code == 409
    assert upload("other", "upload-batch-0002").json()["batch_id"] != batch
    assert upload("one", who=app.b).json()["batch_id"] != batch

    def listing(who=app.a, **opts):
        res = client.get("/api/v1/jobs", headers=H(who), params={"batch_id": batch, **opts})
        assert res.status_code == 200
        return res.json()

    assert not listing(app.b)["jobs"]
    assert client.post(f"/api/v1/jobs/{a['job_id']}/cancel", headers=H(app.a)).status_code == 200
    child = client.post(f"/api/v1/jobs/{a['job_id']}/rerun", headers=H(app.a)).json()["job_id"]
    assert [j["job_id"] for j in listing(document_id=a["document_id"])["jobs"]] == [child]
    detail = client.get(f"/api/v1/jobs/{child}", headers=H(app.a)).json()
    assert detail["batch_id"] == batch and detail["filename"] == "one.pdf"
    assert client.get(f"/api/v1/jobs/{child}", headers=H(app.b)).status_code == 404
    assert not listing(status="cancelled")["jobs"]
    assert [r["job_id"] for r in listing(batch_history=True, status="cancelled")["jobs"]] == [a["job_id"]]
    assert len(listing(batch_history=True)["jobs"]) == 3
    first = listing(limit=1, include_progress=True, include_review_counts=True)
    assert first["jobs"][0]["job_id"] == child and first["jobs"][0]["progress"]
    last = listing(limit=1, cursor=first["next_cursor"])
    assert last["jobs"][0]["job_id"] == b["job_id"] and last["next_cursor"] is None
    assert listing(q="one.pdf")["jobs"][0]["job_id"] == child
    from omniocr.intake.retention import delete_document

    delete_document(app.ctx.db, app.a.scope, a["document_id"])
    assert [r["job_id"] for r in listing(batch_history=True)["jobs"]] == [b["job_id"]]


@pytest.fixture
def review_client(app_any):
    with TestClient(create_app(app_any.ctx)) as c:
        c.app_fixture = app_any
        yield c


def test_amount_review_matches_entire_code_and_latest_revision_before_pagination(review_client):
    client = review_client
    from omniocr.domain.amount import DIGIT_ALERT
    from omniocr.storage.models import ReviewItem

    app = client.app_fixture
    ids = []
    for i in range(3):
        job, _ = _done(client, seed=177 + i, key=f"amount-review-{i}")
        ids.append(job["job_id"])
        with app.ctx.db.tenant_session(app.a.scope) as s:
            field = s.query(ReviewItem).filter_by(job_id=job["job_id"], target="field:amount").one()
            field.reason_codes = [
                "CRITICAL_FIELD_REQUIRES_REVIEW",
                DIGIT_ALERT if i < 2 else DIGIT_ALERT + "_OTHER",
            ]

    params = {"amount_review": "pending", "include_review_counts": True, "limit": 1}
    first = client.get("/api/v1/jobs", params=params, headers=H(app.a)).json()
    assert first["next_cursor"]
    assert [j["job_id"] for j in first["jobs"]] == [ids[1]]
    second = client.get(
        "/api/v1/jobs", params={**params, "cursor": first["next_cursor"]}, headers=H(app.a)
    ).json()
    assert not second["next_cursor"] and second["jobs"][0]["job_id"] == ids[0]
    assert second["jobs"][0]["amount_review"] == {"pending": 1, "second": 0, "closed": 0}
    assert client.get("/api/v1/jobs", params=params, headers=H(app.b)).json()["jobs"] == []
    assert (
        client.get("/api/v1/jobs", params={"amount_review": "invalid"}, headers=H(app.a)).status_code == 422
    )
    rerun = client.post(f"/api/v1/jobs/{ids[1]}/rerun", headers=H(app.a))
    assert rerun.status_code == 202
    app.ctx.runner().run_until_idle()
    after = client.get("/api/v1/jobs", params=params, headers=H(app.a)).json()
    assert after["next_cursor"] is None and after["jobs"][0]["job_id"] == ids[0]


def test_split_contract_and_reprocessing(app_any):
    app = app_any
    base = app.submit(generate(7603, pages=2), "split-seed")
    app.ctx.runner().run_until_idle()
    _, digest = _revisions(app, base.document_id)[0]
    url = f"/api/v1/documents/{base.document_id}/split"
    part = {"start": 0, "end": 2, "template": "purchase_contract"}
    body = {"revision": 1, "revision_sha256": digest, "ranges": [part]}
    key = {"Idempotency-Key": "split-contract"}
    h = H(app.a, **key)
    with TestClient(create_app(app.ctx)) as c:
        assert c.post(url, json=body, headers=H(app.a)).status_code == 422
        assert c.post(url, json=body, headers=H(app.b, **key)).status_code == 404
        assert c.post(url, json=body, headers=H(_viewer(app), **key)).status_code == 403
        for ranges in (
            [part, part],
            [dict(part, start=1)],
            [dict(part, end=1)],
            [dict(part, end=3)],
            [dict(part, template=None)],
            [dict(part, template="unknown")],
            [dict(part, start=False)],
            [dict(part, options={})],
        ):
            assert c.post(url, json=dict(body, ranges=ranges), headers=h).status_code == 422
        response = c.post(url, json=body, headers=h)
        assert response.status_code == 202, response.text
        job = response.json()["job_id"]
        assert response.headers["Location"] == f"/api/v1/jobs/{job}"
        assert c.post(url, json=body, headers=h).status_code == 200
        assert (
            c.post(
                url, json=dict(body, ranges=[dict(part, template="purchase_receipt")]), headers=h
            ).status_code
            == 409
        )
        app.ctx.runner().run_until_idle()
        retry = f"/api/v1/jobs/{job}/rerun"
        headers = H(app.a, **{"Idempotency-Key": "split-retry"})
        again = c.post(retry, headers=headers)
        assert again.status_code == 202, again.text
        app.ctx.runner().run_until_idle()
        assert c.post(retry, headers=headers).json()["job_id"] == again.json()["job_id"]
        result = c.get(f"/api/v1/jobs/{again.json()['job_id']}/result", headers=H(app.a)).json()
        assert result["revision"] == 3 and result["split"]["source_revision"] == 2
        assert len(result["split"]["ranges"]) == 1 and result["split"]["ranges"][0]["end"] == 2


def test_batch_reopens_actual_rerun_parent_only_for_visible_results(client):
    from tests.integration.test_review_handoff import _principal

    app = client.app_fixture
    sample = generate(527)
    app.register(sample)
    ref = client.post(
        "/api/v1/jobs",
        headers=H(app.a, **{"Idempotency-Key": "batch-review-source"}),
        files={"file": ("source.pdf", sample.pdf, "application/pdf")},
        data={"batch_key": "batch-review-source"},
    ).json()
    app.ctx.runner().run_until_idle()

    def repeat():
        response = client.post(f"/api/v1/jobs/{ref['job_id']}/rerun", headers=H(app.a))
        assert response.status_code == 202
        app.ctx.runner().run_until_idle()
        return response.json()["job_id"]

    repeat()
    last = repeat()

    def jobs(headers, steps=True):
        response = client.get(
            "/api/v1/jobs", params={"batch_id": ref["batch_id"], "include_steps": steps}, headers=headers
        )
        assert response.status_code == 200
        return response.json()["jobs"]

    (row,) = jobs(H(app.a))
    assert row["job_id"] == last and row["result_revision"] == 3
    assert row["rerun_base"] == {"revision": 1, "status": "succeeded"}
    assert "rerun_base" not in jobs(H(app.a), False)[0]
    assert jobs(H(app.b)) == []
    _, token = _principal(app, "batch-viewer", {"viewer"})
    assert "rerun_base" not in jobs({"Authorization": f"Bearer {token}"})[0]


def test_table_exports_preserve_pre_upgrade_downloads(client):
    from omniocr.storage.models import ExportRow

    job, _ = _done(client)
    app = client.app_fixture
    url = f"/api/v1/documents/{job['document_id']}/exports"
    for fmt in ("xlsx", "jsonl"):

        def export():
            response = client.post(url, headers=H(app.a), json={"format": fmt})
            assert response.status_code == 201
            assert response.json()["format"] == fmt
            return response.json()

        old = export()
        with app.ctx.db.tenant_session(app.a.scope) as s:
            row = s.execute(select(ExportRow).where(ExportRow.id == old["export_id"])).scalar_one()
            assert row.cache_format == fmt + "_u2"
            row.cache_format = fmt
            s.commit()
        current = export()
        assert old["export_id"] != current["export_id"]
        assert export()["export_id"] == current["export_id"]
        assert client.get("/api/v1/exports/" + old["export_id"], headers=H(app.a)).json() == old
        assert client.get(old["download_url"], headers=H(app.a)).status_code == 200
