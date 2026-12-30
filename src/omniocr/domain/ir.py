"""Document IR v2.0: the single source of truth for exports, extraction and relations."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omniocr.domain.deskew import DeskewReport
from omniocr.domain.geometry import Point, validate_polygon
from omniocr.domain.orientation import OrientationReport
from omniocr.domain.states import PageOutcome, QualityDisposition

IR_VERSION: Literal["2.0"] = "2.0"

Granularity = Literal["page", "block", "line", "word", "character", "cell"]
Localization = Literal["native", "aligned", "estimated", "unavailable"]
AtomKind = Literal[
    "block",
    "line",
    "word",
    "character",
    "table",
    "cell",
    "figure",
    "caption",
    "formula",
    "checkbox",
    "stamp",
    "signature",
    "list",
]

ALLOWED_PARENTS: dict[str, set[str | None]] = {
    "block": {None},
    "table": {"block", None},
    "figure": {"block", None},
    "caption": {"block", "figure", "table", None},
    "formula": {"block", None},
    "checkbox": {"block", "line", None},
    "stamp": {"block", None},
    "signature": {"block", None},
    "list": {"block", None},
    "cell": {"table"},
    "line": {"block", "cell", "list", "caption"},
    "word": {"line"},
    "character": {"word", "line"},
}

KIND_GRANULARITY: dict[str, Granularity] = {
    "line": "line",
    "word": "word",
    "character": "character",
    "cell": "cell",
}


class NativeScore(BaseModel):
    """A score exactly as the engine reported it; never rescaled into a probability."""

    model_config = ConfigDict(frozen=True)
    engine_id: str
    name: str
    value: float
    scale: str


class Candidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    candidate_id: str
    engine_id: str
    engine_version: str | None
    attempt_id: str
    page_index: int = Field(ge=0)
    granularity: Granularity
    text: str
    polygon: list[Point] | None
    localization: Localization
    native_scores: list[NativeScore] = Field(default_factory=list)
    ranking_score: float | None = None
    p_correct: float | None = None
    calibration_id: str | None = None
    raw_artifact_id: str | None = None
    # New words may carry a provider parent even when another engine supplied the displayed line.
    parent_candidate_id: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _score_semantics(self) -> Candidate:
        if self.p_correct is not None and self.calibration_id is None:
            raise ValueError("p_correct requires a calibration_id")
        if self.p_correct is not None and not 0.0 <= self.p_correct <= 1.0:
            raise ValueError("p_correct must be within [0,1]")
        if self.polygon is None and self.localization != "unavailable":
            raise ValueError("missing polygon must be localization=unavailable")
        if self.polygon is not None:
            validate_polygon(self.polygon)
        return self


class Atom(BaseModel):
    model_config = ConfigDict(frozen=True)

    atom_id: str
    parent_id: str | None
    page_index: int = Field(ge=0)
    kind: AtomKind
    reading_order: int = Field(ge=0)
    text: str = ""
    text_span: tuple[int, int] | None = None
    polygon: list[Point] | None = None
    localization: Localization = "unavailable"
    granularity: Granularity
    candidate_ids: list[str] = Field(default_factory=list)
    disposition: QualityDisposition = QualityDisposition.NEEDS_REVIEW
    error_bound_px: float | None = None
    attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)

    @property
    def is_text_unit(self) -> bool:
        """A line or an observed paragraph, never a synthesized container."""
        return self.kind == "line" or (self.kind == "block" and self.attributes.get("text_unit") is True)

    @field_validator("text_span")
    @classmethod
    def _span(cls, v: tuple[int, int] | None) -> tuple[int, int] | None:
        if v is not None and not 0 <= v[0] <= v[1]:
            raise ValueError("text_span must be a half-open [start,end) with 0<=start<=end")
        return v

    @model_validator(mode="after")
    def _geometry(self) -> Atom:
        if self.polygon is None and self.localization != "unavailable":
            raise ValueError("atom without polygon must be localization=unavailable")
        if self.polygon is not None:
            validate_polygon(self.polygon)
        return self


class PageIR(BaseModel):
    model_config = ConfigDict(frozen=True)

    page_index: int = Field(ge=0)
    width_px: int | None
    height_px: int | None
    render_dpi: int | None
    render_artifact_id: str | None
    render_sha256: str | None
    applied_turn: Literal[0, 90, 180, 270] = 0
    orientation: OrientationReport | None = None
    deskew: DeskewReport | None = None
    pdf_points: tuple[float, float] | None = None
    outcome: PageOutcome
    failure_reason: str | None = None
    atoms: list[Atom] = Field(default_factory=list)
    printed_label: str | None = None
    page_class: Literal["native", "scanned", "hybrid", "unknown"] | None = None
    content_class: Literal["blank", "sparse", "content"] | None = None
    page_to_px: (
        tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]] | None
    ) = None

    @property
    def page_number(self) -> int:
        return self.page_index + 1


class DocumentRevision(BaseModel):
    model_config = ConfigDict(frozen=True)

    ir_version: Literal["2.0"] = IR_VERSION
    document_id: str
    revision: int = Field(ge=1)
    parent_revision: int | None = None
    source_sha256: str
    text_stream_id: str
    text: str
    pages: list[PageIR]
    candidates: list[Candidate] = Field(default_factory=list)
    produced_by_job: str | None = None

    @model_validator(mode="after")
    def _structure(self) -> DocumentRevision:
        errors = validate_structure(self)
        if errors:
            raise ValueError("; ".join(errors[:10]))
        return self

    def atom_index(self) -> dict[str, Atom]:
        return {a.atom_id: a for p in self.pages for a in p.atoms}


def validate_structure(rev: DocumentRevision) -> list[str]:
    errors: list[str] = []
    atoms: dict[str, Atom] = {}
    seen_pages: set[int] = set()
    for page in rev.pages:
        if page.page_index in seen_pages:
            errors.append(f"duplicate page {page.page_index}")
        seen_pages.add(page.page_index)
        for a in page.atoms:
            if a.atom_id in atoms:
                errors.append(f"duplicate atom id {a.atom_id}")
            if a.page_index != page.page_index:
                errors.append(f"{a.atom_id}: page_index mismatch")
            atoms[a.atom_id] = a
    cand_ids = {c.candidate_id: c for c in rev.candidates}
    if len(cand_ids) != len(rev.candidates):
        errors.append("duplicate candidate id")
    for word in rev.candidates:
        if word.parent_candidate_id is None:
            continue
        line = cand_ids.get(word.parent_candidate_id)
        if (
            word.granularity != "word"
            or not word.raw_artifact_id
            or not word.attempt_id
            or line is None
            or line.granularity != "line"
            or (word.page_index, word.engine_id, word.attempt_id, word.raw_artifact_id)
            != (line.page_index, line.engine_id, line.attempt_id, line.raw_artifact_id)
        ):
            errors.append(f"{word.candidate_id}: invalid word source")
    n = len(rev.text)
    for a in atoms.values():
        parent = atoms.get(a.parent_id) if a.parent_id else None
        if a.parent_id is not None and parent is None:
            errors.append(f"{a.atom_id}: unknown parent {a.parent_id}")
            continue
        parent_kind = parent.kind if parent else None
        if parent_kind not in ALLOWED_PARENTS[a.kind]:
            errors.append(f"{a.atom_id}: {a.kind} cannot be child of {parent_kind}")
        if parent is not None and parent.page_index != a.page_index:
            errors.append(f"{a.atom_id}: parent on another page")
        expected = KIND_GRANULARITY.get(a.kind, "block")
        if a.granularity != expected:
            errors.append(f"{a.atom_id}: granularity {a.granularity} invalid for {a.kind}")
        if a.text_span is not None:
            s, e = a.text_span
            if e > n:
                errors.append(f"{a.atom_id}: span beyond text stream")
            elif rev.text[s:e] != a.text:
                errors.append(f"{a.atom_id}: span text mismatch")
        for cid in a.candidate_ids:
            if cid not in cand_ids:
                errors.append(f"{a.atom_id}: unknown candidate {cid}")
    return errors


def codepoint_to_utf16(text: str, index: int) -> int:
    """Convert a code point offset into a UTF-16 code unit offset (for browser UIs)."""
    if not 0 <= index <= len(text):
        raise ValueError("index out of range")
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text[:index])


def utf16_to_codepoint(text: str, units: int) -> int:
    acc = 0
    for i, ch in enumerate(text):
        if acc == units:
            return i
        acc += 2 if ord(ch) > 0xFFFF else 1
        if acc > units:
            raise ValueError("offset splits a surrogate pair")
    if acc == units:
        return len(text)
    raise ValueError("index out of range")
