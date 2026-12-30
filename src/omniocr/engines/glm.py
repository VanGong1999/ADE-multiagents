"""GLM-OCR single-raster transcription. The observed response has no verified geometry or scores."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal

from omniocr.config import active_approval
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

MODEL = "glm-ocr"
CONTRACT = "glm-ocr/chat-single-raster-v1"
MAX_BYTES = 4 * 1024 * 1024


def request_body(png: bytes) -> dict[str, object]:
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > MAX_BYTES:
        raise EngineError(EngineErrorCode.UNSUPPORTED)
    return {
        "model": MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/png;base64," + base64.b64encode(png).decode("ascii")
                        },
                    },
                    {"type": "text", "text": "Text Recognition:"},
                ],
            }
        ],
        "max_tokens": 512,
        "temperature": 0,
        "stream": False,
    }


def parse_transcription(raw: bytes, *, scope: Literal["mock", "authorized_live"] = "mock") -> EngineResult:
    lines = read_chat_lines(raw, MODEL)
    return EngineResult(
        "E02",
        None,
        [RawObservation("line", row, None) for row in lines],
        raw,
        "application/json",
        scope,
        model=MODEL,
        backend=CONTRACT,
        lineage=MODEL,
    )


def read_chat_lines(raw: bytes, expected_model: str) -> list[str]:
    if len(raw) > MAX_BYTES:
        raise EngineError(EngineErrorCode.TRUNCATED)
    try:
        obj = json.loads(raw)
        if obj["model"] != expected_model or obj["object"] != "chat.completion":
            raise EngineError(EngineErrorCode.DRIFT)
        if not isinstance(obj["choices"], list) or len(obj["choices"]) != 1:
            raise ValueError
        choice = obj["choices"][0]
        if choice.get("finish_reason") == "length":
            raise EngineError(EngineErrorCode.TRUNCATED)
        msg = choice["message"]
        text = msg["content"]
        if (
            choice["finish_reason"] != "stop"
            or type(choice["index"]) is not int
            or choice["index"] != 0
            or msg["role"] != "assistant"
            or msg.get("tool_calls")
            or msg.get("function_call")
            or msg.get("refusal")
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 32768
            or any(ord(c) < 32 and c not in "\r\n\t" for c in text)
        ):
            raise ValueError
        text.encode("utf-8")
    except (KeyError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise EngineError(EngineErrorCode.MALFORMED, "invalid page transcription") from exc
    lines = [row for row in text.splitlines() if row.strip()]
    if not lines or len(lines) > 512:
        raise EngineError(EngineErrorCode.MALFORMED, "invalid line count")
    return lines


class GLMProvider:
    """Only a server-supplied, metered transport can send an approved one-page image."""

    engine_id = "E02"
    remote = True

    def __init__(
        self,
        submit: Callable[[dict[str, object], float], bytes],
        allowed: Mapping[str, str],
        active: Callable[[], bool],
        *,
        live: bool = False,
        approval_root: Path | None = None,
    ):
        self.submit = submit
        self.allowed = dict(allowed)
        self.live = live
        self._enabled = active
        self._root = approval_root

    def active(self) -> bool:
        if self.live:
            a = active_approval("A1", self._root) if self._root else active_approval("A1")
            if not (
                a
                and a.id == "A1"
                and a.scope == "existing_local_ocr_synthetic_only"
                and "E02" in getattr(a, "engines", [])
                and a.kill_switch
                and a.budget.get("max_concurrency") == 1
                and a.budget.get("max_cost_cny") == 0
                and "infer_single_synthetic_page" in getattr(a, "operations", [])
                and getattr(a, "synthetic_pairs", None) == self.allowed
            ):
                return False
        return self._enabled()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE}),
            frozenset({"line"}),
            "none",
            frozenset(),
            contract=CONTRACT,
            unlocated=frozenset({"line"}),
        )

    def version(self) -> None:
        return None

    def health(self) -> HealthReport:
        return HealthReport(self.engine_id, HealthState.CONFIGURED if self.active() else HealthState.DISABLED)

    def permits_input(self, index: int, source: str, raster: str) -> bool:
        return index == 0 and self.allowed.get(source) == raster and self.active()

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if (
            page.page_index != 0
            or page.roi
            or page.layout != "page"
            or not timeout_s > 0
            or page.source_sha256 not in self.allowed
            or not self.active()
        ):
            raise EngineError(EngineErrorCode.DISABLED)
        with page.image_path.open("rb") as f:
            png = f.read(MAX_BYTES + 1)
        if not self.permits_input(0, page.source_sha256, hashlib.sha256(png).hexdigest()):
            raise EngineError(EngineErrorCode.DISABLED)
        return parse_transcription(
            self.submit(request_body(png), min(timeout_s, 90)),
            scope="authorized_live" if self.live else "mock",
        )
