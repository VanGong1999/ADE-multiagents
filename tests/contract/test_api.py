from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from tests.conftest import CONTRACT_FIELDS

from omniocr.api.app import create_app, make_stream_token
from omniocr.data_factory.synth import generate
from omniocr.exports.service import ExportError, csv_safe, md_escape, verify_zip

pytestmark = pytest.mark.contract


@pytest.fixture
def client(app):
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        c.app_fixture = app  # type: ignore[attr-defined]
        yield c


def H(t, **extra):
    return {"Authorization": f"Bearer {t.api_key}", **extra}


def _submit(client, doc, key="k1", tenant=None, fields=CONTRACT_FIELDS):
    app = client.app_fixture
    app.register(doc)
    t = tenant or app.a
    return client.post(
        "/api/v1/jobs",
        headers=H(t, **{"Idempotency-Key": key}),
        files={"file": ("contract.pdf", doc.pdf, "application/pdf")},
        data={"options": json.dumps({"fields": fields})},
    )


def _done(client, doc, key="k1"):
    r = _submit(client, doc, key)
    assert r.status_code == 202, r.text
    client.app_fixture.ctx.runner().run_until_idle()
    return r.json()


def assert_envelope(r, status, code):
    assert r.status_code == status, r.text
    body = r.json()
    assert set(body) == {"code", "message", "request_id", "retryable", "details"}
    assert body["code"] == code and body["request_id"] == r.headers["X-Request-ID"]
    assert "Traceback" not in r.text and "/home/" not in r.text and "omniocr/" not in r.text


def test_auth_required(client) -> None:
    assert_envelope(client.get("/api/v1/jobs"), 401, "UNAUTHENTICATED")
    assert_envelope(
        client.get("/api/v1/jobs", headers={"Authorization": "Bearer ok.x.y.z"}), 401, "UNAUTHENTICATED"
    )
    assert client.get("/api/v1/health").json()["status"] == "ok"


def test_viewer_cannot_create(client) -> None:
    from omniocr.identity.service import IdentityService

    app = client.app_fixture
    ids = IdentityService(app.ctx.db)
    boot = ids.bootstrap("v")
    admin = ids.authenticate(boot.api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "viewer", {"viewer"}))
    doc = generate(1)
    r = client.post(
        "/api/v1/jobs",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("c.pdf", doc.pdf, "application/pdf")},
    )
    assert_envelope(r, 403, "FORBIDDEN")


def test_full_http_flow_and_exports(client) -> None:
    doc = generate(31, pages=2)
    created = _done(client, doc)
    a = client.app_fixture.a
    job = client.get(f"/api/v1/jobs/{created['job_id']}", headers=H(a)).json()
    assert job["status"] == "succeeded" and all(n["status"] == "succeeded" for n in job["nodes"])
    assert job["budget"]["used_units"] <= job["budget"]["limit_units"]
    res = client.get(f"/api/v1/jobs/{created['job_id']}/result", headers=H(a)).json()
    assert res["partial"] is False and res["revision"] == 1
    fields = {f["name"]: f for f in res["fields"]}
    assert fields["contract_no"]["raw"] == doc.ground_truth["fields"]["contract_no"]
    assert fields["contract_no"]["disposition"] == "needs_review"
    page = client.get(f"/api/v1/documents/{created['document_id']}/pages/0", headers=H(a)).json()
    img = client.get(f"/api/v1/artifacts/{page['image']['artifact_id']}", headers=H(a))
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert (
        img.headers["x-content-type-options"] == "nosniff"
        and "attachment" in img.headers["content-disposition"]
    )
    for fmt in ("json", "markdown", "evidence", "csv", "zip"):
        e = client.post(
            f"/api/v1/documents/{created['document_id']}/exports", headers=H(a), json={"format": fmt}
        )
        assert e.status_code == 201, e.text
        again = client.post(
            f"/api/v1/documents/{created['document_id']}/exports", headers=H(a), json={"format": fmt}
        ).json()
        assert again["export_id"] == e.json()["export_id"]
        blob = client.get(e.json()["download_url"], headers=H(a)).content
        if fmt == "zip":
            manifest = verify_zip(blob)
            assert manifest["revision"] == 1 and manifest["revision_sha256"] == res["revision_sha256"]
    reviews = client.get("/api/v1/reviews", headers=H(a), params={"job_id": created["job_id"]}).json()[
        "reviews"
    ]
    assert {r["status"] for r in reviews} == {"open"}


def test_idempotency_over_http(client) -> None:
    doc = generate(5)
    r1 = _submit(client, doc, "same")
    r2 = _submit(client, doc, "same")
    assert r1.status_code == 202 and r2.status_code == 200 and r1.json()["job_id"] == r2.json()["job_id"]
    assert_envelope(_submit(client, generate(6), "same"), 409, "IDEMPOTENCY_CONFLICT")


