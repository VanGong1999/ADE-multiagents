"""Per-page PDF classification (FR-02.2) from features extracted inside the sandbox worker.

native  – visible, decodable text covering the content; extract coordinates, do not OCR again.
scanned – no usable text layer, page dominated by raster images.
hybrid  – raster plus a text layer (often an invisible OCR layer) or partially untrusted text; OCR the
          image/untrusted regions and de-duplicate against the text layer by geometry and text.
unknown – nothing decidable (blank, vector-only drawings, or contradictory signals).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Literal

PageClass = Literal["native", "scanned", "hybrid", "unknown"]

GARBLED_MAX = 0.15
IMAGE_DOMINANT = 0.5


@dataclass(frozen=True)
class PageFeatures:
    chars: int
    visible_text_objects: int
    invisible_text_objects: int
    image_coverage: float
    garbled_ratio: float
    vector_paths: int = 0
    duplicate_text_layers: bool = False
    reading_order_anomaly: bool = False
    unknown_paint_objects: int = 0


@dataclass(frozen=True)
class Classification:
    page_class: PageClass
    text_layer_trust: Literal["trusted", "untrusted", "absent"]
    reasons: list[str] = field(default_factory=list)


def garbled_ratio(text: str) -> float:
    """Share of characters that indicate a broken Unicode mapping (replacement, private use, controls)."""
    chars = [c for c in text if not c.isspace()]
    if not chars:
        return 0.0
    bad = 0
    for c in chars:
        cat = unicodedata.category(c)
        if c == "\ufffd" or cat in ("Co", "Cn", "Cs") or (cat == "Cc"):
            bad += 1
    return bad / len(chars)


def invisible_scan(f: PageFeatures) -> bool:
    """Eligibility for recover5_hidden_v1, independent of native evidence trust."""
    return (
        f.chars > 0
        and f.invisible_text_objects > 0
        and f.visible_text_objects == 0
        and f.unknown_paint_objects == 0
        and f.vector_paths == 0
        and f.image_coverage >= IMAGE_DOMINANT
    )


def classify(f: PageFeatures) -> Classification:
    reasons: list[str] = []
    has_text = f.chars > 0
    visible = f.visible_text_objects > 0
    raster = f.image_coverage >= IMAGE_DOMINANT
    if f.garbled_ratio > GARBLED_MAX:
        reasons.append("garbled_unicode_mapping")
    if f.invisible_text_objects:
        reasons.append("invisible_text_layer")
    if f.unknown_paint_objects:
        reasons.append("unknown_text_paint")
    if f.duplicate_text_layers:
        reasons.append("duplicate_text_layer")
    if f.reading_order_anomaly:
        reasons.append("reading_order_anomaly")
    untrusted = bool(reasons)
    if not has_text:
        if raster:
            return Classification("scanned", "absent", ["raster_only"])
        if f.image_coverage > 0:
            return Classification("hybrid", "absent", ["partial_raster_no_text"])
        return Classification(
            "unknown", "absent", ["no_text_no_raster"] + (["vector_only"] if f.vector_paths else [])
        )
    if raster or f.invisible_text_objects:
        return Classification("hybrid", "untrusted", reasons or ["raster_with_text_layer"])
    if untrusted:
        return Classification("hybrid" if f.image_coverage > 0 else "unknown", "untrusted", reasons)
    if visible:
        if f.image_coverage > 0.05:
            return Classification("hybrid", "trusted", ["text_plus_images"])
        return Classification("native", "trusted", ["visible_text"])
    return Classification("unknown", "untrusted", ["text_without_visible_objects"])
