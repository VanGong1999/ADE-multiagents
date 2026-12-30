"""Advisory CNY line readings require the same printed role and overlapping source ink."""

from __future__ import annotations

from typing import Any

from omniocr.engines.cny_glyphs import ROW, VERSION
from omniocr.extraction.cny import financial_amount
from omniocr.extraction.grounding import fold_brackets


def verified_reading(
    source: str, box: tuple[float, float, float, float], candidate: dict[str, Any]
) -> tuple[str, str] | None:
    if (
        candidate.get("engine_version") != VERSION
        or candidate.get("granularity") != "line"
        or not candidate.get("polygon")
    ):
        return None
    match = ROW.fullmatch(candidate["text"])
    original = fold_brackets("".join(source.split())).replace(":", "：")
    if not match or not original.startswith(match[1] + "："):
        return None
    computed = financial_amount(match[2])
    if computed is None:
        return None
    x, y, r, b = box
    xs, ys = zip(*candidate["polygon"], strict=True)
    w = max(0.0, min(r, max(xs)) - max(x, min(xs)))
    h = max(0.0, min(b, max(ys)) - max(y, min(ys)))
    union = (r - x) * (b - y) + (max(xs) - min(xs)) * (max(ys) - min(ys)) - w * h
    if union <= 0 or w * h / union < 0.72:
        return None
    return match[2], computed