def test_cross_tenant_reads_are_indistinguishable_404(client) -> None:
    doc = generate(7)
    created = _done(client, doc)
    b = client.app_fixture.b
    a = client.app_fixture.a
    page = client.get(f"/api/v1/documents/{created['document_id']}/pages/0", headers=H(a)).json()
    exp = client.post(
        f"/api/v1/documents/{created['document_id']}/exports", headers=H(a), json={"format": "json"}
    )
    paths = [
        f"/api/v1/jobs/{created['job_id']}",
        f"/api/v1/jobs/{created['job_id']}/result",
        f"/api/v1/documents/{created['document_id']}/pages/0",
        f"/api/v1/artifacts/{page['image']['artifact_id']}",
        f"/api/v1/exports/{exp.json()['export_id']}",
        "/api/v1/jobs/job_doesnotexist",
    ]
    for p in paths:
        assert_envelope(client.get(p, headers=H(b)), 404, "NOT_FOUND")
    assert_envelope(client.post(f"/api/v1/jobs/{created['job_id']}/cancel", headers=H(b)), 404, "NOT_FOUND")
    assert_envelope(
        client.post(
            f"/api/v1/documents/{created['document_id']}/exports", headers=H(b), json={"format": "json"}
        ),
        404,
        "NOT_FOUND",
    )
    assert client.get("/api/v1/jobs", headers=H(b)).json()["jobs"] == []


def test_hidden_artifacts_not_downloadable_before_commit(client) -> None:
    doc = generate(8)
    created = _submit(client, doc).json()
    app = client.app_fixture
    runner = app.ctx.runner()
    runner.run_once()
    runner.run_once()  # render done, not finalized
    from sqlalchemy import select

    from omniocr.storage.models import Artifact

    with app.ctx.db.tenant_session(app.a.scope) as s:
        renders = s.execute(select(Artifact).where(Artifact.kind == "render")).scalars().all()
    assert renders
    for art in renders:
        assert_envelope(client.get(f"/api/v1/artifacts/{art.id}", headers=H(app.a)), 404, "NOT_FOUND")
    assert_envelope(
        client.get(f"/api/v1/jobs/{created['job_id']}/result", headers=H(app.a)), 409, "RESULT_NOT_READY"
    )


def test_sse_with_short_lived_token_and_resume(client) -> None:
    doc = generate(9)
    created = _done(client, doc)
    a, b = client.app_fixture.a, client.app_fixture.b
    tok = client.post(f"/api/v1/jobs/{created['job_id']}/events/token", headers=H(a)).json()
    assert a.api_key not in tok["token"]
    with client.stream(
        "GET",
        f"/api/v1/jobs/{created['job_id']}/events",
        params={"stream_token": tok["token"], "max_seconds": 5},
    ) as r:
        text = "".join(r.iter_text())
    ids = [int(line[4:]) for line in text.splitlines() if line.startswith("id: ")]
    assert ids == sorted(ids) and ids[0] == 1 and "event: job.succeeded" in text and "event: end" in text
    with client.stream(
        "GET",
        f"/api/v1/jobs/{created['job_id']}/events",
        params={"stream_token": tok["token"], "max_seconds": 5},
        headers={"Last-Event-ID": str(ids[-3])},
    ) as r:
        resumed = [int(line[4:]) for line in "".join(r.iter_text()).splitlines() if line.startswith("id: ")]
    assert resumed == ids[-2:]
    bad = client.get(f"/api/v1/jobs/{created['job_id']}/events", params={"stream_token": tok["token"] + "x"})
    assert_envelope(bad, 401, "UNAUTHENTICATED")
    other = make_stream_token(b.scope, created["job_id"])
    assert_envelope(
        client.get(f"/api/v1/jobs/{created['job_id']}/events", params={"stream_token": other}),
        404,
        "NOT_FOUND",
    )


def test_validation_and_media_errors(client) -> None:
    a = client.app_fixture.a
    r = client.post(
        "/api/v1/jobs", headers=H(a), files={"file": ("x.pdf", b"\x89PNG\r\n\x1a\n000", "application/pdf")}
    )
    assert_envelope(r, 415, "MEDIA_MISMATCH")
    r = client.post(
        "/api/v1/jobs",
        headers=H(a),
        files={"file": ("x.pdf", generate(1).pdf, "application/pdf")},
        data={"options": "{not json"},
    )
    assert_envelope(r, 422, "INVALID_OPTIONS")
    r = client.post(
        "/api/v1/jobs",
        headers=H(a),
        files={"file": ("x.pdf", generate(1).pdf, "application/pdf")},
        data={"options": json.dumps({"engines": ["E01"]})},
    )
    assert_envelope(r, 422, "ENGINE_NOT_IN_PROFILE")
    assert_envelope(client.get("/api/v1/nope", headers=H(a)), 404, "NOT_FOUND")
    assert_envelope(
        client.post("/api/v1/documents/x/exports", headers=H(a), json={"format": "exe"}),
        422,
        "VALIDATION_ERROR",
    )


