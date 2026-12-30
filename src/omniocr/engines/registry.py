"""Engine capability registry: typed loading plus safety invariants."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field


class EngineStatus(StrEnum):
    CONFIGURED = "configured"
    UNVERIFIED = "unverified"
    DISABLED = "disabled"
    OBSERVED_LOCAL = "observed_local"
    VERIFIED = "verified"


class EngineKind(StrEnum):
    LOCAL_HTTP = "local_http"
    HTTP_EXTERNAL = "http_external"
    COLD_WEIGHTS = "cold_weights"
    LOCAL_CLI = "local_cli"
    FIXTURE = "fixture"


class EngineEntry(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    id: str
    name: str
    kind: EngineKind
    status: EngineStatus
    endpoint_ref: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    contract: str = "UNVERIFIED"
    approval_required: str | None = None

    @property
    def dispatchable(self) -> bool:
        if self.kind is EngineKind.LOCAL_HTTP:
            return self.status is EngineStatus.CONFIGURED
        if self.kind is EngineKind.FIXTURE:
            return self.status is EngineStatus.VERIFIED
        if self.kind is EngineKind.LOCAL_CLI:
            return self.status in (EngineStatus.OBSERVED_LOCAL, EngineStatus.VERIFIED)
        return self.status is EngineStatus.VERIFIED and self.endpoint_ref is not None


class DeepSeekEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    capability: str
    status: EngineStatus
    endpoint_ref: str | None = None
    approval_required: str | None = None


class Registry(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: int
    engines: list[EngineEntry]
    deepseek: list[DeepSeekEntry] = Field(default_factory=list)

    def get(self, engine_id: str) -> EngineEntry:
        for e in self.engines:
            if e.id == engine_id:
                return e
        raise KeyError(engine_id)


_ADDRESS = re.compile(r"(https?://|\b\d{1,3}(\.\d{1,3}){3}\b|:\d{2,5}\b|localhost)", re.IGNORECASE)
_LIVE_IDS = {"E01", "E02", "E03", "E04", "E05"}
_COLD_IDS = {"E06", "E07", "E08"}


class RegistryViolation(ValueError):
    pass


def validate_registry(raw_text: str, reg: Registry) -> None:
    if _ADDRESS.search(raw_text):
        raise RegistryViolation("registry must not contain addresses, hosts or ports")
    for e in reg.engines:
        if e.id in _LIVE_IDS and e.status is EngineStatus.VERIFIED and not e.endpoint_ref:
            raise RegistryViolation(f"{e.id}: verified without endpoint_ref")
        if e.id in _COLD_IDS and e.status is not EngineStatus.DISABLED:
            raise RegistryViolation(f"{e.id}: cold weights must stay disabled")
    for d in reg.deepseek:
        if d.status is not EngineStatus.DISABLED or d.endpoint_ref is not None:
            raise RegistryViolation(f"{d.id}: DeepSeek must stay disabled without an approval")


def load_registry(path: Path) -> Registry:
    text = path.read_text(encoding="utf-8")
    data: Any = yaml.safe_load(text)
    reg = Registry.model_validate(data)
    validate_registry(text, reg)
    return reg
