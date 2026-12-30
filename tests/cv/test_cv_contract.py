"""FR-03 operator contract across the whole CV register."""

from __future__ import annotations

import numpy as np
import pytest

from omniocr.cv import fixtures as fx
from omniocr.cv.base import MAX_SIDE, Operator, sha
from omniocr.cv.registry import REGISTRY, check, operator

PIXEL_OPS = [e.cv_id for e in REGISTRY.values() if e.operator is not None and e.role != "experimental"]


@pytest.fixture(scope="module")
def page() -> np.ndarray:
    return fx.stamp(fx.shadow(fx.text_page(seed=21).image, 0.4))


def test_register_complete_and_safe_defaults() -> None:
    check()
    assert sorted(REGISTRY) == [f"CV{i:02d}" for i in range(1, 43)]
    for e in REGISTRY.values():
        if e.role == "enhancement":
            assert e.enabled is False and e.ablation is None, e.cv_id
        assert e.tests.startswith("tests/cv/")


def test_experimental_operators_refuse() -> None:
    assert REGISTRY["CV32"].enabled is False and REGISTRY["CV32"].operator is None
    op = operator("CV13")
    with pytest.raises(PermissionError):
        op.apply(np.full((50, 50, 3), 128, np.uint8))


@pytest.mark.parametrize("cv_id", PIXEL_OPS)
def test_operator_is_pure_deterministic_and_recorded(cv_id: str, page: np.ndarray) -> None:
    op: Operator = operator(cv_id)
    v0 = page.copy()
    h0 = sha(page)
    a = op.apply(page, seed=5)
    b = op.apply(page, seed=5)
    assert np.array_equal(page, v0) and sha(page) == h0  # V0 untouched
    assert a.sha256 == b.sha256 and a.skipped == b.skipped and a.annotations.keys() == b.annotations.keys()
    rec = a.record()
    for k in (
        "op",
        "version",
        "params",
        "seed",
        "parent_sha256",
        "view",
        "dtype",
        "quality_before",
        "quality_after",
        "warning",
        "skipped",
        "opencv",
    ):
        assert k in rec
    assert rec["parent_sha256"] == h0 and rec["op"] == cv_id
    assert (a.image is None) == (rec["sha256"] is None)
    if a.image is not None and a.transform is not None:
        assert tuple(a.transform.dst_size) == (a.image.shape[1], a.image.shape[0])
        assert tuple(a.transform.src_size) == (page.shape[1], page.shape[0])
    if a.valid_mask is not None and a.image is not None:
        assert a.valid_mask.shape == a.image.shape[:2]


@pytest.mark.parametrize("cv_id", PIXEL_OPS)
@pytest.mark.parametrize(
    "roi",
    [
        np.zeros((1, 1, 3), np.uint8),
        np.zeros((3, 500, 3), np.uint8),
        np.full((64, 64, 3), 200, np.uint8),
        np.zeros((64, 64, 2), np.uint8),
    ],
    ids=["one_pixel", "sliver", "flat", "bad_channels"],
)
def test_invalid_roi_is_a_defined_skip(cv_id: str, roi: np.ndarray) -> None:
    v = operator(cv_id).apply(roi)
    if v.skipped is None:
        # Only content diagnostics may describe a flat page instead of skipping it.
        assert cv_id in {"CV23", "CV36"} and roi.shape[0] > 8
    else:
        assert v.image is None and isinstance(v.skipped, str)
    for q in (*v.quality_before.values(), *v.quality_after.values()):
        assert q is None or np.isfinite(q)


def test_bounds_refuse_oversized_canvas() -> None:
    long = np.broadcast_to(np.uint8(255), (8, MAX_SIDE + 1, 3))
    assert operator("CV05").apply(np.ascontiguousarray(long)).skipped in {
        "roi_exceeds_bounds",
        "roi_too_small",
    }


def test_long_canvas_tiles_respect_halo_and_order() -> None:
    long = np.full((300, 12000, 3), 255, np.uint8)
    v = operator("CV23").apply(long, {"tile": 1500, "overlap": 0.2})
    xs = [t[0] for t in v.annotations["tiles"]]
    assert xs == sorted(xs) and v.annotations["tiles"][-1][2] == 12000
    for a, b in zip(v.annotations["tiles"], v.annotations["tiles"][1:], strict=False):
        assert a[2] - b[0] >= 1500 * 0.2 - 1  # overlap ≥ halo
