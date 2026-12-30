"""Explicit, server-owned local OCR registrations. No code loading or remote discovery."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omniocr.engines.base import (
    Capability,
    EngineError,
    EngineErrorCode,
    EngineResult,
    HealthReport,
    HealthState,
    PageInput,
    ProviderCapabilities,
    RawObservation,
)
from omniocr.engines.glm import read_chat_lines
from omniocr.engines.registry import EngineEntry, EngineKind, EngineStatus

PROMPTS = {
    "glm": "Text Recognition:",
    "hunyuan": "按阅读顺序逐行识别图片中的全部文字，保留页眉、页脚和数字，只输出原文。",
    "paddle": "OCR:",
    "custom": "Transcribe the visible text in reading order. Return only the original text.",
}
MAX_IMAGE = 12 * 1024 * 1024
MAX_REPLY = 4 * 1024 * 1024
# Serialize calls even when an audit selects two models sharing a local inference server.
_SLOT = threading.BoundedSemaphore(1)


class LocalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    alias: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    name: str = Field(min_length=1, max_length=60)
    model: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_./:+-]{0,119}$")
    port: int = Field(ge=1024, le=65535)
    preset: Literal["glm", "hunyuan", "paddle", "custom"] = "custom"
    prompt: str | None = Field(default=None, min_length=1, max_length=1024)
    version: str = Field(default="1", pattern=r"^[a-zA-Z0-9_.-]{1,40}$")
    token_env: str | None = Field(default=None, pattern=r"^OMNIOCR_OCR_[A-Z0-9_]{1,48}$")
    max_tokens: int = Field(default=4096, ge=64, le=16384)
    timeout_s: int = Field(default=90, ge=1, le=120)
    enabled: bool = True

    @field_validator("port")
    @classmethod
    def dedicated_port(cls, value: int) -> int:
        if value in {8000, 8022, 8014, 50101, 18008}:
            raise ValueError("use a dedicated local OCR port")
        return value

    @field_validator("name", "prompt")
    @classmethod
    def printable(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or not value.isprintable()):
            raise ValueError("expected nonblank printable text")
        return value

    @property
    def instruction(self) -> str:
        return self.prompt or PROMPTS[self.preset]

    @property
    def fingerprint(self) -> str:
        payload = json.dumps([self.model_dump(), self.instruction, "local-chat-v1"], sort_keys=True)
        return hashlib.sha256(payload.encode()).hexdigest()[:12]

    @property
    def engine_id(self) -> str:
        return f"X_{self.alias}_{self.fingerprint}"

    @property
    def lineage(self) -> str | None:
        # Two server aliases for the same preset do not constitute independent evidence.
        return {"glm": "glm-ocr", "hunyuan": "hunyuan-ocr", "paddle": "paddleocr-vl"}.get(self.preset)


class ModelFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    models: list[LocalModel] = Field(max_length=16)

    @model_validator(mode="after")
    def unique_registrations(self) -> Self:
        if len({m.alias for m in self.models}) != len(self.models) or len(
            {(m.port, m.model) for m in self.models}
        ) != len(self.models):
            raise ValueError("duplicate OCR registration")
        return self


def read_models(path: Path, *, include_disabled: bool = False) -> list[LocalModel]:
    try:
        with path.open("rb") as f:
            raw = f.read(65537)
        if len(raw) > 65536:
            raise ValueError
        rows = ModelFile.model_validate_json(raw).models
        return [m for m in rows if include_disabled or m.enabled]
    except (OSError, ValueError):
        raise ValueError(
            "Invalid local OCR configuration. Check fields, unique aliases and model endpoints."
        ) from None


class LocalChatOCR:
    remote = True

    def __init__(self, model: LocalModel) -> None:
        self.spec = model
        self.engine_id = model.engine_id

    def version(self) -> str:
        return self.spec.fingerprint

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE}),
            frozenset({"line"}),
            "none",
            frozenset(),
            max_pixels=25_000_000,
            contract="local-chat-v1",
            unlocated=frozenset({"line"}),
        )

    def entry(self) -> EngineEntry:
        return EngineEntry(
            id=self.engine_id,
            name=self.spec.name,
            kind=EngineKind.LOCAL_HTTP,
            status=EngineStatus.CONFIGURED
            if self.health().state == HealthState.CONFIGURED
            else EngineStatus.DISABLED,
            capabilities=["page_text"],
            contract=self.capabilities().contract,
        )

    def health(self) -> HealthReport:
        key = os.environ.get(self.spec.token_env, "") if self.spec.token_env else ""
        ok = not self.spec.token_env or bool(
            key and key.isascii() and key.isprintable() and key.strip() == key
        )
        return HealthReport(self.engine_id, HealthState.CONFIGURED if ok else HealthState.DISABLED)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if page.roi or page.layout != "page" or page.width_px * page.height_px > 25_000_000:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        deadline = time.monotonic() + min(timeout_s, self.spec.timeout_s)
        if not _SLOT.acquire(timeout=max(0, deadline - time.monotonic())):
            raise EngineError(EngineErrorCode.TIMEOUT)
        try:
            return self._read(page, deadline)
        finally:
            _SLOT.release()

    def _read(self, page: PageInput, deadline: float) -> EngineResult:
        spec = self.spec
        headers = {"Accept-Encoding": "identity"}
        if spec.token_env:
            key = os.environ.get(spec.token_env)
            if not key or self.health().state != HealthState.CONFIGURED:
                raise EngineError(EngineErrorCode.CONFIG)
            headers["Authorization"] = "Bearer " + key
        with page.image_path.open("rb") as f:
            png = f.read(MAX_IMAGE + 1)
        if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > MAX_IMAGE:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        image = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        body = {
            "model": spec.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": image}},
                        {"type": "text", "text": spec.instruction},
                    ],
                }
            ],
            "stream": False,
            "temperature": 0,
            "max_tokens": spec.max_tokens,
        }
        raw = self._post(body, headers, deadline)
        lines = read_chat_lines(raw, spec.model)
        return EngineResult(
            self.engine_id,
            self.version(),
            [RawObservation("line", line, None) for line in lines],
            raw,
            "application/json",
            "offline_real",
            model=spec.model,
            backend="local-chat-v1",
            lineage=spec.lineage,
            input_variant=page.input_variant,
        )

    def _post(self, body: dict[str, Any], headers: dict[str, str], deadline: float) -> bytes:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise EngineError(EngineErrorCode.TIMEOUT)
        url = f"http://127.0.0.1:{self.spec.port}/v1/chat/completions"
        try:
            with (
                httpx.Client(trust_env=False, follow_redirects=False, timeout=remaining) as client,
                client.stream("POST", url, json=body, headers=headers) as resp,
            ):
                if resp.status_code == 429:
                    raise EngineError(EngineErrorCode.RATE_LIMITED)
                if resp.status_code >= 500:
                    raise EngineError(EngineErrorCode.UNAVAILABLE)
                if resp.status_code != 200 or resp.headers.get("content-encoding", "identity") != "identity":
                    raise EngineError(EngineErrorCode.BUSINESS)
                raw = bytearray()
                for part in resp.iter_raw():
                    if time.monotonic() > deadline:
                        raise EngineError(EngineErrorCode.TIMEOUT)
                    if len(raw) + len(part) > MAX_REPLY:
                        raise EngineError(EngineErrorCode.TRUNCATED)
                    raw.extend(part)
                return bytes(raw)
        except httpx.TimeoutException:
            raise EngineError(EngineErrorCode.TIMEOUT) from None
        except httpx.HTTPError:
            raise EngineError(EngineErrorCode.UNAVAILABLE) from None
