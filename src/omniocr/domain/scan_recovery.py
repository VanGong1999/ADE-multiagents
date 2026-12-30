"""Pinned, opt-in CPU scan experiment. Geometry is identical to the visible page render."""

from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

LEGACY = "scan-recovery-v1"
COMPOUND = "scan-recovery-v2"
CONTRAST = "scan-recovery-v3"
PARTIAL = "scan-recovery-v4"
METHOD = "scan-recovery-v5"
LINE_METHODS = (PARTIAL, METHOD)
METHODS = (LEGACY, COMPOUND, CONTRAST, *LINE_METHODS)
WORKER_OPS = {
    LEGACY: "recover",
    COMPOUND: "recover2",
    CONTRAST: "recover3",
    PARTIAL: "recover4",
    METHOD: "recover5",
}
MAX_RINGING = 0.035
MIN_SUPPORT = 0.32
MAX_PIXELS = 12_000_000


class SealContrast(BaseModel):
    """Bounds on the upright source, before deskew. This is not a text box."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0, le=6400)
    height: int = Field(gt=0, le=6400)
    changed: int = Field(gt=0, le=MAX_PIXELS)
    opacity: float = Field(gt=0, le=0.75)
    residual: float = Field(ge=0, le=5)


class RecoveryProbe(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)
    method: Literal[
        "scan-recovery-v1", "scan-recovery-v2", "scan-recovery-v3", "scan-recovery-v4", "scan-recovery-v5"
    ] = "scan-recovery-v1"
    reason: Literal[
        "red_stamp",
        "horizontal",
        "vertical",
        "aligned_horizontal",
        "aligned_vertical",
        "clear",
        "weak",
        "ringing",
        "color",
        "limit",
        "excluded",
    ]
    length: int | None = Field(default=None, ge=9, le=35)
    support: float | None = Field(default=None, ge=0, le=1)
    ringing: float | None = Field(default=None, ge=0, le=1)
    red_pixels: int = Field(default=0, ge=0, le=MAX_PIXELS)

    contrast: SealContrast | None = None
    partial_ink: bool = False

    @model_serializer(mode="wrap")
    def serialize(self, wrap: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # Preserve the byte representation of earlier observations during replay.
        fields: dict[str, Any] = wrap(self)
        if self.contrast is None:
            fields.pop("contrast", None)
        if not self.partial_ink:
            fields.pop("partial_ink", None)
        return fields

    @property
    def applied(self) -> bool:
        return self.reason in (
            "horizontal",
            "vertical",
            "red_stamp",
            "aligned_horizontal",
            "aligned_vertical",
        )

    @model_validator(mode="after")
    def consistent(self) -> "RecoveryProbe":
        if self.reason.startswith("aligned_") and self.method == LEGACY:
            raise ValueError("motion after deskew requires recovery v2")
        if self.reason in ("horizontal", "vertical", "aligned_horizontal", "aligned_vertical", "ringing"):
            if (
                not self.length
                or self.length % 2 == 0
                or self.support is None
                or self.support < MIN_SUPPORT
                or self.ringing is None
                or (self.ringing >= MAX_RINGING) != (self.reason == "ringing")
            ):
                raise ValueError("inconsistent motion evidence")
        elif any(v is not None for v in (self.length, self.support, self.ringing)):
            raise ValueError("unexpected motion statistics")
        combined = (
            self.method != LEGACY
            and (
                self.reason in ("horizontal", "vertical")
                or (self.method == METHOD and self.reason.startswith("aligned_"))
            )
            and self.red_pixels > 0
        )
        if not combined and bool(self.red_pixels) != (self.reason == "red_stamp"):
            raise ValueError("missing stamp support")
        if self.partial_ink and (self.method not in LINE_METHODS or not self.contrast):
            raise ValueError("partial ink requires post-inverse validation")
        if self.contrast and (
            self.method not in (CONTRAST, *LINE_METHODS)
            or not combined
            or self.contrast.changed > min(self.red_pixels, self.contrast.width * self.contrast.height)
        ):
            raise ValueError("invalid under-seal contrast evidence")
        return self
