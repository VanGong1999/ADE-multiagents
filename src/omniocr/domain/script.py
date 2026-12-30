"""Bounded shape evidence for page language selection. No transcript or confidence score."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

METHOD = "latin-shapes-v1"
MAX_SHAPES = 2400


class ScriptReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    method: Literal["latin-shapes-v1"] = "latin-shapes-v1"
    components: int = Field(ge=0, le=MAX_SHAPES)
    wide: int = Field(ge=0, le=MAX_SHAPES)
    votes: int = Field(ge=0, le=MAX_SHAPES)
    distinct: int = Field(ge=0, le=52)
    bands: int = Field(ge=0, le=MAX_SHAPES)
    language: Literal["eng", "chi_sim"]
    reason: Literal["latin", "mixed", "insufficient", "complex"]

    @model_validator(mode="after")
    def consistent(self) -> "ScriptReport":
        if (
            self.components < max(self.wide, self.votes)
            or self.votes < max(self.distinct, self.bands)
            or (self.reason == "complex" and self.components)
        ):
            raise ValueError("invalid script counts")
        expected = decision(self.components, self.wide, self.votes, self.distinct, self.bands)
        if (self.reason != "complex" and self.reason != expected) or (self.reason == "latin") != (
            self.language == "eng"
        ):
            raise ValueError("inconsistent script decision")
        return self


def decision(
    n: int, wide: int, votes: int, distinct: int, bands: int
) -> Literal["latin", "mixed", "insufficient"]:
    if n < 45 or votes < 28 or distinct < 10 or bands < 4:
        return "insufficient"
    # Bold Latin print can contain wide letters. Relax the width veto only
    # when at least four out of five components independently match letters.
    wide_limit = 5 if 5 * votes >= 4 * n else 8
    if wide_limit * wide > n or votes * 3 < n:
        return "mixed"
    return "latin"


PageKey = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,5})$")]
Language = Literal["eng", "chi_sim", "chi_sim+eng"]


class LanguagePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    pages: dict[PageKey, Language | Literal["inherit"]] = Field(min_length=1, max_length=1000)


class LanguagePins(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    pages: dict[PageKey, Language] = Field(min_length=1, max_length=1000)


def local_cpu_engines(engines: object) -> bool:
    """Only the two local page readers may consume derived scan rasters."""
    return engines in (["E09"], ["E10"], ["E10", "E09"], ["E09", "E10"])