def test_export_tamper_and_injection_guards() -> None:
    doc = generate(3)
    from omniocr.exports.service import render_zip

    bundle = {
        "document": {"document_id": "d", "revision": 1, "source_sha256": "s", "pages": []},
        "fields": [
            {
                "name": "x",
                "raw": "=cmd|' /C calc'!A0",
                "normalized": None,
                "disposition": "missing",
                "reasons": [],
                "evidence": [],
                "p_correct": None,
            }
        ],
        "page_artifacts": {},
    }
    blob = render_zip(bundle, "abc")
    original = verify_zip(blob)
    incomplete = dict(original, entries={})
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, json.dumps(incomplete).encode() if name == "manifest.json" else src.read(name))
    with pytest.raises(ExportError, match="manifest entries"):
        verify_zip(buf.getvalue())
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(blob)) as src, zipfile.ZipFile(buf, "w") as dst:
        for n in src.namelist():
            dst.writestr(n, src.read(n) + (b" " if n == "fields.csv" else b""))
    with pytest.raises(ExportError):
        verify_zip(buf.getvalue())
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as dst:
        dst.writestr("../evil", b"x")
    with pytest.raises(ExportError):
        verify_zip(buf.getvalue())
    assert csv_safe("=1+1").startswith("'") and csv_safe("ok") == "ok"
    assert md_escape("<script>|x") == "&lt;script&gt;\\|x"
    _ = doc


def test_openapi_snapshot(client) -> None:
    import pathlib

    spec = client.get("/openapi.json").json()
    paths = {p: sorted(m.upper() for m in ops) for p, ops in spec["paths"].items()}
    snap = pathlib.Path(__file__).with_name("openapi_paths.snapshot.json")
    assert paths == json.loads(snap.read_text()), "API surface changed; review and update the snapshot"


def test_sse_cursor_bounds(client, monkeypatch) -> None:
    created = _done(client, generate(19))
    a = client.app_fixture.a
    url = f"/api/v1/jobs/{created['job_id']}/events"
    latest = client.get(f"/api/v1/jobs/{created['job_id']}", headers=H(a)).json()["last_event_id"]
    r = client.get(url, headers=H(a, **{"Last-Event-ID": str(latest + 5)}))
    assert_envelope(r, 410, "EVENT_CURSOR_EXPIRED")
    assert r.json()["details"]["latest_event_id"] == latest
    assert_envelope(client.get(url, headers=H(a, **{"Last-Event-ID": "abc"})), 400, "INVALID_EVENT_CURSOR")
    monkeypatch.setenv("OMNIOCR_SSE_REPLAY_WINDOW", "2")
    assert_envelope(client.get(url, headers=H(a, **{"Last-Event-ID": "1"})), 410, "EVENT_CURSOR_EXPIRED")
    with client.stream(
        "GET", url, params={"max_seconds": 2}, headers=H(a, **{"Last-Event-ID": str(latest - 2)})
    ) as s:
        ids = [int(x[4:]) for x in "".join(s.iter_text()).splitlines() if x.startswith("id: ")]
    assert ids == [latest - 1, latest]


def test_revoked_key_loses_downloads_and_event_replay(client) -> None:
    from omniocr.identity.service import IdentityService

    app = client.app_fixture
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap("tenant-c").api_key)
    key = ids.create_api_key(admin, ids.create_principal(admin, "c-op", {"operator"}))
    hdr = {"Authorization": f"Bearer {key}"}
    doc = generate(23)
    app.register(doc)
    created = client.post(
        "/api/v1/jobs", headers=hdr, files={"file": ("c.pdf", doc.pdf, "application/pdf")}
    ).json()
    app.ctx.runner().run_until_idle()
    page = client.get(f"/api/v1/documents/{created['document_id']}/pages/0", headers=hdr).json()
    art_url = f"/api/v1/artifacts/{page['image']['artifact_id']}"
    assert client.get(art_url, headers=hdr).status_code == 200
    tok = client.post(f"/api/v1/jobs/{created['job_id']}/events/token", headers=hdr).json()["token"]
    ids.revoke(admin, key)
    assert_envelope(client.get(art_url, headers=hdr), 401, "UNAUTHENTICATED")
    events = f"/api/v1/jobs/{created['job_id']}/events"
    assert_envelope(client.get(events, params={"stream_token": tok}), 401, "UNAUTHENTICATED")
    assert_envelope(client.get(events, headers=hdr), 401, "UNAUTHENTICATED")


