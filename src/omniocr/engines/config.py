"""Versioned engine configuration snapshots, inflight limits and lineage deduplication (FR-01.3).

A job pins the snapshot that was current when it was planned; hot updates only affect new jobs.
Votes are counted per upstream lineage: a proxy (e.g. an aggregator forwarding to GLM) and the
direct engine with the same lineage are one vote; unknown lineage is never an independent vote."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator

_ENV = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
_REF = re.compile(r"[a-z][a-z0-9_.-]{1,63}")


class EngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    engine_id: str
    endpoint_allowlist: tuple[str, ...] = ()  # endpoint *refs*, never addresses
    capabilities: tuple[str, ...] = ()
    max_pixels: int = Field(default=25_000_000, gt=0)
    max_pages: int = Field(default=200, gt=0)
    max_inflight: int = Field(default=1, ge=1, le=8)
    deadline_s: float = Field(default=120.0, gt=0)
    queue_cap: int = Field(default=16, ge=1)
    model_fingerprint: str | None = None
    auth_secret_env: str | None = None
    lineage: str | None = None
    via: str | None = None  # proxy: forwards to the engine named here
    formats: tuple[str, ...] = ("png",)
    languages: tuple[str, ...] = ()
    coordinate_space: str = "render_px"

    @field_validator("auth_secret_env")
    @classmethod
    def _env_name(cls, v: str | None) -> str | None:
        if v is not None and not _ENV.fullmatch(v):
            raise ValueError("auth_secret_env must be an environment variable name")
        return v

    @field_validator("endpoint_allowlist")
    @classmethod
    def _refs(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        for r in v:
            if not _REF.fullmatch(r):
                raise ValueError(f"endpoint allowlist holds refs, not addresses: {r!r}")
        return v


class EngineConfigSet(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int = Field(ge=1)
    global_max_inflight: int = Field(default=2, ge=1, le=16)
    engines: tuple[EngineConfig, ...]

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()

    def get(self, engine_id: str) -> EngineConfig:
        for e in self.engines:
            if e.engine_id == engine_id:
                return e
        raise KeyError(engine_id)

    def lineage_of(self, engine_id: str, reported: str | None = None) -> str | None:
        """Upstream lineage: reported by the result if present, else follow ``via`` to the root."""
        if reported:
            return reported
        seen: set[str] = set()
        cur = engine_id
        while True:
            if cur in seen:
                return None
            seen.add(cur)
            try:
                cfg = self.get(cur)
            except KeyError:
                return None
            if cfg.via is None:
                return cfg.lineage
            cur = cfg.via


class ConfigStore:
    """Holds immutable snapshots; ``pin`` returns the current one for a new job."""

    def __init__(self, initial: EngineConfigSet) -> None:
        self._lock = threading.Lock()
        self._history: dict[int, EngineConfigSet] = {initial.version: initial}
        self._current = initial.version

    def pin(self) -> EngineConfigSet:
        with self._lock:
            return self._history[self._current]

    def get(self, version: int) -> EngineConfigSet:
        return self._history[version]

    def update(
        self, engines: Iterable[EngineConfig], global_max_inflight: int | None = None
    ) -> EngineConfigSet:
        with self._lock:
            cur = self._history[self._current]
            new = EngineConfigSet(
                version=cur.version + 1,
                global_max_inflight=global_max_inflight or cur.global_max_inflight,
                engines=tuple(engines),
            )
            self._history[new.version] = new
            self._current = new.version
            return new


@dataclass(frozen=True)
class Vote:
    engine_id: str
    lineage: str | None
    text: str


def independent_groups(votes: Iterable[Vote]) -> list[list[Vote]]:
    """Group votes by upstream lineage. Unknown lineage forms singleton groups flagged by lineage=None;
    callers must not treat those as independent confirmation."""
    groups: dict[str, list[Vote]] = {}
    unknown: list[list[Vote]] = []
    for v in votes:
        if v.lineage is None:
            unknown.append([v])
        else:
            groups.setdefault(v.lineage, []).append(v)
    return [groups[k] for k in sorted(groups)] + unknown


def independent_support(votes: Iterable[Vote], text: str) -> int:
    """Number of distinct known lineages that produced exactly ``text``."""
    return len({v.lineage for v in votes if v.lineage is not None and v.text == text})


class QueueFull(RuntimeError):
    pass


class InflightLimiter:
    """Non-blocking per-engine and global inflight caps with a bounded wait queue per engine."""

    def __init__(self, cfg: EngineConfigSet) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self._inflight: dict[str, int] = {}
        self._waiting: dict[str, int] = {}
        self._total = 0

    def try_acquire(self, engine_id: str) -> bool:
        e = self.cfg.get(engine_id)
        with self._lock:
            if (
                self._total >= self.cfg.global_max_inflight
                or self._inflight.get(engine_id, 0) >= e.max_inflight
            ):
                if self._waiting.get(engine_id, 0) >= e.queue_cap:
                    raise QueueFull(engine_id)
                self._waiting[engine_id] = self._waiting.get(engine_id, 0) + 1
                return False
            self._inflight[engine_id] = self._inflight.get(engine_id, 0) + 1
            self._total += 1
            return True

    def leave_queue(self, engine_id: str) -> None:
        with self._lock:
            self._waiting[engine_id] = max(0, self._waiting.get(engine_id, 0) - 1)

    def release(self, engine_id: str) -> None:
        with self._lock:
            if self._inflight.get(engine_id, 0) <= 0:
                raise RuntimeError(f"release without acquire: {engine_id}")
            self._inflight[engine_id] -= 1
            self._total -= 1

    def inflight(self, engine_id: str | None = None) -> int:
        with self._lock:
            return self._total if engine_id is None else self._inflight.get(engine_id, 0)
