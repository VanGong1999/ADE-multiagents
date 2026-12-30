from __future__ import annotations

import io
from pathlib import Path

import pytest
from sqlalchemy import select
from tests.conftest import _make_app

from omniocr.app_context import build_context
from omniocr.data_factory.synth import corrupt_pdf, encrypted_pdf, generate
from omniocr.engines.fixture import FixtureFaults
from omniocr.storage.models import Job, PageRow, ReviewItem, WorkItem

pytestmark = pytest.mark.integration


def _raw_submit(app, data: bytes, key: str):
    return app.ctx.intake.submit(app.a.scope, "x.pdf", io.BytesIO(data), key, {"fields": []})


@pytest.mark.parametrize("maker,code", [(corrupt_pdf, "PDF_CORRUPT"), (encrypted_pdf, "PASSWORD_REQUIRED")])
def test_bad_pdf_fails_without_retry(app, maker, code) -> None:
    res = _raw_submit(app, maker(1), "k")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "failed" and job.error_code == code
        attempts = (
            s.execute(select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "inspect"))
            .scalars()
            .all()
        )
        assert len(attempts) == 1


def test_failed_page_makes_job_partial_with_review(tmp_path: Path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(fail_pages={1}))
    app = _make_app(ctx)
    res = app.submit(generate(5, pages=2), "k")
    import time

    for _ in range(40):  # the failed page gets one delayed successor (FR-38.2) before the job settles
        ctx.runner().run_until_idle()
        with ctx.db.tenant_session(app.a.scope) as s:
            if s.execute(select(Job.status).where(Job.id == res.job_id)).scalar_one() != "running":
                break
        time.sleep(0.1)
    with ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "partial" and job.result_revision == 1
        reasons = [r for item in s.execute(select(ReviewItem)).scalars() for r in item.reason_codes]
        assert "ENGINE_FAILED:FIXTURE:ENGINE_UNAVAILABLE" in reasons
        outcomes = {p.page_index: p.outcome for p in s.execute(select(PageRow)).scalars()}
        assert outcomes == {0: "partial", 1: "partial"}


def test_all_engines_failing_fails_job_after_bounded_retry(tmp_path: Path) -> None:
    ctx = build_context(tmp_path / "var", faults=FixtureFaults(timeout=True))
    app = _make_app(ctx)
    res = app.submit(generate(5), "k")
    import time

    for _ in range(5):
        ctx.runner().run_until_idle()
        time.sleep(0.25)
    with ctx.db.tenant_session(app.a.scope) as s:
        job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
        assert job.status == "failed" and job.error_code == "ALL_ENGINES_FAILED"
        attempts = (
            s.execute(select(WorkItem).where(WorkItem.job_id == res.job_id, WorkItem.node_id == "recognize"))
            .scalars()
            .all()
        )
        assert len(attempts) == 2
