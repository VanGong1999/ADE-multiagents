"""Identical pixels can belong to different provider inputs."""

from dataclasses import replace

import pytest
from sqlalchemy import select
from tests.integration.test_auto_templates import merge
from tests.integration.test_fr02_inputs import _result

from omniocr.data_factory.synth import generate
from omniocr.engines.base import EngineErrorCode
from omniocr.storage.models import CandidateRow, Invocation, Job

pytestmark = pytest.mark.integration


def test_same_pixels_are_scoped_to_source_and_ordinal(app, monkeypatch):
    one = generate(22300)
    two = merge(one, one)
    two.ground_truth["pages"] = [dict(one.ground_truth["pages"][0], page_index=i) for i in range(2)]
    provider = app.ctx.providers["FIXTURE"]
    recognize = provider.recognize
    calls = []

    def contextual(page, timeout):
        calls.append((page.source_sha256, page.page_index))
        result = recognize(page, timeout)
        marker = f"{page.source_sha256[:8]}-{page.page_index}"
        return replace(
            result, observations=[replace(result.observations[0], text=marker)], raw_payload=marker.encode()
        )

    monkeypatch.setattr(provider, "recognize", contextual)
    hashes = set()
    for i, doc in enumerate((one, two, two)):
        job = app.submit(doc, f"source-{i}", options={"repair": "off", "native_text": "off"})
        app.ctx.runner().run_until_idle()
        pages = _result(app, job.job_id, "render")["pages"]
        hashes.update(p["sha256"] for p in pages)
        assert len(hashes) == 1
        with app.ctx.db.tenant_session(app.a.scope) as s:
            rows = s.scalars(
                select(CandidateRow)
                .where(CandidateRow.job_id == job.job_id)
                .order_by(CandidateRow.page_index)
            ).all()
            assert [r.data["text"] for r in rows] == [f"{doc.sha256[:8]}-{j}" for j in range(len(pages))]
        entries = _result(app, job.job_id, "recognize")["engines"]
        assert [v["FIXTURE"]["cache"] for v in entries.values()] == ["hit" if i == 2 else "miss"] * len(pages)
    assert calls == [(one.sha256, 0), (two.sha256, 0), (two.sha256, 1)]


def test_unexpected_version_is_rejected_and_never_cached(app, monkeypatch):
    doc = generate(22301)
    provider = app.ctx.providers["FIXTURE"]
    original = provider.recognize
    with monkeypatch.context() as m:
        m.setattr(provider, "recognize", lambda p, t: replace(original(p, t), engine_version="other"))
        job = app.submit(doc, "drifted")
        app.ctx.runner().run_until_idle()
        with app.ctx.db.tenant_session(app.a.scope) as s:
            assert s.get(Job, job.job_id).status == "failed"
            inv = s.scalars(select(Invocation).where(Invocation.job_id == job.job_id)).one()
            assert inv.state == "failed" and inv.reason == EngineErrorCode.DRIFT.value
            assert not s.scalars(select(CandidateRow).where(CandidateRow.job_id == job.job_id)).all()
    assert len(app.ctx.ocr_cache) == 0
    job = app.submit(doc, "restored")
    app.ctx.runner().run_until_idle()
    assert _result(app, job.job_id, "recognize")["engines"]["0"]["FIXTURE"]["cache"] == "miss"


def test_unversioned_provider_cannot_seed_cache(app, monkeypatch):
    doc = generate(22302)
    provider = app.ctx.providers["FIXTURE"]
    original = provider.recognize
    monkeypatch.setattr(provider, "version", lambda: None)
    monkeypatch.setattr(
        provider, "recognize", lambda p, t: replace(original(p, t), engine_version="reported")
    )
    job = app.submit(doc, "unversioned")
    app.ctx.runner().run_until_idle()
    assert _result(app, job.job_id, "recognize")["engines"]["0"]["FIXTURE"]["status"] == "ok"
    assert len(app.ctx.ocr_cache) == 0


def test_version_switch_refreshes_and_hits_keep_diagnostics(app, monkeypatch):
    doc = generate(22303)
    provider = app.ctx.providers["FIXTURE"]
    original = provider.recognize
    monkeypatch.setattr(provider, "version", lambda: version)
    monkeypatch.setattr(
        provider, "recognize", lambda p, t: replace(original(p, t), engine_version=version, lineage=None)
    )
    for i, version in enumerate(("v1", "v2", "v2")):
        job = app.submit(doc, f"version-{i}", options={"repair": "off"})
        app.ctx.runner().run_until_idle()
        entry = _result(app, job.job_id, "recognize")["engines"]["0"]["FIXTURE"]
        assert entry["cache"] == ("hit" if i == 2 else "miss")
        assert entry["engine_version"] == version
        assert "lineage_unknown" in entry["warnings"]
