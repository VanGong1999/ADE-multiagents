"""FR-24.1: independent absolute anchors through composed chains (crop/deskew/resize/pad/tile/mesh).

Naming under test: ``Variant.transform`` and ``TransformChain`` map source→variant (src→dst);
``Variant.nonlinear_map`` holds OpenCV sampling maps variant→source (dst→src).
"""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from omniocr.cv import fixtures as fx
from omniocr.cv import geometry_ops as geo
from omniocr.domain import geometry as g
from omniocr.domain.geometry import TransformChain


@pytest.fixture(scope="module")
def clean() -> tuple[np.ndarray, list[tuple[float, float]]]:
    return fx.with_anchors(fx.text_page(seed=5).image)


def _apply_h(m: np.ndarray, pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    arr = np.hstack([np.array(pts, float), np.ones((len(pts), 1))]) @ m.T
    return [(float(x / w), float(y / w)) for x, y, w in arr]


def test_crop_deskew_resize_pad_chain_backmaps_to_clean(clean) -> None:  # type: ignore[no-untyped-def]
    page, anchors = clean
    rot, m_rot = fx.rotate_bound(page, 4.0)
    deg = fx.borders(rot, 40)
    m_deg = np.array([[1, 0, 40], [0, 1, 40], [0, 0, 1]], float) @ m_rot  # clean → degraded

    v1 = geo.BorderCrop().apply(deg)
    assert v1.image is not None and v1.transform is not None
    v2 = geo.Deskew().apply(v1.image)
    assert v2.image is not None and v2.transform is not None
    h, w = v2.image.shape[:2]
    up = g.scale(1.5, 1.5, (w, h))
    big = cv2.resize(v2.image, up.dst_size, interpolation=cv2.INTER_CUBIC)
    pad = g.translate(20, 20, up.dst_size, (up.dst_size[0] + 40, up.dst_size[1] + 40))
    final = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(255, 255, 255))

    chain = TransformChain((v1.transform, v2.transform, up, pad))
    assert chain.original_size == (deg.shape[1], deg.shape[0])
    found = fx.find_squares(final, 1.5)
    assert len(found) == 4
    inv = chain.inverse(found)
    assert inv.points is not None and inv.reason is None
    back = _apply_h(np.linalg.inv(m_deg), inv.points)
    assert fx.match(back, anchors) <= 4.0
    # forward naming: clean anchors pushed through degradation then chain land on the found squares
    fwd = chain.forward(_apply_h(m_deg, anchors))
    assert fx.match(found, fwd) <= 4.5


def test_transform_is_src_to_dst_and_sampling_map_is_dst_to_src(clean) -> None:  # type: ignore[no-untyped-def]
    page, anchors = clean
    deg, _ = fx.rotate_bound(page, -5.0)
    v = geo.Deskew().apply(deg)
    assert v.transform is not None and v.image is not None
    src_sq = fx.find_squares(deg)
    dst_sq = fx.find_squares(v.image)
    assert fx.match(dst_sq, TransformChain((v.transform,)).forward(src_sq)) <= 2.0

    cdeg, _, _ = fx.curl(page, 16.0)
    dv = geo.Dewarp().apply(cdeg)
    assert dv.nonlinear_map is not None and dv.image is not None
    mx, my = dv.nonlinear_map
    dst = fx.find_squares(dv.image)
    sampled = [(float(mx[round(y), round(x)]), float(my[round(y), round(x)])) for x, y in dst]
    assert fx.match(fx.find_squares(cdeg), sampled) <= 2.5  # dst→src
    fwd = geo.mesh_forward(dv, fx.find_squares(cdeg))
    assert fwd is not None and fx.match(dst, fwd) <= 2.5  # src→dst


