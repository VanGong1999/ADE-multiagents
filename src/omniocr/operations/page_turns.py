"""Clockwise corrections relative to the displayed page, after PDF or EXIF rotation."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PageTurns(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    turns: dict[Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,5})$")], int] = Field(
        min_length=1, max_length=1000
    )

    @field_validator("turns")
    @classmethod
    def quarter_turns(cls, turns: dict[str, int]) -> dict[str, int]:
        if any(angle not in (90, 180, 270) for angle in turns.values()):
            raise ValueError("expected 90, 180 or 270 clockwise degrees")
        return turns

    def compose(self, previous: dict[str, int]) -> dict[str, int]:
        result = dict(previous)
        for index, angle in self.turns.items():
            total = (result.get(index, 0) + angle) % 360
            if total:
                result[index] = total
            else:
                result.pop(index, None)
        return result
