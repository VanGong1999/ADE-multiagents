"""FR-14.3: exact back-projection, domain clipping, degeneracy guards, mesh boundary sampling."""

from __future__ import annotations

import math

import numpy as np

from omniocr.domain import geometry as g
from omniocr.grounding.backproject import MeshStep, area, backproject

BOX = [(100.0, 100.0), (200.0, 100.0), (200.0, 140.0), (100.0, 140.0)]


def _fwd(m: np.ndarray, pts):  # type: ignore[no-untyped-def]
    arr = np.hstack([np.array(pts, float), np.ones((len(pts), 1))]) @ m.T
    return [(float(x / w), float(y / w)) for x, y, w in arr]


def test_affine_chain_roundtrip_exact() -> None:
    size = (800, 1000)
    steps = [g.rotate(7.0, size)]
    steps.append(g.scale(1.5, 1.5, steps[-1].dst_size))
    steps.append(
        g.translate(10, 10, steps[-1].dst_size, (steps[-1].dst_size[0] + 20, steps[-1].dst_size[1] + 20))
    )
    total = np.eye(3)
    for t in steps:
        total = t.as_array() @ total
    res = backproject(_fwd(total, BOX), steps)
    assert res.localization == "native" and res.polygon is not None and not res.clipped
    assert max(math.dist(a, b) for a, b in zip(res.polygon, BOX, strict=False)) < 1e-6


def test_homography_uses_homogeneous_division() -> None:
    h = np.array([[1.1, 0.05, 5], [0.02, 0.95, 3], [2e-4, 1e-4, 1.0]])
    t = g.homography(h, (800, 1000), (900, 1100))
    res = backproject(_fwd(h, BOX), [t])
    assert res.polygon is not None
    assert max(math.dist(a, b) for a, b in zip(res.polygon, BOX, strict=False)) < 1e-6


def test_near_degenerate_homography_returns_unavailable() -> None:
    h = np.array([[1.0, 0.0, 0.0], [0.0, 1e-10, 0.0], [0.0, 0.0, 1.0]])
    res = backproject(BOX, [g.homography(h, (800, 1000), (800, 1000))])
    assert res.polygon is None and res.localization == "unavailable" and res.reason == "degenerate_transform"


def test_point_beyond_horizon_returns_unavailable() -> None:
    h_inv = np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [-0.0099, 0.0, 1.0]])  # inverse w=0 near x≈101
    t = g.homography(np.linalg.inv(h_inv), (800, 1000), (800, 1000))
    poly = [(50.0, 10.0), (150.0, 10.0), (150.0, 50.0), (50.0, 50.0)]
    res = backproject(poly, [t])
    assert res.polygon is None and res.reason == "projective_point_at_infinity"


def test_clipping_to_valid_domain_not_clamping() -> None:
    t = g.translate(-50, 0, (100, 100), (100, 100))
    poly = [(20.0, 10.0), (80.0, 10.0), (80.0, 30.0), (20.0, 30.0)]  # maps to x∈[70,130] → half outside
    res = backproject(poly, [t])
    assert res.clipped and res.polygon is not None
    assert max(x for x, _ in res.polygon) == 100.0 and abs(area(res.polygon) - 30 * 20) < 1e-6
    gone = backproject([(-500.0, 0.0), (-400.0, 0.0), (-400.0, 10.0), (-500.0, 10.0)], [t])
    assert gone.polygon is None and gone.reason in ("outside_valid_domain", "mostly_outside_valid_domain")


def _curl_maps(w: int, h: int, amp: float):  # type: ignore[no-untyped-def]
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    return xs, (ys + amp * np.sin(np.pi * xs / w)).astype(np.float32)


def test_mesh_boundary_sampling_with_error_bound() -> None:
    w, h, amp = 400, 300, 12.0
    mx, my = _curl_maps(w, h, amp)
    step = MeshStep(mx, my, (w, h))
    res = backproject(BOX, [step])
    assert res.polygon is not None and res.error_bound_px is not None
    assert len(res.polygon) > 4  # boundary sampled, not just the 4 corners
    for x, y in res.polygon:  # every sampled vertex follows the true displacement
        assert (
            any(abs(y - (yy + amp * math.sin(math.pi * x / w))) < 0.6 for yy in (100.0, 140.0))
            or 100 < y < 160
        )


def test_mesh_error_above_bound_downgrades_to_estimated() -> None:
    w, h = 400, 300
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    my = (ys + 40 * np.sin(xs / 3.0)).astype(np.float32)  # high-frequency warp between samples
    res = backproject(
        [(100.0, 100.0), (300.0, 100.0), (300.0, 200.0), (100.0, 200.0)], [MeshStep(xs, my, (w, 400))]
    )
    assert res.polygon is None or res.localization == "estimated"


def test_folded_mesh_returns_unavailable() -> None:
    w, h = 300, 300
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    mx = xs.copy()
    mx[:, 150:] = 300 - xs[:, 150:]  # mirror fold: Jacobian changes sign
    res = backproject(
        [(120.0, 50.0), (200.0, 50.0), (200.0, 90.0), (120.0, 90.0)], [MeshStep(mx, ys, (w, h))]
    )
    assert res.polygon is None and res.reason == "folded_mesh"


def test_mesh_invalid_region_returns_unavailable() -> None:
    w, h = 300, 300
    mx, my = _curl_maps(w, h, 5.0)
    valid = np.ones((h, w), bool)
    valid[:20] = False
    res = backproject(
        [(50.0, 5.0), (90.0, 5.0), (90.0, 40.0), (50.0, 40.0)], [MeshStep(mx, my, (w, h), valid)]
    )
    assert res.polygon is None and res.reason == "outside_valid_domain"


def test_mixed_mesh_then_scale() -> None:
    w, h, amp = 400, 300, 10.0
    mx, my = _curl_maps(w, h, amp)
    up = g.scale(2.0, 2.0, (w, h))
    poly = [(2 * x, 2 * y) for x, y in BOX]
    res = backproject(poly, [MeshStep(mx, my, (w, h)), up])
    assert res.polygon is not None
    ys = [y for _, y in res.polygon]
    assert min(ys) >= 100 and max(ys) <= 140 + amp + 1


def test_unavailable_input_is_never_given_a_box() -> None:
    assert backproject(BOX, [], "unavailable").polygon is None
    assert backproject(BOX[:2], []).polygon is None
