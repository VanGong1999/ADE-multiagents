"""Provider response contract checks (FR-01.1). A response that violates the declared capabilities is
rejected as a whole; nothing is repaired, rescaled or guessed."""

from __future__ import annotations

import math

from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, PageInput, ProviderCapabilities

SLACK_PX = 2.0


def routing_capabilities(caps: ProviderCapabilities) -> frozenset[str]:
    """Flatten declared capabilities into the vocabulary routing profiles use."""
    out = {c.value for c in caps.operations}
    if caps.coordinate_space != "none":
        out |= {f"{g}_boxes" for g in caps.granularities - caps.unlocated}
    if caps.structured_tables:
        out.add("table")
    return frozenset(out)


def check_result(
    res: EngineResult, page: PageInput, caps: ProviderCapabilities, pinned_version: str | None = None
) -> list[str]:
    """Raise on contract violations; return non-fatal warnings (e.g. an empty result)."""
    if res.engine_id != caps.engine_id:
        raise EngineError(EngineErrorCode.MALFORMED, f"engine id {res.engine_id!r} != {caps.engine_id!r}")
    if pinned_version is not None and res.engine_version != pinned_version:
        raise EngineError(
            EngineErrorCode.DRIFT, f"version {res.engine_version!r} differs from pinned {pinned_version!r}"
        )
    warnings: list[str] = []
    n = len(res.observations)
    for i, o in enumerate(res.observations):
        if o.granularity not in caps.granularities:
            raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: undeclared granularity {o.granularity!r}")
        if o.parent_index is not None and not (0 <= o.parent_index < i):
            raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: parent must precede child")
        if o.cell_position is not None:
            if (
                not caps.structured_tables
                or o.granularity != "cell"
                or o.parent_index is None
                or res.observations[o.parent_index].granularity != "block"
            ):
                raise EngineError(EngineErrorCode.MALFORMED, "missing table parent")
            r, c, rs, cs = o.cell_position
            if min(r, c) < 0 or min(rs, cs) < 1 or r + rs > 512 or c + cs > 128:
                raise EngineError(EngineErrorCode.MALFORMED, "invalid cell span")
        if o.granularity in caps.unlocated and o.polygon is not None:
            raise EngineError(EngineErrorCode.MALFORMED, "undeclared geometry")
        for name, value, scale in o.native_scores:
            if scale not in caps.score_scales:
                raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: undeclared score scale {scale!r}")
            if not math.isfinite(value) or not _in_scale(value, scale):
                raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: score {name}={value} outside {scale}")
        if o.polygon is not None:
            if caps.coordinate_space != "render_px":
                raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: polygon from a no-geometry provider")
            if len(o.polygon) < 3:
                raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: polygon needs >= 3 vertices")
            for x, y in o.polygon:
                if not (math.isfinite(x) and math.isfinite(y)):
                    raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: non-finite vertex")
                if not (
                    -SLACK_PX <= x <= page.width_px + SLACK_PX and -SLACK_PX <= y <= page.height_px + SLACK_PX
                ):
                    raise EngineError(EngineErrorCode.MALFORMED, f"obs {i}: vertex outside the page")
    if len(res.visual_regions) > 512 or (res.visual_regions and (res.engine_id != "E01" or page.roi)):
        raise EngineError(EngineErrorCode.MALFORMED, "invalid visual scope")
    for i, v in enumerate(res.visual_regions):
        x, y, right, bottom = v.box
        if not (0 <= x < right <= page.width_px and 0 <= y < bottom <= page.height_px):
            raise EngineError(EngineErrorCode.MALFORMED, "invalid visual bounds")
        if v.kind == "caption":
            if v.parent is None or v.parent >= i or res.visual_regions[v.parent].kind != "figure":
                raise EngineError(EngineErrorCode.MALFORMED, "invalid visual parent")
        elif v.text or v.parent is not None:
            raise EngineError(EngineErrorCode.MALFORMED, "unexpected visual content")
    if n == 0:
        warnings.append("empty_result")
    if res.lineage is None:
        warnings.append("lineage_unknown")
    return warnings


def _in_scale(value: float, scale: str) -> bool:
    if scale.endswith("_0_1"):
        return 0.0 <= value <= 1.0
    if scale.endswith("_0_100"):
        return 0.0 <= value <= 100.0
    if scale.endswith("_logprob"):
        return value <= 0.0
    return True
