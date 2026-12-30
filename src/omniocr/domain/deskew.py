"""Source is the upright render after any quarter turn. Coordinates are pixel edges."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omniocr.domain.geometry import rotate
from omniocr.domain.scan_recovery import MAX_PIXELS, RecoveryProbe

METHOD = "cv02-profile-v1"
MIN_ANGLE = 0.6
MAX_ANGLE = 12.0
MIN_GAIN = 1.3
MAX_RESIDUAL = 0.45

Row = tuple[float, float, float]
Matrix = tuple[Row, Row, Row]


class DeskewProbe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    method: Literal["cv02-profile-v1"] = "cv02-profile-v1"
    recovery: RecoveryProbe | None = None
    grids: int = Field(default=0, ge=0, le=20)
    width: int = Field(gt=0, le=25_000_000)
    height: int = Field(gt=0, le=25_000_000)
    reason: Literal["corrected", "straight", "weak", "sparse", "limit", "residual", "text_layer", "alpha"]
    estimate: float | None = Field(default=None, ge=-16, le=16)
    gain: float | None = Field(default=None, ge=0)
    residual: float | None = Field(default=None, ge=-16, le=16)
    angle_ccw: float = Field(default=0, ge=-MAX_ANGLE, le=MAX_ANGLE)
    source_to_render: Matrix | None = None
    render_to_source: Matrix | None = None

    @field_validator("source_to_render", "render_to_source", mode="before")
    @classmethod
    def _matrix(cls, value: object) -> object:
        # JSON persists tuples as lists. Keep the shape immutable on strict trace reads.
        if isinstance(value, list):
            return tuple(tuple(row) if isinstance(row, list) else row for row in value)
        return value

    @model_validator(mode="after")
    def consistent(self) -> "DeskewProbe":
        if self.width * self.height > 25_000_000:
            raise ValueError("invalid deskew source extent")
        if self.recovery and self.recovery.applied and (self.grids or self.reason in ("alpha", "text_layer")):
            raise ValueError("incompatible scan variant")
        if self.recovery:
            if self.recovery.reason.startswith("aligned_") and not self.angle_ccw:
                raise ValueError("aligned motion requires deskew")
            region = self.recovery.contrast
            if region and (region.x + region.width > self.width or region.y + region.height > self.height):
                raise ValueError("seal correction exceeds source extent")
            if self.recovery.red_pixels > self.width * self.height:
                raise ValueError("stamp exceeds source extent")
        if self.reason != "corrected":
            if self.grids or self.angle_ccw or self.source_to_render or self.render_to_source:
                raise ValueError("unexpected deskew transform")
            return self
        if (
            self.estimate != self.angle_ccw
            or abs(self.angle_ccw) < MIN_ANGLE
            or self.gain is None
            or self.gain < MIN_GAIN
            or self.residual is None
            or abs(self.residual) > MAX_RESIDUAL
        ):
            raise ValueError("weak skew evidence")
        transform = rotate(self.angle_ccw, (self.width, self.height))
        if (
            self.source_to_render != transform.matrix
            or self.render_to_source is None
            or not np.allclose(
                np.asarray(self.render_to_source) @ transform.as_array(), np.eye(3), rtol=0, atol=1e-8
            )
        ):
            raise ValueError("invalid inverse mapping")
        return self

    def size(self) -> tuple[int, int]:
        return (
            rotate(self.angle_ccw, (self.width, self.height)).dst_size
            if self.angle_ccw
            else (self.width, self.height)
        )


class DeskewReport(DeskewProbe):
    recovery_artifact_id: str | None = None
    ocr_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    original_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    original_artifact_id: str | None = None

    @model_validator(mode="after")
    def parent(self) -> "DeskewReport":
        if self.recovery_artifact_id:
            w, h = self.size()
            if (
                min(w, h) < 180
                or w * h > MAX_PIXELS
                or max(w, h) > 6400
                or self.ocr_sha256 == self.original_sha256
                or self.recovery_artifact_id == self.original_artifact_id
            ):
                raise ValueError("invalid recovery extent or unmodified input")
        if bool(self.recovery_artifact_id) != bool(self.recovery and self.recovery.applied):
            raise ValueError("missing scan recovery artifact")
        if bool(self.grids or self.recovery_artifact_id) != bool(self.ocr_sha256):
            raise ValueError("missing OCR variant")
        if bool(self.angle_ccw) != bool(self.original_artifact_id):
            raise ValueError("inconsistent deskew source")
        return self
