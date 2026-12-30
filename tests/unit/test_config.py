from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omniocr.config import (
    DiskPressure,
    RunScope,
    StorageBudget,
    active_approval,
    check_disk_admission,
    load_profile,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "name,scope",
    [
        ("mock", RunScope.MOCK),
        ("cpu", RunScope.OFFLINE_REAL),
        ("authorized-existing", RunScope.AUTHORIZED_LIVE),
    ],
)
def test_profiles_load_with_safe_defaults(name: str, scope: RunScope) -> None:
    p = load_profile(name)
    assert p.scope is scope
    assert p.auto_accept is False
    assert p.egress["deepseek"] == "disabled"
    assert p.concurrency.per_external_engine == 1 and p.concurrency.global_ == 2
    assert p.limits.max_pages == 200 and p.limits.max_file_bytes == 100 * 1024 * 1024
    assert not {"E01", "E02", "E03", "E04", "E05"} & set(p.engines)


def _approval(root: Path, start: datetime, end: datetime, kill: bool = False) -> None:
    d = root / "configs" / "approvals"
    d.mkdir(parents=True)
    (d / "A4.yaml").write_text(
        f"id: A4\nscope: s\nwindow: {{start: {start.isoformat()}, end: {end.isoformat()}}}\n"
        "budget: {max_calls: 1}\nkill_switch: configs/approvals/A4.disabled\n"
    )
    if kill:
        (d / "A4.disabled").write_text("")


def test_approval_absent_expired_and_killed(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    assert active_approval("A4", tmp_path) is None
    _approval(tmp_path / "a", now - timedelta(hours=2), now - timedelta(hours=1))
    assert active_approval("A4", tmp_path / "a") is None
    _approval(tmp_path / "b", now - timedelta(hours=1), now + timedelta(hours=1), kill=True)
    assert active_approval("A4", tmp_path / "b") is None
    _approval(tmp_path / "c", now - timedelta(hours=1), now + timedelta(hours=1))
    assert active_approval("A4", tmp_path / "c") is not None


def test_disk_admission_budget(tmp_path: Path) -> None:
    (tmp_path / "blob").write_bytes(b"x" * 2048)
    with pytest.raises(DiskPressure):
        check_disk_admission(tmp_path, StorageBudget(var_budget_bytes=1024, refuse_when_fs_used_ratio=0.999))
    check_disk_admission(tmp_path, StorageBudget(var_budget_bytes=10**9, refuse_when_fs_used_ratio=0.999))
    with pytest.raises(DiskPressure):
        check_disk_admission(tmp_path, StorageBudget(var_budget_bytes=10**9, refuse_when_fs_used_ratio=0.01))