def test_stream_token_dies_when_roles_shrink(client) -> None:
    from sqlalchemy import update

    from omniocr.storage.models import Principal

    app = client.app_fixture
    created = _done(client, generate(29))
    tok = client.post(f"/api/v1/jobs/{created['job_id']}/events/token", headers=H(app.a)).json()["token"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        s.execute(update(Principal).where(Principal.id == app.a.scope.principal_id).values(roles=["auditor"]))
    events = f"/api/v1/jobs/{created['job_id']}/events"
    assert_envelope(client.get(events, params={"stream_token": tok}), 401, "UNAUTHENTICATED")


def test_batch_download_pins_versions_and_checks_access(client, monkeypatch) -> None:
    import hashlib

    from tests.integration.test_parse_projection import _viewer_key

    from omniocr.sdk import Client

    app = client.app_fixture
    first = _done(client, generate(11))
    second = _done(client, generate(12), "k2")
    endpoint = "/api/v1/exports/batch"
    body = {"job_ids": [j["job_id"] for j in (second, first)], "format": "json"}
    headers = H(app.a)
    rerun = client.post(
        f"/api/v1/jobs/{first['job_id']}/rerun", headers=H(app.a, **{"Idempotency-Key": "batch-replay"})
    )
    assert rerun.status_code == 202
    pending = {"job_ids": [rerun.json()["job_id"]], "format": "json"}
    assert_envelope(client.post(endpoint, json=pending, headers=headers), 422, "RESULT_NOT_READY")
    app.ctx.runner().run_until_idle()
    assert (
        client.get(f"/api/v1/jobs/{rerun.json()['job_id']}/result", headers=headers).json()["revision"] == 2
    )
    result = client.post(endpoint, json=body, headers=headers)
    assert result.status_code == 200
    assert result.headers["etag"].strip('"') == hashlib.sha256(result.content).hexdigest()
    assert verify_zip(result.content)["kind"] == "omniocr.batch-export.v1"
    with zipfile.ZipFile(io.BytesIO(result.content)) as z:
        files = json.loads(z.read("manifest.json"))["files"]
        assert [f["job_id"] for f in files] == body["job_ids"]
        assert len(set(f["path"] for f in files)) == 2
        for f in files:
            data = z.read(f["path"])
            assert hashlib.sha256(data).hexdigest() == f["sha256"]
            exported = json.loads(data)["document"]
            assert (exported["document_id"], exported["revision"]) == (f["document_id"], f["revision"])
            assert f["source_filename"] == "contract.pdf" and f["revision"] == 1
    sdk = Client(str(client.base_url), app.a.api_key, http=client)
    assert sdk.export_batch(body["job_ids"]) == result.content
    # A migrated export predating review handoff has zero decisions and no snapshot key.
    from omniocr.storage.models import ExportRow

    with app.ctx.db.tenant_session(app.a.scope) as session:
        legacy = session.get(ExportRow, files[0]["export_id"])
        legacy.manifest = {k: v for k, v in legacy.manifest.items() if k != "review_decisions"}
    assert sdk.export_batch(body["job_ids"]) == result.content
    damaged = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(result.content)) as src, zipfile.ZipFile(damaged, "w") as dst:
        for name in src.namelist():
            dst.writestr(name, src.read(name) + (b" " if name == files[0]["path"] else b""))
    with pytest.raises(ExportError, match="hash mismatch"):
        verify_zip(damaged.getvalue())
    assert client.post(endpoint, json=body, headers=H(app.b)).status_code == 404
    viewer = {"Authorization": f"Bearer {_viewer_key(app)}"}
    assert client.post(endpoint, json=body, headers=viewer).status_code == 403
    duplicate = body | {"job_ids": [first["job_id"]] * 2}
    assert_envelope(client.post(endpoint, json=duplicate, headers=headers), 422, "INVALID_BATCH")
    monkeypatch.setattr("omniocr.exports.service.MAX_BATCH_BYTES", 1)
    assert_envelope(client.post(endpoint, json=body, headers=headers), 422, "EXPORT_TOO_LARGE")


@pytest.fixture
def batch_client(app_any):
    with TestClient(create_app(app_any.ctx), raise_server_exceptions=False) as c:
        c.app_fixture = app_any
        yield c


