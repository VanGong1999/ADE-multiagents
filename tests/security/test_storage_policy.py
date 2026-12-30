"""NFR-04 storage policy: the artifact store is private to the service account, originals stay byte-for-
byte unchanged across runs and revisions, and tampering is refused instead of served. Deletion proof
(hash-chained ledger, purge, restore gating) is covered by tests/integration/test_lifecycle.py; database
least privilege by tests/integration/test_migrations.py and the RLS tests."""

from __future__ import annotations

import hashlib
import stat

import pytest
from sqlalchemy import select

from omniocr.storage.artifacts import ArtifactIntegrityError
from omniocr.storage.models import Artifact, Document
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.security


def _mode(p) -> int:  # type: ignore[no-untyped-def]
    return stat.S_IMODE(p.stat().st_mode)


def test_store_is_private_and_blobs_read_only(app, synth) -> None:  # type: ignore[no-untyped-def]
    app.submit(synth, "perm")
    app.ctx.runner().run_until_idle()
    root = app.ctx.store.root
    dirs = [root, *(p for p in root.rglob("*") if p.is_dir())]
    blobs = [p for p in root.rglob("*") if p.is_file() and ".staging" not in p.parts]
    assert len(blobs) >= 3
    assert [d for d in dirs if _mode(d) & 0o077] == []
    assert {_mode(b) for b in blobs} == {0o400}


def test_original_is_unchanged_across_runs_and_tampering_is_refused(app, synth) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(synth, "orig")
    app.ctx.runner().run_until_idle()
    app.ctx.intake.reprocess(app.a.scope, res.document_id, "orig-2", {"fields": []})
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        doc = s.execute(select(Document).where(Document.id == res.document_id)).scalar_one()
        art, data = app.ctx.store.read(Repo(s, app.a.scope), doc.source_artifact_id, include_hidden=True)
        assert data == synth.pdf and hashlib.sha256(data).hexdigest() == art.sha256 == doc.sha256
        path = app.ctx.store.path_of(art)
        sources = s.execute(select(Artifact).where(Artifact.sha256 == doc.sha256)).scalars().all()
        assert len({a.storage_key for a in sources}) == 1

        staged = app.ctx.store.stage_bytes(b"%PDF-1.4 different bytes")
        staged.path.write_bytes(b"changed after hashing")
        with pytest.raises(ArtifactIntegrityError):
            app.ctx.store.commit(Repo(s, app.a.scope), staged, kind="source", media_type="application/pdf")

        path.chmod(0o600)
        path.write_bytes(synth.pdf[:-10] + b"tampered!!")
        with pytest.raises(ArtifactIntegrityError):
            app.ctx.store.read(Repo(s, app.a.scope), doc.source_artifact_id, include_hidden=True)


def test_stage_copy_verifies_before_use_and_never_replaces_files(app, synth, tmp_path, monkeypatch):
    res = app.submit(synth, "copy")
    store = app.ctx.store
    with app.ctx.db.tenant_session(app.a.scope) as s:
        repo = Repo(s, app.a.scope)
        doc = repo.get(Document, res.document_id)
        art = repo.get(Artifact, doc.source_artifact_id)
        original = store.path_of(art)
        target = tmp_path / "copy"
        target.write_bytes(b"existing")
        with pytest.raises(FileExistsError):
            store.copy_verified(repo, art.id, target)
        assert target.read_bytes() == b"existing"
        target.unlink()
        with monkeypatch.context() as m:
            m.setattr(type(target), "read_bytes", lambda _: pytest.fail("whole-file copy"))
            store.copy_verified(repo, art.id, target)
        assert target.read_bytes() == synth.pdf
        target.unlink()
        original.chmod(0o600)
        for altered in (synth.pdf + b"extra", synth.pdf[:-1], b"!" + synth.pdf[1:]):
            original.write_bytes(altered)
            with pytest.raises(ArtifactIntegrityError):
                store.copy_verified(repo, art.id, target)
            assert not target.exists()


def test_inspect_and_render_never_load_whole_original(app, synth, monkeypatch):
    res = app.submit(synth, "stream")
    store = app.ctx.store
    with app.ctx.db.tenant_session(app.a.scope) as s:
        source = Repo(s, app.a.scope).get(Document, res.document_id).source_artifact_id
    read = store.read

    def guard(repo, artifact_id, **kwargs):
        assert artifact_id != source
        return read(repo, artifact_id, **kwargs)

    monkeypatch.setattr(store, "read", guard)
    runner = app.ctx.runner()
    assert runner.run_once() and runner.run_once()
    from omniocr.storage.models import PageRow

    with app.ctx.db.tenant_session(app.a.scope) as s:
        row = s.scalars(select(PageRow).where(PageRow.job_id == res.job_id)).first()
        assert row and row.checkpointed_at is not None


def test_streamed_worker_outputs_enforce_limits_and_cleanup(app, synth, tmp_path, monkeypatch):
    from dataclasses import replace

    from omniocr.pipeline.runner import StageFailure

    res = app.submit(synth, "worker-output")
    runner = app.ctx.runner()
    lease = runner.q.claim()
    assert lease is not None and lease.job_id == res.job_id
    runner.d.sandbox = replace(runner.d.sandbox, file_size_bytes=16)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        source = Repo(s, app.a.scope).get(Document, res.document_id).source_artifact_id
    path = tmp_path / "page.png"
    link = tmp_path / "link.png"
    path.write_bytes(b"x" * 17)
    link.symlink_to(path)

    def put(target, parent=source):
        return runner._put(lease, target, "render", "image/png", parent)

    monkeypatch.setattr(type(path), "read_bytes", lambda _: pytest.fail("whole-file read"))
    with pytest.raises(StageFailure, match="oversized output"):
        put(path)
    path.write_bytes(b"x" * 16)
    with pytest.raises(StageFailure, match="invalid output"):
        put(link)
    with pytest.raises(ArtifactIntegrityError, match="parent artifact"):
        put(path, "missing")
    artifact = put(path)
    assert artifact.sha256 == hashlib.sha256(b"x" * 16).hexdigest()
    assert artifact.parent_artifact_id == source and not artifact.visible
    assert not list((app.ctx.store.root / ".staging").iterdir())
