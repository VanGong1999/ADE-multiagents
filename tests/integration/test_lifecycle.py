"""FR-22.4 lifecycle: grace-period purge, legal hold, shared blobs, append-only guard and restore drill."""

from __future__ import annotations

import io
import shutil
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from tests.conftest import CONTRACT_FIELDS

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.identity.service import IdentityService
from omniocr.intake import lifecycle as lc
from omniocr.intake.retention import delete_document
from omniocr.pipeline.queue import now
from omniocr.storage.models import Artifact, Document, EvidenceReceiptRow, RevisionRow

pytestmark = pytest.mark.integration
LATER = timedelta(days=8)


def _admin(ctx, name="lc-admin"):
    ids = IdentityService(ctx.db)
    boot = ids.bootstrap(name)
    return ids.authenticate(boot.api_key), boot.api_key


def _parse(ctx, scope, seed, key):
    doc = generate(seed)
    (ctx.fixture_dir / f"{doc.sha256}.json").write_text(__import__("json").dumps(doc.ground_truth))
    res = ctx.intake.submit(scope, "c.pdf", io.BytesIO(doc.pdf), key, {"fields": CONTRACT_FIELDS})
    ctx.runner().run_until_idle()
    return res, doc


def _ledger(ctx):
    return lc.DeletionLedger(lc.ledger_path(ctx.var_dir))


def _blob_paths(ctx, scope, document_id):
    with ctx.db.tenant_session(scope) as s:
        doc = s.get(Document, document_id)
        arts = s.execute(select(Artifact).where(Artifact.tenant_id == scope.tenant_id)).scalars().all()
        return {a.id: ctx.store.path_of(a) for a in arts}, doc.source_artifact_id


def test_purge_after_grace_scrubs_content(app_any) -> None:
    ctx = app_any.ctx
    scope, _ = _admin(ctx)
    res, _ = _parse(ctx, scope, 3, "a")
    paths, src_id = _blob_paths(ctx, scope, res.document_id)
    assert paths[src_id].exists()
    delete_document(ctx.db, scope, res.document_id)
    ledger = _ledger(ctx)
    assert lc.purge_due(ctx.db, ctx.store, ledger) == []  # still inside the grace period
    done = lc.purge_due(ctx.db, ctx.store, ledger, at=now() + LATER)
    assert [r.outcome for r in done] == ["purged"] and done[0].blobs_removed >= 1
    assert done[0].counts["revisions"] == 1 and done[0].counts["artifacts"] >= 3
    assert not paths[src_id].exists()
    with ctx.db.tenant_session(scope) as s:
        rev = s.execute(select(RevisionRow).where(RevisionRow.document_id == res.document_id)).scalar_one()
        doc = s.get(Document, res.document_id)
        assert rev.ir == {"purged": True} and rev.purged_at is not None
        assert doc.filename == "" and doc.purged_at is not None and doc.sha256
    report = lc.deletion_report(ctx.db, ledger, scope, res.document_id)
    assert report["status"] == "purged" and report["ledger_seq"] == 1 and report["backup_expires_at"]
    assert not report["source_bytes_present"]
    entry = ledger.entries()[0]
    assert set(entry) == {
        "kind",
        "tenant_id",
        "document_id",
        "at",
        "backup_expires_at",
        "seq",
        "prev",
        "hash",
    }
    assert lc.purge_due(ctx.db, ctx.store, ledger, at=now() + LATER) == []  # idempotent
    assert lc.ledger_status(ctx.db, ledger)["ready"]


def test_shared_blob_survives_purge_of_other_document(app_any) -> None:
    ctx = app_any.ctx
    scope, _ = _admin(ctx)
    a, _ = _parse(ctx, scope, 4, "a")
    ctx.intake.submit(scope, "copy.pdf", io.BytesIO(generate(4).pdf), "b", {"fields": CONTRACT_FIELDS})
    ctx.runner().run_until_idle()
    with ctx.db.tenant_session(scope) as s:
        docs = s.execute(select(Document).order_by(Document.created_at)).scalars().all()
        assert len(docs) == 2
        b_src = s.get(Artifact, docs[1].source_artifact_id)
        b_path = ctx.store.path_of(b_src)
    delete_document(ctx.db, scope, a.document_id)
    lc.purge_due(ctx.db, ctx.store, _ledger(ctx), at=now() + LATER)
    assert b_path.exists()
    with ctx.db.tenant_session(scope) as s:
        from omniocr.storage.repo import Repo

        _, data = ctx.store.read(Repo(s, scope), docs[1].source_artifact_id)
    assert data == generate(4).pdf


