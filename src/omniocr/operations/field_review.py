"""Explain agreement of normalized fields separately from their physical OCR sources."""

from typing import Any

from omniocr.domain.evidence import CitationIndex
from omniocr.domain.first_read import is_local_ocr_id
from omniocr.extraction.normalize import (
    clipped_currency_conflict,
    clipped_numeric_modifier,
    currency_conflict,
    split_currency,
)
from omniocr.operations.ocr_sources import FamilyPair, source_issue


def _source(index: CitationIndex, field: dict[str, Any]) -> tuple[int, str, str] | None:
    refs = field.get("evidence") or []
    if len(refs) != 1:
        return None
    ref = index.quote(refs[0], field.get("raw"))
    if not ref or not ref.candidate_id:
        return None
    candidate = index.candidates[ref.candidate_id]
    page = index.pages[ref.page_index]
    if (
        not is_local_ocr_id(candidate.engine_id)
        or candidate.text != index.atoms[ref.atom_id].text
        or not page.render_sha256
        or page.outcome != "ok"
    ):
        return None
    if field.get("unit") == "CNY" and field.get("type") in {"money", "number", "integer"}:
        atom = index.atoms[ref.atom_id]
        if not atom.text_span or not ref.text_span:
            return None
        start, end = (offset - atom.text_span[0] for offset in ref.text_span)
        if (
            atom.text[start:end] != field["raw"]
            or clipped_currency_conflict(atom.text, start, end, "CNY")
            or clipped_numeric_modifier(atom.text, start)
        ):
            return None
    return ref.page_index, page.render_sha256, candidate.engine_id


def review_pair(
    left: CitationIndex,
    right: CitationIndex,
    x: dict[str, Any],
    y: dict[str, Any],
    families: FamilyPair | None = None,
) -> str:
    if x.get("role") != y.get("role"):
        return "role"
    if x.get("type") != y.get("type") or x.get("unit") != y.get("unit"):
        return "unit"
    if x.get("type") == "money" or (x.get("type") in {"number", "integer"} and x.get("unit") == "CNY"):
        markers = [m for f in (x, y) for m in split_currency(f.get("raw") or "")[1]]
        if currency_conflict(markers, x.get("unit")):
            return "unit"
    a, b = _source(left, x), _source(right, y)
    if not a or not b or not left.doc.source_sha256 or left.doc.source_sha256 != right.doc.source_sha256:
        return "unknown"
    if a[0] != b[0]:
        return "page"
    if a[1] != b[1]:
        return "render"
    if a[2] == b[2]:
        return "engine"
    issue = source_issue(a[0], a[2], b[2], families)
    if issue:
        return "engine" if issue == "shared_family" else "unknown"
    return "dual"