def test_batch_workbook_is_opt_in_pinned_and_checked(batch_client, monkeypatch):
    client = batch_client
    import hashlib

    import openpyxl
    from tests.integration.test_parse_projection import _viewer_key

    from omniocr.sdk import Client

    app = client.app_fixture
    first = _done(client, generate(11))
    second = _done(client, generate(12), "next")
    endpoint = "/api/v1/exports/batch"
    body = {"job_ids": [second["job_id"], first["job_id"]], "format": "json", "workbook_locale": "en"}
    headers = H(app.a)
    rerun = client.post(f"/api/v1/jobs/{first['job_id']}/rerun", headers=headers)
    assert rerun.status_code == 202
    app.ctx.runner().run_until_idle()
    result = client.post(endpoint, json=body, headers=headers)
    assert result.status_code == 200, result.text
    sdk = Client(str(client.base_url), app.a.api_key, http=client)
    assert sdk.export_batch(body["job_ids"], workbook_locale="en") == result.content
    meta = verify_zip(result.content)
    assert meta["kind"] == "omniocr.batch-export.v2"
    damaged = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(result.content)) as src, zipfile.ZipFile(damaged, "w") as dst:
        summary = src.read("summary.xlsx")
        assert meta["workbook"] == {
            "path": "summary.xlsx",
            "locale": "en",
            "sha256": hashlib.sha256(summary).hexdigest(),
        }
        for path in src.namelist():
            dst.writestr(path, src.read(path) + (b"!" if path == "summary.xlsx" else b""))
        wb = openpyxl.load_workbook(io.BytesIO(summary))
        assert wb.sheetnames == ["Overview", "Pending", "Fields", "Evidence", "Versions"]
        assert all(sheet.freeze_panes == "C2" and sheet.auto_filter.ref for sheet in wb)
        overview = list(wb["Overview"].values)
        versions = list(wb["Versions"].values)
        assert [r[4] for r in versions[1:]] == body["job_ids"]
        assert versions[1][3] == "Current" and versions[2][3] == "Historical"
        assert len(overview) == 3 and overview[1][1] == overview[2][1] == "contract.pdf"
        assert set(r[0] for r in list(wb["Pending"].values)[1:]) == {"1"}
        for n, item in enumerate(meta["files"], 1):
            assert versions[n][6:] == (item["revision_sha256"], item["export_id"], item["sha256"])
            details = [r for r in wb["Fields"].values if r[0] == str(n)]
            fields = json.loads(src.read(item["path"]))["fields"]
            assert [(r[2], r[4] or None) for r in details] == [(f["name"], f["normalized"]) for f in fields]
    with pytest.raises(ExportError, match="hash mismatch in summary.xlsx"):
        verify_zip(damaged.getvalue())
    assert client.post(endpoint, json=body, headers=H(app.b)).status_code == 404
    assert (
        client.post(endpoint, json=body, headers={"Authorization": f"Bearer {_viewer_key(app)}"}).status_code
        == 403
    )
    assert client.post(endpoint, json=body | {"workbook_locale": "other"}, headers=headers).status_code == 422
    from omniocr.exports import service

    # Simulate a different effective decision snapshot after the member was written.
    original = service._append_workbook
    with monkeypatch.context() as patch:
        patch.setattr(
            service,
            "_append_workbook",
            lambda session, scope, book, item: original(
                session, scope, book, item | {"review_decisions": ["stale"]}
            ),
        )
        assert_envelope(client.post(endpoint, json=body, headers=headers), 422, "REVISION_MISMATCH")
    monkeypatch.setattr("omniocr.exports.workbook.MAX_CELLS", 10)
    assert_envelope(client.post(endpoint, json=body, headers=headers), 422, "EXPORT_TOO_LARGE")


def test_template_projection_and_sdk_rerun(batch_client):
    from tests.integration.test_parse_projection import _viewer_key

    from omniocr.sdk import Client

    client = batch_client
    app = client.app_fixture
    job = app.submit(generate(420), "auto", options={"auto_template": True})
    app.ctx.runner().run_until_idle()
    url = "/api/v1/jobs?include_progress=true&job_id=" + job.job_id
    assert (
        client.get(url, headers=H(app.a)).json()["jobs"][0]["template_result"]["label"] == "purchase_contract"
    )
    viewer = {"Authorization": f"Bearer {_viewer_key(app)}"}
    assert "template_result" not in client.get(url, headers=viewer).json()["jobs"][0]
    assert client.get(url, headers=H(app.b)).json()["jobs"] == []
    sdk = Client(str(client.base_url), app.a.api_key, http=client)
    override = sdk.rerun(job.job_id, template="purchase_contract", idempotency_key="override-auto")
    app.ctx.runner().run_until_idle()
    assert sdk.result(override["job_id"])["revision"] == 2
    assert sdk.result(job.job_id)["template_route"]["label"] == "purchase_contract"


