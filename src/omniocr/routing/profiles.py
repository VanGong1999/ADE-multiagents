"""Document-family profiles and per-page family selection (FR-36.2).

Selection uses typed page signals only. The signal schema has no filename, extension, vendor or
average-confidence field, so those cannot drive routing. Anything not positively identified falls
back to ``unknown`` with the reason recorded; each page (or region) is classified independently."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class FamilyProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    family: str
    preferred_capabilities: tuple[str, ...]
    cv_candidates: tuple[str, ...]  # operators that may be *tried* (still gated by registry/ablation)
    critical_checks: tuple[str, ...]
    fallback: str = "unknown"


PROFILES: dict[str, FamilyProfile] = {
    p.family: p
    for p in [
        FamilyProfile(
            family="born_digital",
            preferred_capabilities=("native_text",),
            cv_candidates=(),
            critical_checks=("glyph_mapping", "reading_order"),
        ),
        FamilyProfile(
            family="hybrid_pdf",
            preferred_capabilities=("native_text", "line_boxes"),
            cv_candidates=(),
            critical_checks=("duplicate_layers", "hidden_text_conflict"),
        ),
        FamilyProfile(
            family="scanned_policy",
            preferred_capabilities=("layout", "line_boxes"),
            cv_candidates=("CV02", "CV05"),
            critical_checks=("clause_numbers", "page_labels"),
        ),
        FamilyProfile(
            family="certificate_seal",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV17", "CV18"),
            critical_checks=("names", "issuer", "seal_preserved"),
        ),
        FamilyProfile(
            family="receipt_invoice",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV05", "CV22", "CV23"),
            critical_checks=("decimals", "tax", "currency"),
        ),
        FamilyProfile(
            family="statement_table",
            preferred_capabilities=("table", "layout"),
            cv_candidates=("CV24", "CV25"),
            critical_checks=("row_ownership", "continuation"),
        ),
        FamilyProfile(
            family="mobile_photo",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV03", "CV04", "CV08"),
            critical_checks=("framing", "glare"),
        ),
        FamilyProfile(
            family="archive_vertical",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV04", "CV20", "CV27"),
            critical_checks=("variant_glyphs", "page_labels"),
        ),
        FamilyProfile(
            family="form_marks",
            preferred_capabilities=("line_boxes", "layout"),
            cv_candidates=("CV42",),
            critical_checks=("control_state", "label_binding"),
        ),
        FamilyProfile(
            family="paper_formula",
            preferred_capabilities=("layout", "formula"),
            cv_candidates=("CV30",),
            critical_checks=("formula", "captions"),
        ),
        FamilyProfile(
            family="chart_screen_code",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV29",),
            critical_checks=("literal_whitespace", "no_inferred_values"),
        ),
        FamilyProfile(
            family="handwritten",
            preferred_capabilities=("handwriting",),
            cv_candidates=("CV28", "CV41"),
            critical_checks=("unresolved_edits",),
        ),
        FamilyProfile(
            family="mixed_language",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV27",),
            critical_checks=("script_preserved",),
        ),
        FamilyProfile(
            family="damaged_redacted",
            preferred_capabilities=("line_boxes",),
            cv_candidates=("CV31",),
            critical_checks=("unreadable_marked",),
        ),
        FamilyProfile(
            family="unknown",
            preferred_capabilities=(),
            cv_candidates=(),
            critical_checks=(),
        ),
    ]
}


class PageSignals(BaseModel):
    """Evidence-derived page signals. Deliberately no filename/extension/vendor/confidence fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page_class: Literal["native", "scanned", "hybrid", "unknown"] | None = None
    content_class: Literal["blank", "sparse", "content"] | None = None
    script: Literal["han", "latin", "mixed", "unknown"] | None = None
    vertical_text: bool | None = None
    table_grid: bool | None = None
    form_controls: bool | None = None
    handwriting: bool | None = None
    formula: bool | None = None
    seal_color: bool | None = None
    occlusion: bool | None = None
    glare: bool | None = None
    perspective: bool | None = None
    aspect_ratio: float | None = Field(default=None, gt=0)


def classify(sig: PageSignals) -> tuple[str, list[str]]:
    """First matching rule wins; reasons name the signals used. Unknown inputs stay unknown."""
    rules: list[tuple[str, bool, str]] = [
        ("born_digital", sig.page_class == "native", "page_class=native"),
        ("hybrid_pdf", sig.page_class == "hybrid", "page_class=hybrid"),
        ("damaged_redacted", bool(sig.occlusion), "occlusion"),
        ("handwritten", bool(sig.handwriting), "handwriting"),
        ("form_marks", bool(sig.form_controls), "form_controls"),
        ("statement_table", bool(sig.table_grid), "table_grid"),
        ("paper_formula", bool(sig.formula), "formula"),
        ("certificate_seal", bool(sig.seal_color), "seal_color"),
        ("archive_vertical", bool(sig.vertical_text), "vertical_text"),
        ("mobile_photo", bool(sig.perspective or sig.glare), "perspective_or_glare"),
        ("receipt_invoice", sig.aspect_ratio is not None and sig.aspect_ratio >= 2.5, "long_narrow_canvas"),
        ("mixed_language", sig.script == "mixed", "script=mixed"),
        ("scanned_policy", sig.page_class == "scanned" and sig.content_class == "content", "scanned_content"),
    ]
    for family, hit, why in rules:
        if hit:
            return family, [why]
    return "unknown", ["no_positive_signal"]
