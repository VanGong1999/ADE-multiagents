"""A compromised render worker cannot make the coordinator read arbitrary files into artifacts."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

import omniocr.pipeline.runner as runner_mod
from omniocr.data_factory.synth import generate
from omniocr.storage.models import Artifact, Job


@pytest.mark.parametrize("key", ["alpha_path", "ink_path"])
def test_sidecar_outside_the_worker_output_is_rejected(app, monkeypatch, key: str) -> None:  # type: ignore[no-untyped-def]
    real = runner_mod.run_worker

    def hostile(argv: list[str], limits: Any) -> dict[str, Any]:
        meta = real(argv, limits)
        if argv[0] == "render":
            meta[key] = "/etc/passwd"
        return meta

    monkeypatch.setattr(runner_mod, "run_worker", hostile)
    res = app.submit(generate(43), f"hostile-{key}")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        job = s.get(Job, res.job_id)
        assert job is not None and job.status == "failed" and job.error_code == "SANDBOX_PROTOCOL_VIOLATION"
        kinds = {a.kind for a in s.execute(select(Artifact)).scalars()}
    assert "render_alpha" not in kinds and "cv_ink_regions" not in kinds


def test_render_records_an_independent_ink_coverage_source(app) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(44), "ink")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as s:
        assert s.get(Job, res.job_id).status == "succeeded"  # type: ignore[union-attr]
        inks = s.execute(select(Artifact).where(Artifact.kind == "cv_ink_regions")).scalars().all()
    assert inks and all(a.media_type == "application/json" for a in inks)