def test_batch_logical_records_pinned_history_and_latest_export(batch_client, monkeypatch):
    import openpyxl
    from tests.integration.test_parse_projection import _viewer_key

    from omniocr.exports.service import ExportService
    from omniocr.sdk import Client

    c = batch_client
    app = c.app_fixture
    sdk = Client(str(c.base_url), app.a.api_key, http=c)
    doc = generate(9735, pages=2)
    app.register(doc)
    base = app.ctx.intake.submit(
        app.a.scope,
        "mix.pdf",
        io.BytesIO(doc.pdf),
        "record-seed",
        options={"fields": CONTRACT_FIELDS},
        batch_key="logical-record-test",
    )
    app.ctx.runner().run_until_idle()
    result = sdk.result(base.job_id)
    plan = dict(
        revision=1,
        revision_sha256=result["revision_sha256"],
        ranges=[
            {"start": 0, "end": 1, "template": "purchase_contract"},
            {"start": 1, "end": 2, "template": None},
        ],
    )
    job = sdk.split(base.document_id, **plan)["job_id"]
    endpoint = "/api/v1/exports/batch"
    h = H(app.a)
    req = {"format": "json", "job_ids": [base.job_id], "require_latest": True}
    assert_envelope(c.post(endpoint, json=req, headers=h), 409, "BATCH_CHANGED")
    app.ctx.runner().run_until_idle()
    query = f"/api/v1/jobs?batch_id={base.batch_id}&include_progress=true"
    (current,) = c.get(query, headers=h).json()["jobs"]
    assert current["job_id"] == job and current["result_revision"] == 2
    assert current["record_summary"] == {"source_revision": 1, "records": 2, "skipped": 1, "fields": 6}
    assert current["current_result"] == {"job_id": job, "revision": 2}
    old = c.get(f"/api/v1/jobs/{base.job_id}", headers=h).json()
    assert old["current_result"] == current["current_result"]
    before = c.get(query + "&batch_history=true&include_review_counts=true", headers=h).json()["jobs"]
    assert "review_snapshot" not in current
    historical = {base.job_id: before[1]["review_snapshot"]}
    assert zipfile.is_zipfile(io.BytesIO(sdk.export_batch([base.job_id], review_snapshots=historical)))
    for tokens in ({}, {**historical, job: before[0]["review_snapshot"]}):
        assert_envelope(
            c.post(endpoint, json={**req, "review_snapshots": tokens}, headers=h), 422, "INVALID_BATCH"
        )
    assert before[1]["job_id"] == base.job_id and before[1]["pending_reviews"] is None
    viewer = {"Authorization": f"Bearer {_viewer_key(app)}"}
    assert "record_summary" not in c.get(query, headers=viewer).json()["jobs"][0]
    assert c.get(query, headers=H(app.b)).json()["jobs"] == []
    assert_envelope(c.post(endpoint, json=req, headers=h), 409, "BATCH_CHANGED")
    assert c.post(endpoint, json={**req, "require_latest": False}, headers=h).status_code == 200
    with zipfile.ZipFile(io.BytesIO(sdk.export_batch([job], workbook_locale="en", require_latest=True))) as z:
        book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
        sheet = book["Records"]
        header, *rows = sheet.values
        assert len(rows) == 2
        first, second = [dict(zip(header, row, strict=True)) for row in rows]
        assert first["Template"] == "purchase_contract" and first["Revision"] == "2"
        assert first["Record"] == "1" and first["First page"] == "1" and first["Last page"] == "1"
        assert second["Record"] == "2" and second["Extraction"] == "Skipped" and second["Fields"] == "0"
        assert first["Field prefix"] == "records[0]" and first["Source revision"] == "1"
        assert first["contract_no · string"] == doc.ground_truth["fields"]["contract_no"]
        assert sheet.freeze_panes == "C2" and sheet.auto_filter.ref
        assert all(cell.data_type != "f" for row in sheet for cell in row)
    # A second job can supersede the displayed one while individual files are rendered.
    original = ExportService.create

    def supersede(self, *args, **kwargs):
        row = original(self, *args, **kwargs)
        app.ctx.intake.reprocess(app.a.scope, base.document_id, "supersede", {})
        return row

    monkeypatch.setattr(ExportService, "create", supersede)
    assert_envelope(c.post(endpoint, json={**req, "job_ids": [job]}, headers=h), 409, "BATCH_CHANGED")


def test_field_preview_is_small_revision_bound_and_scoped(client) -> None:
    doc = generate(429)
    job = _done(client, doc)
    url = f"/api/v1/jobs/{job['job_id']}/result"
    a = client.app_fixture.a
    source = client.get(url, headers=H(a)).json()
    preview = client.get(url + "?projection=preview&view=reviewed", headers=H(a))
    assert preview.status_code == 200
    data = preview.json()
    assert "document" not in data and "page_artifacts" not in data
    assert data["revision"] == source["revision"]
    assert len(data["fields"]) == len(source["fields"]) and not data["omitted"]
    for cell in data["fields"]:
        field = source["fields"][cell["index"]]
        assert cell["path"] == field.get("path", field["name"])
        assert cell["raw"] == field["raw"]
        assert "evidence" not in cell and "alternatives" not in cell
    assert client.get(url + "?projection=preview", headers=H(client.app_fixture.b)).status_code == 404
    assert client.get(url + "?projection=unknown", headers=H(a)).status_code == 422


