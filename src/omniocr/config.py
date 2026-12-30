"""Runtime profiles, resource budgets and approval files."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

PACKAGED_ROOT = Path(__file__).resolve().parent / "resources"
REPO_ROOT = PACKAGED_ROOT if PACKAGED_ROOT.is_dir() else Path(__file__).resolve().parents[2]


class RunScope(StrEnum):
    MOCK = "mock"
    OFFLINE_REAL = "offline_real"
    AUTHORIZED_LIVE = "authorized_live"


class Concurrency(BaseModel):
    model_config = ConfigDict(frozen=True, populate_by_name=True)
    global_: int = Field(alias="global", ge=1, le=64)
    per_external_engine: int = Field(ge=1, le=8)
    cpu_pool: int = Field(ge=1, le=16)
    per_tenant: int | None = Field(default=None, ge=1, le=64)
    per_workspace: int | None = Field(default=None, ge=1, le=64)
    max_active_jobs_per_tenant: int = Field(default=100, ge=1, le=100_000)

    worker_limit: int | None = Field(default=None, ge=1, le=64)

    def worker_count(self) -> int:
        return min(self.global_, self.worker_limit or self.global_)

    def tenant_running_cap(self) -> int:
        """Smallest of platform and tenant limits."""
        return min(x for x in (self.worker_count(), self.per_tenant) if x is not None)

    def workspace_running_cap(self) -> int:
        return min(x for x in (self.tenant_running_cap(), self.per_workspace) if x is not None)


class Limits(BaseModel):
    model_config = ConfigDict(frozen=True)
    max_file_bytes: int = Field(gt=0)
    max_pages: int = Field(gt=0)
    max_pixels: int = Field(gt=0)
    max_document_pixels: int = Field(gt=0)
    max_render_seconds: float = Field(gt=0)


class StorageBudget(BaseModel):
    model_config = ConfigDict(frozen=True)
    var_budget_bytes: int = Field(gt=0)
    refuse_when_fs_used_ratio: float = Field(gt=0, le=1)


class Budgets(BaseModel):
    model_config = ConfigDict(frozen=True)
    default_job_cost_units: int = Field(gt=0)
    default_job_wall_seconds: int = Field(gt=0)
    context_tokens: int = Field(default=32_000, gt=0)  # per-call model input cap (FR-37.2)


class Profile(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    scope: RunScope
    engines: list[str]
    concurrency: Concurrency
    limits: Limits
    storage: StorageBudget
    budgets: Budgets
    egress: dict[str, str]
    auto_accept: bool = False
    requires_approval: str | None = None
    native_text: Literal["auto", "off"] = "auto"
    repair: Literal["auto", "off"] = "auto"


def load_profile(name: str, root: Path = REPO_ROOT) -> Profile:
    data: Any = yaml.safe_load((root / "configs" / "profiles" / f"{name}.yaml").read_text(encoding="utf-8"))
    return Profile.model_validate(data)


class Approval(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)
    id: str
    scope: str
    window: dict[str, datetime]
    budget: dict[str, float]
    kill_switch: str | None = None


def active_approval(approval_id: str, root: Path = REPO_ROOT, now: datetime | None = None) -> Approval | None:
    """Return the approval only if the file exists, is in window and its kill switch is absent."""
    path = root / "configs" / "approvals" / f"{approval_id}.yaml"
    if not path.exists():
        return None
    appr = Approval.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    now = now or datetime.now(UTC)
    start, end = appr.window.get("start"), appr.window.get("end")
    if start is None or end is None or not (start <= now <= end):
        return None
    if appr.kill_switch and (root / appr.kill_switch).exists():
        return None
    return appr


class DiskPressure(RuntimeError):
    pass


def check_disk_admission(var_dir: Path, budget: StorageBudget) -> None:
    """Refuse new work when the filesystem or the var budget is exhausted."""
    var_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(var_dir)
    if usage.used / usage.total >= budget.refuse_when_fs_used_ratio:
        raise DiskPressure("filesystem usage above admission threshold")
    used = 0
    for dirpath, _dirs, files in os.walk(var_dir):
        for f in files:
            try:
                used += (Path(dirpath) / f).stat().st_size
            except OSError:
                continue
        if used >= budget.var_budget_bytes:
            raise DiskPressure("var budget exhausted")
