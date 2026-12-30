"""Cold-weight engine lifecycle: configuration contract only (FR-01.4, P2).

The runtime is out of scope for this release. Every operation that would start, stop or touch a
process raises ``DISABLED``; nothing here can allocate a GPU or reclaim a foreign process."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omniocr.engines.base import EngineError, EngineErrorCode


class ColdState(StrEnum):
    DISABLED = "disabled"
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    DRAINING = "draining"
    FAILED = "failed"


class ColdEngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_id: str
    admin_approval_ref: str | None = None
    model_license_ref: str | None = None
    resource_pool: str | None = None
    gpu_memory_mib: int | None = Field(default=None, gt=0)
    idle_ttl_s: int = Field(default=900, gt=0)
    start_backoff_s: int = Field(default=60, gt=0)
    owned_pid_file: str | None = None
    allow_shared_gpu_preemption: bool = False

    def model_post_init(self, _ctx: object) -> None:
        if self.allow_shared_gpu_preemption:
            raise ValueError("preempting a shared GPU is never allowed")


class ColdEngineManager:
    def __init__(self, cfg: ColdEngineConfig) -> None:
        self.cfg = cfg
        self.state = ColdState.DISABLED

    def _refuse(self, op: str) -> EngineError:
        return EngineError(EngineErrorCode.DISABLED, f"cold engine {self.cfg.engine_id}: {op} is disabled")

    def start(self) -> None:
        raise self._refuse("start")

    def stop(self) -> None:
        raise self._refuse("stop")

    def drain(self) -> None:
        raise self._refuse("drain")

    def reclaim_idle(self) -> None:
        raise self._refuse("reclaim_idle")