def test_tile_offsets_map_every_anchor_once_to_page() -> None:
    page, anchors = fx.anchor_page(600, 4400)
    mid = [(299.5, 2199.5)]  # pixel-centre convention, same as with_anchors
    cv2.rectangle(page, (288, 2188), (311, 2211), (0, 0, 0), -1)
    truth = anchors + mid
    v = geo.Tiling().apply(page)
    assert v.view == "layer" and v.layers
    tiles = v.annotations["tiles"]
    mapped: list[tuple[float, float]] = []
    for i, (x0, y0, x1, y1) in enumerate(tiles):
        t = g.crop(x0, y0, x1 - x0, y1 - y0, (600, 4400))
        found = fx.find_squares(v.layers[f"tile_{i}"])
        inv = TransformChain((t,)).inverse(found)
        assert inv.points is not None
        mapped += inv.points
    assert fx.match(mapped, truth) <= 0.5
    # overlap duplicates collapse onto the same page coordinate (dedupe key is page-space)
    for p in mapped:
        assert min(math.dist(p, q) for q in truth) <= 0.5


def test_mesh_then_affine_needs_staged_inverse(clean) -> None:  # type: ignore[no-untyped-def]
    page, anchors = clean
    amp = 18.0
    deg, _, _ = fx.curl(page, amp)
    dv = geo.Dewarp().apply(deg)
    assert dv.image is not None
    h, w = dv.image.shape[:2]
    up = g.scale(2.0, 2.0, (w, h))
    final = cv2.resize(dv.image, up.dst_size, interpolation=cv2.INTER_CUBIC)
    # whole chain is nonlinear → planar inverse refused, never silently approximated
    assert TransformChain((up,), nonlinear=True).inverse([(1.0, 1.0)]).points is None
    found = fx.find_squares(final, 2.0)
    planar = TransformChain((up,)).inverse(found).points
    assert planar is not None
    src = geo.mesh_inverse(dv, planar)
    assert src is not None
    clean_pts = [(x, y + amp * float(np.sin(np.pi * x / page.shape[1]))) for x, y in src]
    assert fx.match(clean_pts, anchors) <= 3.5


def test_mesh_inverse_refuses_points_outside_valid_domain(clean) -> None:  # type: ignore[no-untyped-def]
    page, _ = clean
    deg, _, _ = fx.curl(page, 18.0)
    dv = geo.Dewarp().apply(deg)
    assert dv.valid_mask is not None
    ys, xs = np.nonzero(~dv.valid_mask)
    if len(ys):
        assert geo.mesh_inverse(dv, [(float(xs[0]), float(ys[0]))]) is None


_STEP = st.one_of(
    st.tuples(st.just("rotate"), st.floats(-30, 30)),
    st.tuples(st.just("scale"), st.floats(0.5, 3.0)),
    st.tuples(st.just("crop"), st.floats(0.0, 0.2)),
    st.tuples(st.just("pad"), st.floats(0.0, 50.0)),
)


@settings(max_examples=150, deadline=None)
@given(steps=st.lists(_STEP, min_size=1, max_size=6), u=st.floats(0.05, 0.95), v=st.floats(0.05, 0.95))
def test_property_affine_chain_round_trips(steps, u, v) -> None:  # type: ignore[no-untyped-def]
    size = (800, 1000)
    chain = TransformChain()
    for kind, a in steps:
        if kind == "rotate":
            t = g.rotate(a, size)
        elif kind == "scale":
            t = g.scale(a, a, size)
        elif kind == "crop":
            dx, dy = int(size[0] * a / 2), int(size[1] * a / 2)
            t = g.crop(dx, dy, max(1, size[0] - 2 * dx), max(1, size[1] - 2 * dy), size)
        else:
            p = int(a)
            t = g.translate(p, p, size, (size[0] + 2 * p, size[1] + 2 * p))
        chain = chain.then(t)
        size = t.dst_size
    # a point strictly inside the original render survives forward→inverse unchanged
    p0 = (u * 800, v * 1000)
    fwd = chain.forward([p0])
    inv = chain.inverse(fwd)
    assert inv.points is not None
    assert math.dist(inv.points[0], p0) < 1e-6
    assert inv.clipped is False


def test_degenerate_chain_is_refused() -> None:
    collapsed = g.scale(1e-9, 1.0, (800, 1000))  # empty destination domain
    assert TransformChain((collapsed,)).inverse([(0.0, 0.0)]).reason == "degenerate_transform"
    rank1 = g.homography(
        np.array([[1.0, 2.0, 0.0], [2.0, 4.0, 0.0], [0.0, 0.0, 1.0]]), (800, 1000), (800, 1000)
    )
    assert TransformChain((rank1,)).inverse([(10.0, 10.0)]).reason == "degenerate_transform"
