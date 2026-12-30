import pytest

from omniocr.engines.base import EngineResult, RawObservation, VisualRegion
from omniocr.pipeline.ocr_cache import new_ocr_cache, result_bytes
from omniocr.storage.cache import CacheKey, ScopedCache


def key(name, tenant="one"):
    return CacheKey(tenant, "w", "recognize", name, "options", "synthetic")


def test_eviction_uses_hits_and_releases_tenant_bytes():
    cache = ScopedCache(max_entries=3, max_bytes=10, measure=len)
    a, b, c, d = key("a"), key("b"), key("c", "two"), key("d")
    cache.put(a, b"123")
    cache.put(b, b"456")
    cache.put(c, b"789")
    assert cache.get(a) == b"123"
    cache.put(d, b"0123")
    assert cache.get(b) is None and cache.size_bytes == 10
    cache.put(d, b"5")
    assert cache.size_bytes == 7
    assert cache.invalidate_tenant("one") == 2 and cache.size_bytes == 3
    assert cache.get(c) == b"789"


def test_uncacheable_replacement_cannot_return_old_value_or_evict_neighbors():
    cache = ScopedCache(max_bytes=4, measure=len)
    cache.put(key("a"), b"12")
    cache.put(key("b"), b"34")
    cache.put(key("a"), b"12345")
    assert cache.get(key("a")) is None
    assert cache.size_bytes == 2 and cache.get(key("b")) == b"34"


def test_count_and_charge_are_independent():
    cache = ScopedCache(max_entries=1, max_bytes=10, measure=len)
    cache.put(key("a"), b"123")
    cache.put(key("b"), b"4")
    assert cache.get(key("a")) is None and cache.size_bytes == 1
    for args in (dict(max_bytes=1), dict(measure=len), dict(max_bytes=0, measure=len)):
        with pytest.raises(ValueError):
            ScopedCache(**args)


def test_ocr_charge_includes_structured_readings_and_payload():
    obs = RawObservation(
        "line", "读数" * 1024, [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0)], [("raw", 0.5, "native")]
    )
    region = VisualRegion(kind="caption", parent=0, text="x" * 1000, box=(0, 0, 10, 10))
    result = EngineResult(
        "E04", "test", [obs], b"x" * 8192, "application/json", "mock", visual_regions=(region,)
    )
    assert result_bytes(result) > 8192 + 4096 + 1000
    cache = new_ocr_cache()
    cache.put(key("a"), result)
    assert cache.size_bytes == result_bytes(result) and cache.get(key("a")) is result