def test_preview_respects_hidden_fields_and_preserves_source_indices() -> None:
    from omniocr.api.evidence import preview_fields

    secret = dict(
        name="number",
        raw="private",
        normalized="private",
        critical=True,
        evidence=[{"page_index": 3}],
        reasons=["REDACTED_BY_ACL", "FIELD_CONFLICT"],
        disposition="needs_review",
        review={"decision": "accept"},
    )
    data = preview_fields([{"item": {"index": 0}}, secret])
    assert data["omitted"] == 1
    cell = data["fields"][0]
    assert cell["hidden"] and cell["index"] == 1
    assert all(cell[key] is None for key in ["raw", "normalized", "alert", "page", "decision"])
    visible = dict(secret, review=None, raw="中" * 300, reasons=["DERIVATION_MISMATCH"])
    data = preview_fields([visible] * 150)
    assert len(data["fields"]) == 128 and data["omitted"] == 22
    assert data["fields"][0]["truncated"] and len(data["fields"][0]["raw"]) == 256
    assert data["fields"][0]["alert"] == "DERIVATION_MISMATCH"


def test_workbook_reports_native_pages_and_marks_missing_history_without_inventing_ocr(client):
    import openpyxl

    app = client.app_fixture
    headers = H(app.a)
    doc = generate(32, pages=2)
    app.register(doc)
    submitted = client.post(
        "/api/v1/jobs",
        headers=H(app.a, **{"Idempotency-Key": "native-book"}),
        files={"file": ("contract.pdf", doc.pdf, "application/pdf")},
        data={"options": json.dumps({"native_text": "auto", "engines": ["FIXTURE"]})},
    )
    assert submitted.status_code == 202
    app.ctx.runner().run_until_idle()
    original = submitted.json()["job_id"]
    rerun = client.post(f"/api/v1/jobs/{original}/rerun", headers=headers)
    assert rerun.status_code == 202
    app.ctx.runner().run_until_idle()
    other = _done(client, generate(33), "mock-only")["job_id"]
    jobs = [other, original, rerun.json()["job_id"]]
    for locale, title in (("en", "First pass"), ("zh-CN", "首读来源")):
        response = client.post(
            "/api/v1/exports/batch",
            json={"format": "json", "job_ids": jobs, "workbook_locale": locale},
            headers=headers,
        )
        assert response.status_code == 200
        metadata = verify_zip(response.content)
        with zipfile.ZipFile(io.BytesIO(response.content)) as z:
            book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
        assert title in book.sheetnames
        sheet = book[title]
        assert sheet.freeze_panes == "C2" and sheet.auto_filter.ref == "A1:J6"
        rows = list(sheet.values)[1:]
        assert [(r[0], r[4] or None) for r in rows] == [
            ("1", None),
            ("2", "1"),
            ("2", "2"),
            ("3", "1"),
            ("3", "2"),
        ]
        assert rows[0][5] == ("Unavailable" if locale == "en" else "无记录")
        assert not any(rows[0][6:9])
        assert all(row[5] == ("PDF text only" if locale == "en" else "仅文字层") for row in rows[1:])
        assert all(row[6] == "PDF_TEXT" for row in rows[1:])
        assert rows[1][3] == ("Historical" if locale == "en" else "历史版本")
        assert rows[-1][3] == ("Current" if locale == "en" else "当前版本")
        for row in rows:
            pinned = metadata["files"][int(row[0]) - 1]
            assert row[9] == pinned["job_id"] and row[2] == str(pinned["revision"])
        assert all(cell.data_type != "f" for row in sheet for cell in row)


def test_unicode_pdf_cache_preserves_legacy_and_reports_batch_gaps(client):
    from omniocr.storage.models import ExportRow
    from omniocr.storage.repo import Repo

    app = client.app_fixture
    sample = generate(18, pages=1)
    first = _done(client, sample)
    headers = H(app.a)
    url = f"/api/v1/documents/{first['document_id']}/exports"

    def create():
        response = client.post(url, json={"format": "searchable_pdf"}, headers=headers)
        assert response.status_code == 201, response.text
        return response.json()

    old = create()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        row = Repo(s, app.a.scope).get(ExportRow, old["export_id"])
        row.cache_format = "searchable_pdf_u1"
        row.manifest = {**row.manifest, "text_layer": {"placed": 1, "skipped_without_bbox": 0}}
    new = create()
    assert old["export_id"] != new["export_id"] and create() == new
    assert new["format"] == "searchable_pdf" and new["text_layer"]["encoding"] == "unicode-cid-v1"
    legacy = client.get("/api/v1/exports/" + old["export_id"], headers=headers).json()
    assert legacy["artifact_id"] == old["artifact_id"] and "encoding" not in legacy["text_layer"]

    blank = generate(20, pages=1)
    blank.ground_truth["pages"][0]["lines"].clear()
    second = _done(client, blank, "blank")
    result = client.post(
        "/api/v1/exports/batch",
        headers=headers,
        json={"job_ids": [first["job_id"], second["job_id"]], "format": "searchable_pdf"},
    )
    assert result.status_code == 200
    assert result.headers.get("X-OmniOCR-PDF-Gaps") == "2"
    files = verify_zip(result.content)["files"]
    assert files[0]["text_layer"] == new["text_layer"]
    assert files[0]["text_layer"]["preserved"] > 0 and not files[0]["text_layer"]["pages_without_coverage"]
    assert files[1]["text_layer"]["pages_without_added_text"] == [1]
    assert files[1]["job_status"] in {"partial", "succeeded"}