def test_legal_hold_blocks_delete_and_purge(app_any) -> None:
    ctx = app_any.ctx
    scope, key = _admin(ctx)
    res, _ = _parse(ctx, scope, 5, "a")
    ledger = _ledger(ctx)
    with pytest.raises(lc.LifecycleError) as ei:
        lc.set_legal_hold(ctx.db, scope, res.document_id, True, None)
    assert ei.value.code == "HOLD_REASON_REQUIRED"
    lc.set_legal_hold(ctx.db, scope, res.document_id, True, "case 1")
    with pytest.raises(PermissionError):
        delete_document(ctx.db, scope, res.document_id)
    lc.set_legal_hold(ctx.db, scope, res.document_id, False, None)
    delete_document(ctx.db, scope, res.document_id)
    lc.set_legal_hold(ctx.db, scope, res.document_id, True, "late hold")
    assert lc.purge_due(ctx.db, ctx.store, ledger, at=now() + LATER) == []
    assert lc.deletion_report(ctx.db, ledger, scope, res.document_id)["status"] == "held"
    lc.set_legal_hold(ctx.db, scope, res.document_id, False, None)
    assert [r.outcome for r in lc.purge_due(ctx.db, ctx.store, ledger, at=now() + LATER)] == ["purged"]
    operator = app_any.a.scope
    with pytest.raises(PermissionError):
        lc.set_legal_hold(ctx.db, operator, res.document_id, True, "x")


def test_append_only_rows_reject_non_purge_updates(app_any) -> None:
    ctx = app_any.ctx
    scope, _ = _admin(ctx)
    res, _ = _parse(ctx, scope, 6, "a")
    with ctx.db.tenant_session(scope) as s:
        from omniocr.storage.repo import Repo

        Repo(s, scope).add(
            EvidenceReceiptRow(
                id="rcp_t",
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                principal_id=scope.principal_id[:40],
                document_id=res.document_id,
                revision=1,
                digest="0" * 64,
                handles=["h"],
                coverage={},
            )
        )
    with pytest.raises((DBAPIError, IntegrityError)), ctx.db.tenant_session(scope) as s:
        s.execute(text("UPDATE evidence_receipts SET handles = '[]' WHERE id = 'rcp_t'"))
    with pytest.raises((DBAPIError, IntegrityError)), ctx.db.tenant_session(scope) as s:
        s.execute(text("DELETE FROM evidence_receipts WHERE id = 'rcp_t'"))
    if ctx.db.engine.dialect.name == "postgresql":
        with pytest.raises(DBAPIError), ctx.db.tenant_session(scope) as s:
            s.execute(
                text("UPDATE evidence_receipts SET purged_at = now(), handles = '[]' WHERE id = 'rcp_t'")
            )
    delete_document(ctx.db, scope, res.document_id)
    done = lc.purge_due(ctx.db, ctx.store, _ledger(ctx), at=now() + LATER)
    assert done[0].counts["receipts"] == 1
    with ctx.db.tenant_session(scope) as s:
        row = s.get(EvidenceReceiptRow, "rcp_t")
        assert row.handles == [] and row.purged_at is not None


