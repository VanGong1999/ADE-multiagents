"""Closed payload shared by sandbox, stage ports and IR. Angles are clockwise corrections."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator


class OrientationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    method: Literal["cv01-numeric-v1"] = "cv01-numeric-v1"
    original_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    width: PositiveInt
    height: PositiveInt
    probe_width: PositiveInt
    probe_height: PositiveInt
    votes: tuple[NonNegativeInt, NonNegativeInt, NonNegativeInt, NonNegativeInt] = (0, 0, 0, 0)
    bands: NonNegativeInt = 0
    distinct_shapes: int = Field(default=0, ge=0, le=5)
    aligned: int = Field(default=0, ge=0, le=1200)
    reason: Literal["consensus", "insufficient", "conflict", "complex"]
    clockwise: Literal[0, 90, 180, 270] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "OrientationReport":
        if self.probe_width > min(1800, self.width) or self.probe_height > min(1800, self.height):
            raise ValueError("invalid orientation probe")
        if sum(self.votes) > self.aligned or max(self.bands, self.distinct_shapes) > max(self.votes):
            raise ValueError("orientation counts inconsistent")
        if (self.clockwise is not None) != (self.reason == "consensus"):
            raise ValueError("inconsistent orientation")
        if self.clockwise is not None:
            n = self.votes[self.clockwise // 90]
            other = sum(self.votes) - n
            if n < 7 or self.bands < 3 or self.distinct_shapes < 2 or other >= 4 or other * 5 > n:
                raise ValueError("insufficient orientation evidence")
        return self