def test_blind_score_reads_original_batch_and_rejects_changed_manifest(client, tmp_path):
    from tools.contract_holdout import predictions

    first = _done(client, generate(21, pages=1))
    second = _done(client, generate(22, pages=1), "two")
    body = {"job_ids": [first["job_id"], second["job_id"]], "format": "json", "workbook_locale": "zh-CN"}
    response = client.post("/api/v1/exports/batch", headers=H(client.app_fixture.a), json=body)
    assert response.status_code == 200
    path = tmp_path / "batch.zip"
    path.write_bytes(response.content)
    assert [b["document"]["produced_by_job"] for b in predictions([path])] == body["job_ids"]
    for patch in [{"revision_sha256": "0" * 64}, {"review_decisions": ["manual"]}, {"revision": 2}]:
        with zipfile.ZipFile(io.BytesIO(response.content)) as src, zipfile.ZipFile(path, "w") as dest:
            manifest = json.loads(src.read("manifest.json"))
            manifest["files"][0].update(patch)
            for name in src.namelist():
                dest.writestr(name, json.dumps(manifest) if name == "manifest.json" else src.read(name))
        with pytest.raises(ValueError):
            list(predictions([path]))


def test_preview_lists_simultaneous_unresolved_warnings_only():
    from omniocr.api.evidence import preview_fields

    reasons = ["CNY_TAX_MISMATCH", "CNY_WORDS_MISMATCH", "FIELD_CONFLICT"]
    field = dict(
        name="amount",
        critical=True,
        disposition="needs_review",
        reasons=[*reasons, "UNKNOWN", "FIELD_CONFLICT"],
    )
    visible, hidden, resolved = preview_fields(
        [
            field,
            dict(field, reasons=[*reasons, "REDACTED_BY_ACL"]),
            dict(field, review={"decision": "correct"}),
        ]
    )["fields"]
    assert visible["alert"] == "CNY_WORDS_MISMATCH"
    assert set(visible["alerts"]) == set(reasons) and len(visible["alerts"]) == 3
    for cell in (hidden, resolved):
        assert cell["alert"] is None and cell["alerts"] == []


def test_batch_table_cells_use_pinned_grid_and_require_workbook(client):
    import openpyxl

    from omniocr.data_factory.synth import ruled_table
    from omniocr.sdk import Client

    first = _done(client, ruled_table(5))
    second = _done(client, ruled_table(7), "second")
    ids = [second["job_id"], first["job_id"]]
    app = client.app_fixture
    headers = H(app.a)
    endpoint = "/api/v1/exports/batch"
    payload = {"job_ids": ids, "format": "json", "include_table_cells": True}
    assert_envelope(client.post(endpoint, json=payload, headers=headers), 422, "INVALID_BATCH")
    sdk = Client(str(client.base_url), app.a.api_key, http=client)
    with zipfile.ZipFile(io.BytesIO(sdk.export_batch(ids, workbook_locale="en"))) as archive:
        assert (
            "Table cells" not in openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx"))).sheetnames
        )
    result = sdk.export_batch(ids, workbook_locale="zh-CN", include_table_cells=True)
    manifest = verify_zip(result)
    with zipfile.ZipFile(io.BytesIO(result)) as archive:
        book = openpyxl.load_workbook(io.BytesIO(archive.read("summary.xlsx")))
        sheet = book["表格单元格"]
        assert sheet.freeze_panes == "C2" and sheet.auto_filter.ref
        rows = list(sheet.values)[1:]
        assert len(rows) == 24
        for n, item in enumerate(manifest["files"], 1):
            doc = json.loads(archive.read(item["path"]))["document"]
            cells = {a["atom_id"]: a for a in doc["pages"][0]["atoms"] if a["kind"] == "cell"}
            subset = [row for row in rows if row[0] == str(n)]
            assert {row[-2] for row in subset} == set(cells)
            for row in subset:
                cell = cells[row[-2]]
                assert row[2] == str(item["revision"]) and row[-1] == ids[n - 1]
                assert row[4:6] == ("1", "p1_t1")
                assert row[6] == openpyxl.utils.get_column_letter(cell["attributes"]["col"] + 1) + str(
                    cell["attributes"]["row"] + 1
                )
                assert (row[10] or "") == cell["text"]
