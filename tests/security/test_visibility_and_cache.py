from __future__ import annotations

import pytest
from sqlalchemy import select

from omniocr.exports.service import ExportService
from omniocr.pipeline.runner import Runner, StageFailure
from omniocr.storage.artifacts import stricter_class
from omniocr.storage.cache import CacheKey, ScopedCache
from omniocr.storage.models import Artifact, Job, RevisionRow
from omniocr.storage.repo import Repo

pytestmark = pytest.mark.security


class CountingProvider:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.engine_id = inner.engine_id
        self.calls = 0

    def version(self):
        return self.inner.version()

    def capabilities(self):
        return self.inner.capabilities()

    def health(self):
        return self.inner.health()

    def recognize(self, page, timeout_s):
        self.calls += 1
        return self.inner.recognize(page, timeout_s)


def _count(app) -> CountingProvider:
    wrapped = CountingProvider(app.ctx.providers["FIXTURE"])
    app.ctx.providers["FIXTURE"] = wrapped
    return wrapped


def test_cache_is_scoped_by_tenant(app, synth) -> None:
    counter = _count(app)
    app.submit(synth, "first")
    app.ctx.runner().run_until_idle()
    pages = counter.calls
    assert pages == 2
    app.submit(synth, "second")
    app.ctx.runner().run_until_idle()
    assert counter.calls == pages  # same tenant/workspace/source/snapshot: served from cache
    app.submit(synth, "first", tenant=app.b)
    app.ctx.runner().run_until_idle()
    assert counter.calls == 2 * pages  # identical bytes in another tenant never share an entry
    with app.ctx.db.tenant_session(app.b.scope) as s:
        repo = Repo(s, app.b.scope)
        assert [j.status for j in repo.all(repo.select(Job))] == ["succeeded"]


def test_cache_key_dimensions() -> None:
    base = dict(
        tenant_id="t",
        workspace_id="w",
        stage="recognize",
        source_sha256="a" * 64,
        snapshot="E09@5|eng|200",
        data_class="unclassified",
    )
    cache: ScopedCache[str] = ScopedCache(max_entries=2)
    cache.put(CacheKey(**base), "v")
    for dim, other in [
        ("tenant_id", "t2"),
        ("workspace_id", "w2"),
        ("snapshot", "E09@5|eng|300"),
        ("data_class", "internal"),
        ("stage", "render"),
    ]:
        assert cache.get(CacheKey(**{**base, dim: other})) is None
    assert cache.get(CacheKey(**base)) == "v"
    with pytest.raises(ValueError):
        CacheKey(**{**base, "tenant_id": ""})
    cache.put(CacheKey(**{**base, "snapshot": "x"}), "1")
    cache.put(CacheKey(**{**base, "snapshot": "y"}), "2")
    assert len(cache) == 2 and cache.invalidate_tenant("t") == 2


def test_failed_job_publishes_nothing(app, synth, monkeypatch) -> None:
    def boom(self, lease):
        raise StageFailure("INVALID_PLAN", "injected non-retryable failure before commit")

    monkeypatch.setattr(Runner, "stage_verify", boom)
    res = app.submit(synth, "fail")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.execute(select(Job.status).where(Job.id == res.job_id)).scalar_one() == "failed"
        assert s.execute(select(RevisionRow)).scalars().all() == []
        derived = s.execute(select(Artifact).where(Artifact.kind != "source")).scalars().all()
        assert derived and all(not a.visible for a in derived)
        repo = Repo(s, app.a.scope)
        for a in derived:
            with pytest.raises(FileNotFoundError):  # same error as a nonexistent id
                app.ctx.store.read(repo, a.id)
    with pytest.raises(LookupError):
        ExportService(app.ctx.db, app.ctx.store).create(app.a.scope, res.document_id, "json", None)


def test_derivatives_inherit_stricter_class_and_lineage(app, synth) -> None:
    res = app.submit(synth, "lin")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        repo = Repo(s, app.a.scope)
        render = s.execute(select(Artifact).where(Artifact.kind == "render")).scalars().first()
        chain = app.ctx.store.lineage(repo, render.id)
        assert [a.kind for a in chain] == ["render", "source"]
        raw = s.execute(select(Artifact).where(Artifact.kind == "raw_response")).scalars().first()
        assert [a.kind for a in app.ctx.store.lineage(repo, raw.id)] == ["raw_response", "render", "source"]
        child = app.ctx.store.put_bytes(
            repo, b"x", kind="roi", media_type="image/png", parent_id=render.id, data_class="synthetic"
        )
        assert child.data_class == "unclassified"  # cannot be relabeled looser than its parent
    assert stricter_class("synthetic", "internal") == "internal"
    assert stricter_class("approved_public", "made-up-label") == "restricted"
    assert res.job_id
