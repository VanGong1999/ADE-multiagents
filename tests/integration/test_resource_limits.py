"""NFR-05 resource limits. Disk high-water admission refusal is tested in test_fault_matrix (storage
pressure), queue and per-tenant quotas in test_quotas, worker CPU/RAM/time rlimits in the sandbox tests;
this file covers cleanup that touches only the store's own abandoned files and the bounded upload."""

from __future__ import annotations

import os
import time

import pytest
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.storage.artifacts import ArtifactStore

pytestmark = pytest.mark.integration


def test_staging_sweep_removes_only_stale_own_files(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = ArtifactStore(tmp_path / "artifacts")
    staging = store.root / ".staging"
    outside = tmp_path / "user-data.bin"
    outside.write_bytes(b"not ours")
    old = time.time() - 7200
    stale = store.stage_bytes(b"abandoned").path
    fresh = store.stage_bytes(b"in flight").path
    link = staging / "link"
    link.symlink_to(outside)
    sub = staging / "subdir"
    sub.mkdir()
    (sub / "x").write_bytes(b"x")
    for p in (stale, sub / "x"):
        os.utime(p, (old, old))
    os.utime(link, (old, old), follow_symlinks=False)
    os.utime(outside, (old, old))

    assert store.sweep_staging(max_age_s=3600) == 1
    assert not stale.exists() and fresh.exists() and link.is_symlink() and (sub / "x").exists()
    assert outside.read_bytes() == b"not ours"


def test_startup_sweeps_abandoned_staging(tmp_path) -> None:  # type: ignore[no-untyped-def]
    ctx = build_context(tmp_path / "var")
    stale = ctx.store.stage_bytes(b"crash leftover").path
    old = time.time() - 7200
    os.utime(stale, (old, old))
    ctx.db.dispose()
    ctx = build_context(tmp_path / "var")
    assert not stale.exists()
    ctx.db.dispose()


def test_oversize_upload_is_refused_without_residue(app) -> None:  # type: ignore[no-untyped-def]
    limit = 4096
    limits = app.ctx.profile.limits.model_copy(update={"max_file_bytes": limit})
    app.ctx.intake.profile = app.ctx.profile.model_copy(update={"limits": limits})
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        r = c.post(
            "/api/v1/jobs",
            headers={"Authorization": f"Bearer {app.a.api_key}"},
            files={"file": ("big.pdf", b"%PDF-1.4\n" + b"0" * limit, "application/pdf")},
        )
    assert r.status_code == 413
    assert list((app.ctx.store.root / ".staging").iterdir()) == []
