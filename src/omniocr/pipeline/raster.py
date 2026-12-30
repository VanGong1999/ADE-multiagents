"""Reproducible OCR input identity at the provider boundary, independent of storage paths."""

from __future__ import annotations

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omniocr.engines.base import PageInput


class RasterInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal["ocr-input-v1"] = "ocr-input-v1"
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    size: int = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    page: int = Field(ge=0)
    source: str = Field(pattern="^[0-9a-f]{64}$")
    dpi: int | None
    languages: str
    variant: str
    layout: Literal["page", "line", "amount", "cny_words"]
    roi: tuple[int, int, int, int] | None
    page_size: tuple[int, int] | None
    mixed_spacing: bool

    @classmethod
    def describe(cls, page: PageInput, sha256: str, size: int) -> RasterInput:
        return cls(
            sha256=sha256,
            size=size,
            width=page.width_px,
            height=page.height_px,
            page=page.page_index,
            source=page.source_sha256,
            dpi=page.dpi,
            languages=page.languages,
            variant=page.input_variant,
            layout=page.layout,
            roi=page.roi,
            page_size=page.page_size,
            mixed_spacing=page.mixed_contract_spacing,
        )

    @classmethod
    def measure(cls, page: PageInput) -> RasterInput:
        with page.image_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            size = stream.seek(0, 2)
        return cls.describe(page, digest, size)

    def digest(self, request_fp: str) -> str:
        """Local provider input and pinned request. No claim about downstream HTTP encoding."""
        return hashlib.sha256(
            json.dumps([request_fp, self.model_dump(mode="json")], sort_keys=True).encode()
        ).hexdigest()
