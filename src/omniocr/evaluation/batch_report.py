"""Read the per-file critical-field receipts produced by batch_parse_eval."""

import math
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Count = Annotated[int, Field(ge=0, le=2**53 - 1)]
Page = Annotated[int, Field(ge=1)]
Label = Annotated[str, Field(min_length=1, max_length=512)]


class Receipt(BaseModel):
    model_config = ConfigDict(strict=True)


class LineLocation(Receipt):
    status: Literal["matched", "low_overlap", "no_box", "unmapped", "occluded", "unannotated"]
    best_iou: Annotated[float, Field(ge=0, le=1)] | None

    @model_validator(mode="after")
    def check_overlap(self) -> Self:
        if self.best_iou is None:
            if self.status in {"matched", "low_overlap"}:
                raise ValueError("scored location requires an overlap")
        elif self.status != ("matched" if self.best_iou >= 0.5 else "low_overlap"):
            raise ValueError("location status disagrees with overlap")
        return self


class FieldReceipt(Receipt):
    location: LineLocation | None = None
    cited_granularities: list[Label] | None = None
    path: Label
    status: Literal["correct", "wrong", "missing", "inserted", "absent"]
    strict_match: bool
    evidence_refs: Count
    verified_refs: Count
    evidence_pages: list[Page]
    reasons: list[Label]


class RerunReceipt(Receipt):
    from_revision: Annotated[int, Field(ge=1)]
    to_revision: Annotated[int, Field(ge=1)]
    same_field_values: bool

    @model_validator(mode="after")
    def check_revision_order(self) -> Self:
        if self.to_revision <= self.from_revision:
            raise ValueError("rerun revision must follow original revision")
        return self


class OcrPage(Receipt):
    page: Page
    reference_chars: Count
    substitutions: Count
    deletions: Count
    insertions: Count


class FileReceipt(Receipt):
    ocr_pages: list[OcrPage] | None = None
    rerun: RerunReceipt | None = None
    sample: Label
    template: Label
    status: Label
    pages: Count
    source_digest_matched: bool
    critical_fields: list[FieldReceipt]

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if len({f.path for f in self.critical_fields}) != len(self.critical_fields):
            raise ValueError("duplicate field path")
        if self.ocr_pages is not None:
            pages = [p.page for p in self.ocr_pages]
            if len(set(pages)) != len(pages) or any(p > self.pages for p in pages):
                raise ValueError("invalid OCR page index")
            if any(p.substitutions + p.deletions > p.reference_chars for p in self.ocr_pages):
                raise ValueError("inconsistent OCR edit counts")
        for f in self.critical_fields:
            if f.verified_refs > f.evidence_refs or len(f.evidence_pages) > f.verified_refs:
                raise ValueError("inconsistent evidence counts")
            if any(p > self.pages for p in f.evidence_pages):
                raise ValueError("evidence page outside document")
        return self


class CriticalTotals(Receipt):
    evaluator: Literal["fields-4"]
    truth_fields: Count
    correct: Count
    strict_correct: Count
    documents: Count


class OcrTotals(Receipt):
    metric: Literal["strict_cer_codepoint_visible_gt"]
    errors: Count
    reference_chars: Count
    micro_cer: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None


class BatchReport(Receipt):
    ocr: OcrTotals | None = None
    dataset: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    scope: Label
    files: Annotated[list[FileReceipt], Field(min_length=1)]
    critical: CriticalTotals

    @model_validator(mode="after")
    def check_totals(self) -> Self:
        if self.ocr is not None:
            if any(doc.ocr_pages is None or len(doc.ocr_pages) != doc.pages for doc in self.files):
                raise ValueError("OCR totals require complete page receipts")
            pages = [p for doc in self.files for p in doc.ocr_pages or [] if p.reference_chars]
            chars = sum(p.reference_chars for p in pages)
            errors = sum(p.substitutions + p.deletions + p.insertions for p in pages)
            score = self.ocr.micro_cer
            if (
                chars != self.ocr.reference_chars
                or errors != self.ocr.errors
                or (not chars and score is not None)
                or (chars and (score is None or not math.isclose(score, errors / chars, rel_tol=1e-9)))
            ):
                raise ValueError("inconsistent OCR totals")
        fields = [f for doc in self.files for f in doc.critical_fields]
        if (
            len({doc.sample for doc in self.files}) != len(self.files)
            or self.critical.documents != len(self.files)
            or self.critical.truth_fields != sum(f.status in {"correct", "missing", "wrong"} for f in fields)
            or self.critical.correct != sum(f.status == "correct" for f in fields)
            or self.critical.strict_correct != sum(f.strict_match for f in fields)
        ):
            raise ValueError("batch counts disagree with per-file outcomes")
        return self
