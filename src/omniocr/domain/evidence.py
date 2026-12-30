"""EvidenceRef and its resolver. Existence of a reference proves nothing until it resolves."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from omniocr.domain.geometry import Point, validate_polygon
from omniocr.domain.ir import Atom, DocumentRevision, Granularity, Localization


class EvidenceRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    document_id: str
    revision: int
    page_index: int
    atom_id: str
    source_sha256: str
    candidate_id: str | None
    artifact_id: str
    transform_chain_id: str | None
    text_span: tuple[int, int] | None
    text_stream_id: str | None
    polygon: list[Point] | None
    coordinate_space: Literal["original_render_px"] = "original_render_px"
    granularity: Granularity
    localization: Localization
    error_bound_px: float | None

    @model_validator(mode="after")
    def _consistent(self) -> EvidenceRef:
        if self.polygon is None and self.localization != "unavailable":
            raise ValueError("evidence without polygon must declare localization=unavailable")
        if self.polygon is not None:
            validate_polygon(self.polygon)
        if (self.text_span is None) != (self.text_stream_id is None):
            raise ValueError("text_span and text_stream_id go together")
        return self


@dataclass(frozen=True)
class Resolution:
    ok: bool
    reason: str | None
    text: str | None = None


def resolve_evidence(ref: EvidenceRef, rev: DocumentRevision, page_artifacts: dict[int, str]) -> Resolution:
    """Check the reference against the immutable revision it names.

    ``page_artifacts`` maps page index to the render artifact id of the same revision.
    Callers must load ``rev`` through a tenant-scoped repository; a reference to another tenant's
    document therefore never reaches this function with a matching revision.
    """
    return _resolve(ref, rev, page_artifacts, rev.atom_index().get(ref.atom_id))


def _resolve(
    ref: EvidenceRef, rev: DocumentRevision, page_artifacts: dict[int, str], atom: Atom | None
) -> Resolution:
    if ref.document_id != rev.document_id or ref.revision != rev.revision:
        return Resolution(False, "revision_mismatch")
    if ref.source_sha256 != rev.source_sha256:
        return Resolution(False, "source_hash_mismatch")
    if atom is None:
        return Resolution(False, "unknown_atom")
    if atom.page_index != ref.page_index:
        return Resolution(False, "page_mismatch")
    if page_artifacts.get(ref.page_index) != ref.artifact_id:
        return Resolution(False, "artifact_mismatch")
    if ref.granularity != atom.granularity:
        return Resolution(False, "granularity_mismatch")
    if _rank(ref.localization) > _rank(atom.localization):
        return Resolution(False, "localization_overclaimed")
    if ref.candidate_id is not None and ref.candidate_id not in atom.candidate_ids:
        return Resolution(False, "candidate_not_attached")
    if ref.text_span is not None:
        if ref.text_stream_id != rev.text_stream_id:
            return Resolution(False, "text_stream_mismatch")
        s, e = ref.text_span
        if not 0 <= s <= e <= len(rev.text):
            return Resolution(False, "span_out_of_range")
        if atom.text_span is None or not (atom.text_span[0] <= s and e <= atom.text_span[1]):
            return Resolution(False, "span_outside_atom")
        return Resolution(True, None, rev.text[s:e])
    return Resolution(True, None, atom.text)


def _rank(loc: Localization) -> int:
    return {"unavailable": 0, "estimated": 1, "aligned": 2, "native": 3}[loc]


class CitationIndex:
    """Check exact rendered quotes within one already scoped IR, without re-indexing per field."""

    def __init__(self, doc: DocumentRevision):
        self.doc = doc
        self.pages = {p.page_index: p for p in doc.pages}
        self.artifacts = {i: p.render_artifact_id for i, p in self.pages.items() if p.render_artifact_id}
        self.atoms = doc.atom_index()
        self.candidates = {c.candidate_id: c for c in doc.candidates}
        self.unique = len(self.candidates) == len(doc.candidates)

    def quote(self, item: dict[str, Any], raw: str | None) -> EvidenceRef | None:
        try:
            ref = EvidenceRef.model_validate(item)
        except ValueError:
            return None
        poly = ref.polygon
        if (
            not raw
            or not ref.text_span
            or not poly
            or ref.localization == "unavailable"
            or ref.transform_chain_id is not None
        ):
            return None
        atom = self.atoms.get(ref.atom_id)
        result = _resolve(ref, self.doc, self.artifacts, atom)
        if not result.ok or result.text != raw or atom is None or poly != atom.polygon:
            return None
        if ref.candidate_id is not None:
            c = self.candidates.get(ref.candidate_id)
            if not self.unique or not c or c.page_index != ref.page_index:
                return None
        page = self.pages[ref.page_index]
        if (
            not page.width_px
            or not page.height_px
            or any(not (-1 <= x <= page.width_px + 1 and -1 <= y <= page.height_px + 1) for x, y in poly)
        ):
            return None
        if not abs(sum(x * v - y * u for (x, y), (u, v) in zip(poly, poly[1:] + poly[:1], strict=True))):
            return None
        return ref
