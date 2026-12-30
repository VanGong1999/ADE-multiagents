"""Revoke the submitter between two table reads or at the revision commit boundary."""

import pytest
from sqlalchemy import select

from omniocr.data_factory.invoice import generate_invoice
from omniocr.pipeline.runner import Runner
from omniocr.storage.models import Job, Principal, ReviewItem, RevisionRow, WorkItem

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("boundary", ["tables", "publication"])
def test_continued_invoice_loses_access(app, monkeypatch, boundary):
    doc = generate_invoice(43192 + int(boundary == "tables"), rows=40)
    assert doc.ground_truth["tables"][1]["continuation_of"] == 0
    jid = app.submit(doc, f"revoked-{boundary}", options={"schema": {"template": "vat_invoice"}}).job_id
    reads = []
    revoked = []

    def revoke():
        with app.ctx.db.tenant_session(app.a.scope) as s:
            submitter = s.get(Principal, s.get(Job, jid).created_by)
            submitter.disabled = True
        revoked.append(True)

    read = Runner._read_artifact

    def observe(self, lease, artifact_id, **kwargs):
        art, data = read(self, lease, artifact_id, **kwargs)
        if lease.stage == "reconcile" and art.kind == "cv_ruled_tables":
            reads.append(art.id)
            if len(reads) == 1 and boundary == "tables":
                revoke()
        return art, data

    monkeypatch.setattr(Runner, "_read_artifact", observe)
    finalize = Runner.stage_finalize

    def interrupt(self, lease):
        prepared = finalize(self, lease)
        if boundary == "publication":
            revoke()
        return prepared

    monkeypatch.setattr(Runner, "stage_finalize", interrupt)
    app.ctx.runner().run_until_idle()
    assert revoked == [True]
    if boundary == "tables":
        assert len(reads) == 1
    else:
        assert len(set(reads)) == 2
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, jid)
        assert (job.status, job.error_code) == ("failed", "POLICY_DENIED")
        assert not s.scalar(select(RevisionRow.id).where(RevisionRow.job_id == jid))
        assert not s.scalar(select(ReviewItem.id).where(ReviewItem.job_id == jid))
        if boundary == "publication":
            failed = s.scalars(
                select(WorkItem).where(WorkItem.job_id == jid, WorkItem.status == "failed")
            ).one()
            assert failed.payload["context_manifest_ids"]
        if boundary == "tables":
            assert not s.scalar(
                select(WorkItem.id).where(
                    WorkItem.job_id == jid, WorkItem.node_id == "extract", WorkItem.status == "succeeded"
                )
            )


def test_revoke_during_checkpoint_materialization(app, monkeypatch):
    from tests.integration.test_successor_resume import _drain, interrupt

    jid, provider, lease, _ = interrupt(app)
    original = Runner._resolve_entry
    recovered = []

    def resolve(self, attempt, ref):
        value = original(self, attempt, ref)
        recovered.append(ref)
        if len(recovered) == 1:
            with app.ctx.db.tenant_session(app.a.scope) as s:
                s.get(Job, jid).authorization_epoch += 1
        return value

    monkeypatch.setattr(Runner, "_resolve_entry", resolve)
    job = _drain(app.ctx, app, jid)
    assert len(recovered) == 1
    assert (job.status, job.error_code) == ("failed", "POLICY_DENIED")
    assert provider.calls[4] == 1
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert not s.scalar(select(RevisionRow.id).where(RevisionRow.job_id == jid))
