from __future__ import annotations

import threading

import pytest
from sqlalchemy import func, select

from omniocr.data_factory.synth import generate
from omniocr.intake.service import IdempotencyConflict
from omniocr.storage.models import Document, Job

pytestmark = pytest.mark.integration


def _count(app, model, tenant=None) -> int:
    t = tenant or app.a
    with app.ctx.db.tenant_session(t.scope) as s:
        return s.execute(
            select(func.count()).select_from(model).where(model.tenant_id == t.scope.tenant_id)
        ).scalar()


def test_same_key_same_body_replays(app_any, synth) -> None:
    app = app_any
    r1 = app.submit(synth, "order-1")
    r2 = app.submit(synth, "order-1")
    assert r1.job_id == r2.job_id and not r1.replayed and r2.replayed
    assert _count(app, Job) == 1 and _count(app, Document) == 1


def test_same_key_different_body_conflicts(app_any, synth) -> None:
    app = app_any
    app.submit(synth, "order-1")
    with pytest.raises(IdempotencyConflict):
        app.submit(generate(43), "order-1")
    with pytest.raises(IdempotencyConflict):
        app.submit(synth, "order-1", options={"fields": [], "dpi": 150})
    assert _count(app, Job) == 1


def test_key_scope_is_per_tenant(app, synth) -> None:
    ra = app.submit(synth, "order-1")
    rb = app.submit(synth, "order-1", tenant=app.b)
    assert ra.job_id != rb.job_id and not rb.replayed


def test_concurrent_duplicate_submissions_create_one_job(app_any, synth) -> None:
    app = app_any
    app.register(synth)
    results, errors = [], []
    barrier = threading.Barrier(20)

    def go() -> None:
        barrier.wait()
        try:
            results.append(app.submit(synth, "race"))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, errors
    assert len({r.job_id for r in results}) == 1
    assert _count(app, Job) == 1


def test_cpu_template_language_recommendation_and_overrides(app, tmp_path) -> None:
    from omniocr.app_context import build_context

    cpu = build_context(tmp_path / "cpu", profile="cpu")
    try:
        for template in ("purchase_contract", "vat_invoice"):
            options = {"schema": {"template": template}}
            normalize = cpu.intake.normalize_options
            assert normalize(options, app.a.scope)["languages"] == "chi_sim+eng"
            assert normalize(options | {"languages": "auto"}, app.a.scope)["languages"] == "chi_sim"
            assert normalize(options | {"languages": "eng"}, app.a.scope)["languages"] == "eng"
            fixture = options | {"languages": "auto", "engines": ["FIXTURE"]}
            assert normalize(fixture, app.a.scope)["languages"] == "chi_sim+eng"
        assert normalize({"languages": "auto"})["languages"] == "chi_sim+eng"
    finally:
        cpu.db.dispose()
