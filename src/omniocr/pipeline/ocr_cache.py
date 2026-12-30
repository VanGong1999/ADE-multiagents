"""Per-worker budget for reusable OCR results, separate from durable artifacts."""

from sys import getsizeof

from omniocr.engines.base import EngineResult
from omniocr.storage.cache import ScopedCache

OCR_CACHE_BYTES = 64 << 20


def result_bytes(result: EngineResult) -> int:
    """Estimate retained Python objects without serializing or copying page payloads.

    Charge shared strings/coordinates per occurrence. Fixed allowances cover the
    cache key, mapping entry and Pydantic bookkeeping. This is not an RSS limit.
    """
    size = 1024 + getsizeof(result) + getsizeof(vars(result))
    size += sum(getsizeof(value) for value in vars(result).values())
    for obs in result.observations:
        size += getsizeof(obs) + getsizeof(vars(obs))
        size += sum(getsizeof(value) for value in vars(obs).values())
        for point in obs.polygon or ():
            size += getsizeof(point) + sum(map(getsizeof, point))
        for score in obs.native_scores:
            size += getsizeof(score) + sum(map(getsizeof, score))
        if obs.cell_position:
            size += sum(map(getsizeof, obs.cell_position))
    for region in result.visual_regions:
        size += 512 + getsizeof(region) + getsizeof(vars(region))
        size += sum(getsizeof(value) for value in vars(region).values())
        size += sum(map(getsizeof, region.box))
    return size


def new_ocr_cache() -> ScopedCache[EngineResult]:
    return ScopedCache(max_bytes=OCR_CACHE_BYTES, measure=result_bytes)
