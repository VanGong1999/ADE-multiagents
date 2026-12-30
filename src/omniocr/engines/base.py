"""Engine provider protocol and typed results. Providers return raw observations only; they never
decide acceptance, never rescale scores and never fabricate coordinates."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omniocr.domain.geometry import Point


class EngineErrorCode(StrEnum):
    MEMORY_LIMIT = "ENGINE_MEMORY_LIMIT"
    TIMEOUT = "ENGINE_TIMEOUT"
    UNAVAILABLE = "ENGINE_UNAVAILABLE"
    MALFORMED = "ENGINE_MALFORMED_RESPONSE"
    TRUNCATED = "ENGINE_RESPONSE_TRUNCATED"
    CONFIG = "ENGINE_CONFIG_ERROR"
    RATE_LIMITED = "ENGINE_RATE_LIMITED"
    BUSINESS = "ENGINE_BUSINESS_ERROR"
    UNSUPPORTED = "ENGINE_CAPABILITY_UNSUPPORTED"
    DRIFT = "ENGINE_CONTRACT_DRIFT"
    CIRCUIT_OPEN = "ENGINE_CIRCUIT_OPEN"
    DISABLED = "ENGINE_DISABLED"


TRANSIENT = frozenset({EngineErrorCode.TIMEOUT, EngineErrorCode.UNAVAILABLE, EngineErrorCode.RATE_LIMITED})


class EngineError(RuntimeError):
    def __init__(self, code: EngineErrorCode, detail: str = "", retry_after_s: float | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.retry_after_s = retry_after_s

    @property
    def retryable(self) -> bool:
        return self.code in TRANSIENT


class Capability(StrEnum):
    RECOGNIZE_PAGE = "recognize_page"
    RECOGNIZE_REGIONS = "recognize_regions"
    PARSE_DOCUMENT = "parse_document"
    WARMUP = "warmup"


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider has actually been observed to support. Unknown is not supported."""

    engine_id: str
    operations: frozenset[Capability]
    granularities: frozenset[str]
    coordinate_space: str  # "render_px" | "normalized_1000" | "none"
    score_scales: frozenset[str]
    languages: frozenset[str] = frozenset()
    max_pixels: int | None = None
    contract: str = "UNVERIFIED"
    unlocated: frozenset[str] = frozenset()
    structured_tables: bool = False

    def require(self, op: Capability) -> None:
        if op not in self.operations:
            raise EngineError(EngineErrorCode.UNSUPPORTED, f"{self.engine_id} does not support {op}")


class HealthState(StrEnum):
    CONFIGURED = "configured"
    READY = "ready"
    DEGRADED = "degraded"
    OPEN = "open"
    DISABLED = "disabled"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class HealthReport:
    engine_id: str
    state: HealthState
    detail: str = ""
    probe_cost: str = "free"  # "free" | "heavy": a heavy probe is never sent just to check health


@dataclass(frozen=True)
class PageInput:
    image_path: Path
    width_px: int
    height_px: int
    dpi: int | None
    page_index: int
    source_sha256: str
    languages: str
    input_variant: str = "original"
    # A crop of the page: ``roi`` is its box in full-page render pixels, ``page_size`` the full page.
    # Results are in crop coordinates; the pipeline maps them back by the ROI offset.
    roi: tuple[int, int, int, int] | None = None
    page_size: tuple[int, int] | None = None
    # "line": the crop holds one text row; engines that segment pages may treat it as a single line
    layout: Literal["page", "line", "amount", "cny_words"] = "page"
    mixed_contract_spacing: bool = False


@dataclass(frozen=True)
class RawObservation:
    granularity: str
    text: str
    polygon: list[Point] | None
    native_scores: list[tuple[str, float, str]] = field(default_factory=list)
    parent_index: int | None = None
    cell_position: tuple[int, int, int, int] | None = None  # row, col, row span, col span


class VisualRegion(BaseModel):
    """Detected layout only. A stamp or figure box carries no identity or inferred reading."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    kind: Literal["figure", "stamp", "caption"]
    box: tuple[float, float, float, float]
    parent: int | None = Field(default=None, ge=0)
    text: str = Field(default="", max_length=2048)
    is_chart: bool = Field(default=False, strict=True)
    seal_ocr: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_region(self) -> VisualRegion:
        if self.is_chart and self.kind != "figure":
            raise ValueError("chart flag requires a figure region")
        if self.seal_ocr is not None and (self.kind != "stamp" or not self.seal_ocr.strip()):
            raise ValueError("seal reading requires a stamp region")
        x, y, right, bottom = self.box
        if not (0 <= x < right and 0 <= y < bottom):
            raise ValueError("invalid visual box")
        if self.kind == "caption":
            if self.parent is None or not self.text.strip():
                raise ValueError("caption requires a figure and text")
        elif self.text or self.parent is not None:
            raise ValueError("image metadata cannot identify a signer")
        return self


@dataclass(frozen=True)
class EngineResult:
    engine_id: str
    engine_version: str | None
    observations: list[RawObservation]
    raw_payload: bytes
    raw_media_type: str
    scope: str
    model: str | None = None
    backend: str | None = None
    lineage: str | None = None  # upstream model family; None = unknown, never an independent vote
    input_variant: str = "original"
    request_id: str | None = None
    elapsed_ms: float | None = None
    visual_regions: tuple[VisualRegion, ...] = ()


class EngineProvider(Protocol):
    engine_id: str

    def version(self) -> str | None: ...

    def capabilities(self) -> ProviderCapabilities: ...

    def health(self) -> HealthReport: ...

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult: ...
