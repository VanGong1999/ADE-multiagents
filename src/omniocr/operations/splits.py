"""Reviewed page boundaries over an immutable revision. Physical page IDs never change."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omniocr.domain.ir import DocumentRevision
from omniocr.operations.template_route import Label
from omniocr.schema.compiler import schema_digest
from omniocr.schema.templates import TEMPLATES

MAX_SEGMENTS = 64


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Segment(_Model):
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    template: Label | None


class SplitRequest(_Model):
    revision: int = Field(ge=1)
    revision_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    ranges: list[Segment] = Field(min_length=1, max_length=MAX_SEGMENTS)

    @model_validator(mode="after")
    def contiguous(self) -> SplitRequest:
        cursor = 0
        for part in self.ranges:
            if part.start != cursor or part.end <= part.start:
                raise ValueError("ranges must be contiguous from page zero")
            cursor = part.end
        if not any(part.template for part in self.ranges):
            raise ValueError("choose at least one template")
        return self

    def check_pages(self, pages: list[dict[str, Any]]) -> None:
        if self.ranges[-1].end != len(pages) or any(p["page_index"] != i for i, p in enumerate(pages)):
            raise ValueError("INCOMPLETE_SPLIT")
        for part in self.ranges:
            if part.template and any(p["outcome"] == "failed" for p in pages[part.start : part.end]):
                raise ValueError("FAILED_PAGE_IN_SPLIT")

    def schemas(self) -> dict[Label, str]:
        return {
            part.template: schema_digest(TEMPLATES[part.template]) for part in self.ranges if part.template
        }


class SplitPin(_Model):
    method: Literal["page-ranges-v1"] = "page-ranges-v1"
    request: SplitRequest
    digests: dict[Label, str]
    input_id: str
    input_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    def fingerprint(self) -> str:
        return schema_digest(self.model_dump(mode="json"))


class SegmentReport(Segment):
    index: int = Field(ge=0)
    digest: str | None
    fields: int = Field(ge=0)
    chunks: int = Field(ge=0)
    failures: int = Field(ge=0)


class SplitResult(_Model):
    method: Literal["page-ranges-v1"] = "page-ranges-v1"
    source_revision: int
    source_revision_sha256: str
    ranges: list[SegmentReport] = Field(min_length=1, max_length=MAX_SEGMENTS)

    def validate_against(self, pin: SplitPin, fields: list[dict[str, Any]]) -> None:
        if (
            self.source_revision != pin.request.revision
            or self.source_revision_sha256 != pin.request.revision_sha256
        ):
            raise ValueError("wrong source revision")
        offset = 0
        for i, (seg, report) in enumerate(zip(pin.request.ranges, self.ranges, strict=True)):
            if (
                report.index != i
                or (report.start, report.end, report.template) != (seg.start, seg.end, seg.template)
                or report.digest != (pin.digests[seg.template] if seg.template else None)
                or (not seg.template and report.fields)
            ):
                raise ValueError("wrong segment")
            segment_fields = fields[offset : offset + report.fields]
            paths = {f["path"] for f in segment_fields}
            for f in segment_fields:
                if f["name"] != f["path"] or not f["name"].startswith(f"records[{i}]."):
                    raise ValueError("incorrect field namespace")
                if not f["schema_path"].startswith(f"records[{i}]."):
                    raise ValueError("incorrect schema namespace")
                for source in ("derivation", "provenance"):
                    for dep in (f.get(source) or {}).get("inputs", []):
                        if dep not in paths or dep == f["path"]:
                            raise ValueError("invalid record dependency")
                refs = [
                    *f["evidence"],
                    *(a["citation"] for a in f.get("alternatives", []) if a.get("citation")),
                ]
                if words := f.get("cny_check"):
                    refs.append(words["citation"])
                    if marker := words.get("tax_marker"):
                        refs.append(marker["citation"])
                    if continuation := words.get("continuation"):
                        refs.append(continuation["citation"])
                    if header := words.get("header"):
                        refs.append(header["citation"])
                    if "ending_citation" in words:
                        refs.append(words["ending_citation"])
                if any(not seg.start <= ref["page_index"] < seg.end for ref in refs):
                    raise ValueError("cross-record evidence")
            offset += report.fields
        if offset != len(fields) or len({f["name"] for f in fields}) != len(fields):
            raise ValueError("incorrect field count")


def scope_pages(rev: DocumentRevision, start: int, end: int) -> DocumentRevision:
    """Keep absolute offsets while masking all text outside the selected interval."""
    pages = [p for p in rev.pages if start <= p.page_index < end]
    spans = sorted(a.text_span for p in pages for a in p.atoms if a.text_span)
    pieces: list[str] = []
    offset = 0
    for left, right in spans:
        if right <= offset:
            continue
        pieces.extend((" " * (left - offset), rev.text[max(left, offset) : right]))
        offset = right
    pieces.append(" " * (len(rev.text) - offset))
    return rev.model_copy(
        update={
            "pages": pages,
            "text": "".join(pieces),
            "candidates": [c for c in rev.candidates if start <= c.page_index < end],
        }
    )


def namespace_fields(fields: list[dict[str, Any]], index: int) -> None:
    prefix = f"records[{index}]."
    for f in fields:
        for key in ("name", "path", "schema_path"):
            f[key] = prefix + f[key]
        for attr in ("derivation", "provenance"):
            obj = f.get(attr)
            if obj and "inputs" in obj:
                obj["inputs"] = [prefix + p for p in obj["inputs"]]
