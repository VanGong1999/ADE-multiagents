"""Approved sample registry for outbound verification (FR-33.2).

Eligibility is decided by content hash against an approved manifest, never by labels stored on artifacts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ApprovedSample(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_class: Literal["synthetic", "approved_public"]
    license: str
    manifest_id: str
    note: str | None = None


class SampleRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    approval_id: str | None = None
    samples: list[ApprovedSample] = Field(default_factory=list)

    def lookup(self, sha256: str) -> ApprovedSample | None:
        return next((s for s in self.samples if s.sha256 == sha256), None)


def load_samples(path: Path) -> SampleRegistry:
    if not path.exists():
        return SampleRegistry()
    data: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return SampleRegistry.model_validate(data)
