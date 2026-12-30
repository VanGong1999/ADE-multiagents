from __future__ import annotations

import math

import numpy as np
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from omniocr.domain.geometry import (
    BBox,
    TransformChain,
    crop,
    homography,
    rotate,
    scale,
    translate,
)

pytestmark = pytest.mark.property

sizes = st.tuples(st.integers(50, 3000), st.integers(50, 3000))


@st.composite
def chains(draw: st.DrawFn) -> TransformChain:
    size = draw(sizes)
    chain = TransformChain()
    for _ in range(draw(st.integers(1, 5))):
        cur = chain.steps[-1].dst_size if chain.steps else size
        kind = draw(st.sampled_from(["rot", "scale", "crop", "pad"]))
        if kind == "rot":
            t = rotate(draw(st.floats(-180, 180, allow_nan=False)), cur)
        elif kind == "scale":
            f = draw(st.floats(0.25, 4.0))
            t = scale(f, f, cur)
        elif kind == "crop":
            x0 = draw(st.integers(0, max(0, cur[0] // 4)))
            y0 = draw(st.integers(0, max(0, cur[1] // 4)))
            t = crop(x0, y0, max(1, cur[0] - x0), max(1, cur[1] - y0), cur)
        else:
            p = draw(st.integers(0, 64))
            t = translate(p, p, cur, (cur[0] + 2 * p, cur[1] + 2 * p))
        chain = chain.then(t)
    return chain


@settings(max_examples=300, deadline=None)
@given(chains(), st.floats(0, 1), st.floats(0, 1))
def test_roundtrip_within_one_pixel(chain: TransformChain, fx: float, fy: float) -> None:
    w, h = chain.original_size or (1, 1)
    p = (fx * (w - 1), fy * (h - 1))
    fwd = chain.forward([p])
    back = chain.inverse(fwd)
    if any(min(t.dst_size) <= 0 for t in chain.steps):
        # a step collapsed the canvas to zero pixels: nothing can be located, refusal is the contract
        assert back.points is None and back.reason == "degenerate_transform"
        return
    assert back.points is not None, back.reason
    (bx, by) = back.points[0]
    assert math.hypot(bx - p[0], by - p[1]) <= 1.0


def test_chain_collapsed_to_zero_pixels_is_refused() -> None:
    a = scale(0.5, 0.5, (4, 4))
    chain = TransformChain((a, scale(0.25, 0.25, a.dst_size)))
    assert chain.steps[-1].dst_size == (0, 0)
    res = chain.inverse(chain.forward([(0.0, 0.0)]))
    assert res.points is None and res.reason == "degenerate_transform"


@settings(max_examples=100, deadline=None)
@given(st.floats(-1e3, 1e3), st.floats(-1e3, 1e3))
def test_degenerate_transform_returns_unavailable(a: float, b: float) -> None:
    m = np.array([[a, b, 0], [2 * a, 2 * b, 0], [0, 0, 1]], dtype=np.float64)
    res = TransformChain().then(homography(m, (100, 100), (100, 100))).inverse([(10.0, 10.0)])
    assert res.points is None and res.reason == "degenerate_transform"


def test_nonlinear_chain_refuses_global_inverse() -> None:
    chain = TransformChain((scale(2, 2, (10, 10)),), nonlinear=True)
    res = chain.inverse([(1.0, 1.0)])
    assert res.points is None and res.reason == "nonlinear_chain_requires_mesh_inverse"


def test_inverse_clips_out_of_domain_and_marks_clipped() -> None:
    chain = TransformChain().then(translate(10, 10, (100, 100), (120, 120)))
    res = chain.inverse([(0.0, 0.0), (130.0, 5.0)])
    assert res.points == [(0.0, 0.0), (100.0, 0.0)] and res.clipped


def test_bbox_half_open_and_invalid() -> None:
    b = BBox(xmin=0, ymin=0, xmax=10, ymax=10)
    assert b.contains(0, 0) and not b.contains(10, 5) and not b.contains(5, 10)
    with pytest.raises(ValueError):
        BBox(xmin=5, ymin=0, xmax=1, ymax=1)
    with pytest.raises(ValueError):
        BBox(xmin=float("nan"), ymin=0, xmax=1, ymax=1)


@given(st.floats(-1e4, 1e4), st.floats(-1e4, 1e4), st.floats(0, 1e3), st.floats(0, 1e3))
def test_bbox_iou_bounds(x: float, y: float, w: float, h: float) -> None:
    a = BBox(xmin=x, ymin=y, xmax=x + w, ymax=y + h)
    assume(a.area > 1e-6)
    assert math.isclose(a.iou(a), 1.0, rel_tol=1e-9)
    assert 0.0 <= a.iou(BBox(xmin=x + w / 2, ymin=y, xmax=x + w * 1.5, ymax=y + h)) <= 1.0
