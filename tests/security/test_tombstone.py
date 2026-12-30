"""FR-35.2 tombstone-before-read: once a document is deleted, every read path is 404 and no worker can
publish for it."""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.conftest import CONTRACT_FIELDS

from omniocr.api.app import create_app
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import AuthError
from omniocr.intake.retention import delete_document
from omniocr.intake.service import IdempotencyConflict
from omniocr.storage.artifacts import ArtifactTombstoned
from omniocr.storage.models import Artifact, AuditEvent, Job, RevisionRow, WorkItem
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.security


def H(t):
    return {"Authorization": f"Bearer {t.api_key}"}


def test_delete_hides_every_read_path(app, synth) -> None:
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        app.register(synth)
        r = c.post(
            "/api/v1/jobs",
            headers={**H(app.a), "Idempotency-Key": "del-1"},
            files={"file": ("c.pdf", synth.pdf, "application/pdf")},
            data={"options": json.dumps({"fields": CONTRACT_FIELDS})},
        )
        job_id, doc_id = r.json()["job_id"], r.json()["document_id"]
        app.ctx.runner().run_until_idle()
        assert c.get(f"/api/v1/jobs/{job_id}/result", headers=H(app.a)).status_code == 200
        exp = c.post(f"/api/v1/documents/{doc_id}/exports", headers=H(app.a), json={"format": "json"}).json()
        with app.ctx.db.tenant_session(app.a.scope) as s:
            arts = [a.id for a in s.execute(select(Artifact).where(Artifact.job_id == job_id)).scalars()]
        assert len(arts) >= 4

        before = c.get("/api/v1/reviews", headers=H(app.a)).json()["reviews"]
        assert any(r["job_id"] == job_id for r in before)
        # another tenant cannot delete (404, not 403: existence is not revealed)
        assert c.delete(f"/api/v1/documents/{doc_id}", headers=H(app.b)).status_code == 404
        d = c.delete(f"/api/v1/documents/{doc_id}", headers=H(app.a))
        assert (
            d.status_code == 202 and d.json()["status"] == "tombstoned" and d.json()["purge"] == "SCHEDULED"
        )
        assert c.delete(f"/api/v1/documents/{doc_id}", headers=H(app.a)).json()["already_deleted"] is True

        for url in (
            f"/api/v1/jobs/{job_id}",
            f"/api/v1/jobs/{job_id}/result",
            f"/api/v1/jobs/{job_id}/events",
            f"/api/v1/documents/{doc_id}/pages/0",
            f"/api/v1/exports/{exp['export_id']}",
            *[f"/api/v1/artifacts/{a}" for a in arts],
        ):
            assert c.get(url, headers=H(app.a)).status_code == 404, url
        assert c.post(f"/api/v1/jobs/{job_id}/events/token", headers=H(app.a)).status_code == 404
        assert (
            c.post(
                f"/api/v1/documents/{doc_id}/exports", headers=H(app.a), json={"format": "json"}
            ).status_code
            == 404
        )
        assert job_id not in [j["job_id"] for j in c.get("/api/v1/jobs", headers=H(app.a)).json()["jobs"]]
        assert all(
            r["job_id"] != job_id for r in c.get("/api/v1/reviews", headers=H(app.a)).json()["reviews"]
        )
        replay = c.post(
            "/api/v1/jobs",
            headers={**H(app.a), "Idempotency-Key": "del-1"},
            files={"file": ("c.pdf", synth.pdf, "application/pdf")},
            data={"options": json.dumps({"fields": CONTRACT_FIELDS})},
        )
        assert replay.status_code == 409


def test_viewer_cannot_delete(app, synth) -> None:
    res = app.submit(synth, "v")
    sc = app.a.scope
    viewer = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"viewer"}))
    with pytest.raises(AuthError):
        delete_document(app.ctx.db, viewer, res.document_id)


def test_delete_during_run_fences_publication(app_any, synth) -> None:
    app = app_any
    res = app.submit(synth, "mid", options={"fields": CONTRACT_FIELDS})
    r = app.ctx.runner()
    for _ in range(3):
        r.run_once()
    t = delete_document(app.ctx.db, app.a.scope, res.document_id)
    assert t.jobs == 1 and t.artifacts >= 1
    r.run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "cancelled" and job.result_revision is None
        assert job.authorization_epoch == 2
        assert s.execute(select(RevisionRow).where(RevisionRow.job_id == res.job_id)).first() is None
        assert not s.execute(
            select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.status.in_(["ready", "running"]))
        ).first()
        assert s.execute(select(AuditEvent).where(AuditEvent.action == "document.tombstoned")).first()
        src = s.execute(
            select(Artifact).where(Artifact.job_id == res.job_id, Artifact.kind == "source")
        ).scalar_one()
        with pytest.raises(ArtifactTombstoned):
            app.ctx.store.read(Repo(s, app.a.scope), src.id, include_hidden=True)
    with pytest.raises(IdempotencyConflict):
        app.ctx.intake.submit(app.a.scope, "c.pdf", io.BytesIO(synth.pdf), "mid", {"fields": CONTRACT_FIELDS})
