"""External provider registry (FR-33.1). Entries stay disabled until a verified contract and approval."""

from __future__ import annotations

import hashlib
import ipaddress
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omniocr.egress.secrets import SecretRef, looks_secret

Transport = Literal["deepseek_chat", "deepseek_chat_vision", "deepseek_ocr", "deepseek_models"]


REQUIRED_WHEN_ENABLED = (
    "credential_ref",
    "allowed_origin",
    "contract_verified_at",
    "effective_model_identity",
    "approval_id",
    "kill_switch",
)


class RegistryError(ValueError):
    pass


class RateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    max_calls_per_window: int = Field(ge=0, default=0)
    max_images_per_request: int = Field(ge=0, le=4, default=1)
    max_image_bytes: int = Field(ge=0, le=4 * 1024 * 1024, default=4 * 1024 * 1024)
    max_request_bytes: int = Field(ge=0, le=16 * 1024 * 1024, default=6 * 1024 * 1024)
    timeout_s: float = Field(gt=0, le=120, default=60)


class ProviderEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider_id: str = Field(pattern=r"^[A-Z][A-Z0-9-]{1,31}$")
    transport_type: Transport
    credential_ref: str | None
    allowed_origin: str | None
    allowed_path_ids: dict[str, str] = Field(default_factory=dict)
    tenant_grants: list[str] = Field(default_factory=list)
    workspace_grants: list[str] = Field(default_factory=list)
    capability_versions: dict[str, str] = Field(default_factory=dict)
    effective_model_identity: str | None = None
    contract_verified_at: datetime | None = None
    approval_id: str | None = None
    approval_expiry: datetime | None = None
    rate_profile: RateProfile = Field(default_factory=RateProfile)
    kill_switch: str | None = None
    allowed_prompt_ids: list[str] = Field(default_factory=list)
    enabled: bool = False

    @field_validator("credential_ref")
    @classmethod
    def _ref(cls, v: str | None) -> str | None:
        if v is not None:
            SecretRef(v)
        return v

    @field_validator("allowed_origin")
    @classmethod
    def _origin(cls, v: str | None) -> str | None:
        if v is None:
            return v
        u = urlsplit(v)
        bare = u.path in ("", "/") and not (u.port or u.query or u.username or u.fragment)
        if u.scheme != "https" or not u.hostname or not bare:
            raise ValueError("allowed_origin must be a bare https origin")
        host = u.hostname
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError("allowed_origin must not be an IP literal")
        if host == "localhost" or host.endswith((".local", ".internal", ".lan", ".corp")) or "." not in host:
            raise ValueError("allowed_origin must be a public DNS name")
        return f"https://{host}"

    @field_validator("allowed_path_ids")
    @classmethod
    def _paths(cls, v: dict[str, str]) -> dict[str, str]:
        for pid, path in v.items():
            if not path.startswith("/") or "//" in path or ".." in path or "?" in path or "#" in path:
                raise ValueError(f"path {pid} must be an absolute path without query")
        return v

    @model_validator(mode="after")
    def _enabled_requires_contract(self) -> ProviderEntry:
        if self.enabled:
            missing = [k for k in REQUIRED_WHEN_ENABLED if getattr(self, k) is None]
            if missing or not self.allowed_path_ids or self.rate_profile.max_calls_per_window <= 0:
                raise ValueError(f"enabled provider lacks {missing or ['paths/rate limits']}")
        return self

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()


class ProviderRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    providers: list[ProviderEntry]

    def get(self, provider_id: str) -> ProviderEntry | None:
        return next((p for p in self.providers if p.provider_id == provider_id), None)


def load_providers(path: Path) -> ProviderRegistry:
    text = path.read_text(encoding="utf-8")
    if looks_secret(text):
        raise RegistryError("provider registry appears to contain a secret value; use credential_ref")
    data: Any = yaml.safe_load(text)
    reg = ProviderRegistry.model_validate(data)
    if len({p.provider_id for p in reg.providers}) != len(reg.providers):
        raise RegistryError("duplicate provider ids")
    return reg