def test_restore_drill_reapplies_ledger_before_ready(tmp_path) -> None:
    var = tmp_path / "var"
    ctx = build_context(var)
    scope, key = _admin(ctx)
    res, doc = _parse(ctx, scope, 7, "a")
    keep, _ = _parse(ctx, scope, 8, "b")
    backup = tmp_path / "backup"
    shutil.copytree(var, backup, ignore=shutil.ignore_patterns("ledger"))  # backup taken before the purge
    delete_document(ctx.db, scope, res.document_id)
    lc.purge_due(ctx.db, ctx.store, _ledger(ctx), at=now() + LATER)
    ledger_file = lc.ledger_path(var)
    saved_ledger = ledger_file.read_bytes()
    ctx.db.dispose()

    shutil.rmtree(var)
    shutil.copytree(backup, var)  # restore the database and blobs from the older backup
    ledger_file.parent.mkdir(parents=True)
    ledger_file.write_bytes(saved_ledger)  # the ledger lives outside database backups
    ctx2 = build_context(var)
    with TestClient(create_app(ctx2), raise_server_exceptions=False) as c:
        r = c.get("/api/v1/health/ready")
        assert r.status_code == 503 and r.json()["code"] == "RESTORE_LEDGER_PENDING"
        with pytest.raises(lc.LifecycleError):
            lc.purge_due(ctx2.db, ctx2.store, _ledger(ctx2))
        out = lc.apply_ledger(ctx2.db, ctx2.store, _ledger(ctx2))
        assert out["applied"] == 1 and out["outcomes"] == {"purged": 1}
        assert c.get("/api/v1/health/ready").status_code == 200
        h = {"Authorization": f"Bearer {key}"}
        assert c.get(f"/api/v1/documents/{res.document_id}/inspect", headers=h).status_code == 404
        assert c.get(f"/api/v1/documents/{keep.document_id}/inspect", headers=h).status_code == 200
        rep = c.get(f"/api/v1/documents/{res.document_id}/deletion-report", headers=h).json()
        assert rep["status"] == "purged" and rep["ledger_seq"] == 1
        audit = c.get("/api/v1/audit", headers=h).json()
        assert "document.purged" in {e["action"] for e in audit["events"]}
        assert doc.ground_truth["fields"]["contract_no"] not in str(audit)
    assert lc.apply_ledger(ctx2.db, ctx2.store, _ledger(ctx2))["applied"] == 0
    ctx2.db.dispose()


def test_tampered_ledger_blocks_readiness(app) -> None:
    ctx = app.ctx
    scope, _ = _admin(ctx)
    res, _ = _parse(ctx, scope, 9, "a")
    delete_document(ctx.db, scope, res.document_id)
    ledger = _ledger(ctx)
    lc.purge_due(ctx.db, ctx.store, ledger, at=now() + LATER)
    raw = ledger.path.read_text().replace(res.document_id, "doc_other")
    ledger.path.write_text(raw)
    st = lc.ledger_status(ctx.db, ledger)
    assert not st["ready"] and st["reason"] == "LEDGER_TAMPERED"


def test_api_delete_hold_and_audit_permissions(app) -> None:
    ctx = app.ctx
    scope, key = _admin(ctx)
    res, _ = _parse(ctx, scope, 10, "a")
    with TestClient(create_app(ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {key}"}
        r = c.put(
            f"/api/v1/documents/{res.document_id}/legal-hold", headers=h, json={"hold": True, "reason": "x"}
        )
        assert r.status_code == 200 and r.json()["legal_hold"]
        r = c.delete(f"/api/v1/documents/{res.document_id}", headers=h)
        assert r.status_code == 409 and r.json()["code"] == "LEGAL_HOLD"
        c.put(f"/api/v1/documents/{res.document_id}/legal-hold", headers=h, json={"hold": False})
        r = c.delete(f"/api/v1/documents/{res.document_id}", headers=h)
        assert r.status_code == 202 and r.json()["purge"] == "SCHEDULED" and r.json()["purge_after"]
        assert c.post("/api/v1/lifecycle/purge", headers=h).json()["purged"] == []
        op = {"Authorization": f"Bearer {app.a.api_key}"}
        assert c.get("/api/v1/audit", headers=op).status_code == 403
        assert c.post("/api/v1/lifecycle/purge", headers=op).status_code == 403
        assert c.put(
            f"/api/v1/documents/{res.document_id}/legal-hold", headers=op, json={"hold": False}
        ).status_code in (
            403,
            404,
        )
