"""FR-14.3: map a polygon from a derived variant back to the original render.

Steps are recorded src→dst (as produced by operators); back-projection walks them in reverse:
planar steps through the inverse homography (homogeneous division, condition guard), nonlinear
steps through their dst→src sampling map with boundary sampling and an interpolation-error estimate.
The result is clipped to the valid source domain; degenerate, folded or out-of-domain inputs return
``unavailable`` — never a fabricated box.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

from omniocr.domain.geometry import MAX_CONDITION, Point, Transform
from omniocr.domain.ir import Localization

EDGE_SAMPLES = 8
ESTIMATE_ABOVE_PX = 3.0
MIN_AREA_KEPT = 0.25


@dataclass(frozen=True)
class MeshStep:
    """Nonlinear step: ``map_x/map_y`` give, for each dst pixel, its source coordinate (dst→src)."""

    map_x: NDArray[np.float32]
    map_y: NDArray[np.float32]
    src_size: tuple[int, int]
    valid: NDArray[np.bool_] | None = None
    op: str = "remap"


Step = Transform | MeshStep


@dataclass(frozen=True)
class BackProjection:
    polygon: list[Point] | None
    localization: Localization
    reason: str | None = None
    clipped: bool = False
    error_bound_px: float | None = None
    notes: list[str] = field(default_factory=list)


def _planar_inverse(t: Transform, pts: list[Point]) -> tuple[list[Point] | None, str | None]:
    m = t.as_array()
    if not np.all(np.isfinite(m)) or min(*t.src_size, *t.dst_size) <= 0:
        return None, "degenerate_transform"
    sw, sh = t.src_size
    dw, dh = t.dst_size
    norm = np.diag([1.0 / dw, 1.0 / dh, 1.0]) @ m @ np.diag([float(sw), float(sh), 1.0])
    cond = float(np.linalg.cond(norm))
    if not math.isfinite(cond) or cond > MAX_CONDITION:
        return None, "degenerate_transform"
    inv = np.linalg.inv(m)
    arr = np.hstack([np.asarray(pts, float), np.ones((len(pts), 1))]) @ inv.T
    w = arr[:, 2]
    if np.any(np.abs(w) < 1e-9) or np.any(np.sign(w) != np.sign(w[0])):
        return None, "projective_point_at_infinity"
    xy = arr[:, :2] / w[:, None]
    return [(float(x), float(y)) for x, y in xy], None


def _densify(poly: list[Point], n: int) -> list[Point]:
    out: list[Point] = []
    for i, a in enumerate(poly):
        b = poly[(i + 1) % len(poly)]
        for k in range(n):
            t = k / n
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    return out


def _bilinear(m: NDArray[np.float32], x: float, y: float) -> float:
    h, w = m.shape
    x = min(max(x, 0.0), w - 1.0)
    y = min(max(y, 0.0), h - 1.0)
    x0, y0 = int(math.floor(x)), int(math.floor(y))
    x1, y1 = min(x0 + 1, w - 1), min(y0 + 1, h - 1)
    fx, fy = x - x0, y - y0
    top = m[y0, x0] * (1 - fx) + m[y0, x1] * fx
    bot = m[y1, x0] * (1 - fx) + m[y1, x1] * fx
    return float(top * (1 - fy) + bot * fy)


def _folded(step: MeshStep, box: tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = box
    mx = step.map_x[y0 : y1 + 1, x0 : x1 + 1].astype(np.float64)
    my = step.map_y[y0 : y1 + 1, x0 : x1 + 1].astype(np.float64)
    if mx.shape[0] < 2 or mx.shape[1] < 2:
        return False
    dxx, dxy = np.diff(mx, axis=1)[:-1, :], np.diff(mx, axis=0)[:, :-1]
    dyx, dyy = np.diff(my, axis=1)[:-1, :], np.diff(my, axis=0)[:, :-1]
    det = dxx * dyy - dxy * dyx
    return bool(np.any(det <= 1e-6))


def _mesh_inverse(step: MeshStep, poly: list[Point]) -> tuple[list[Point] | None, str | None, float]:
    h, w = step.map_x.shape
    dense = _densify(poly, EDGE_SAMPLES)
    if any(not (0 <= x <= w - 1 and 0 <= y <= h - 1) for x, y in dense):
        return None, "outside_mesh_domain", 0.0
    if step.valid is not None and any(not step.valid[round(y), round(x)] for x, y in dense):
        return None, "outside_valid_domain", 0.0
    xs, ys = [p[0] for p in dense], [p[1] for p in dense]
    box = (int(min(xs)), int(min(ys)), int(math.ceil(max(xs))), int(math.ceil(max(ys))))
    if _folded(step, box):
        return None, "folded_mesh", 0.0
    out = [(_bilinear(step.map_x, x, y), _bilinear(step.map_y, x, y)) for x, y in dense]
    # interpolation error: deviation of the mapped edge midpoint from the chord of mapped endpoints
    err = 0.0
    n = len(dense)
    for i in range(n):
        a, b = dense[i], dense[(i + 1) % n]
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        mm = (_bilinear(step.map_x, *mid), _bilinear(step.map_y, *mid))
        ma, mb = out[i], out[(i + 1) % n]
        err = max(err, math.dist(mm, ((ma[0] + mb[0]) / 2, (ma[1] + mb[1]) / 2)))
    return out, None, err


def _clip(poly: list[Point], w: float, h: float) -> list[Point]:
    """Sutherland–Hodgman clip against [0,w]×[0,h]."""

    def clip_edge(pts: list[Point], inside, cut) -> list[Point]:  # type: ignore[no-untyped-def]
        out: list[Point] = []
        for i, cur in enumerate(pts):
            prev = pts[i - 1]
            if inside(cur):
                if not inside(prev):
                    out.append(cut(prev, cur))
                out.append(cur)
            elif inside(prev):
                out.append(cut(prev, cur))
        return out

    def at_x(x: float):  # type: ignore[no-untyped-def]
        return lambda p, q: (x, p[1] + (q[1] - p[1]) * (x - p[0]) / (q[0] - p[0]))

    def at_y(y: float):  # type: ignore[no-untyped-def]
        return lambda p, q: (p[0] + (q[0] - p[0]) * (y - p[1]) / (q[1] - p[1]), y)

    pts = poly
    for inside, cut in (
        (lambda p: p[0] >= 0, at_x(0.0)),
        (lambda p: p[0] <= w, at_x(w)),
        (lambda p: p[1] >= 0, at_y(0.0)),
        (lambda p: p[1] <= h, at_y(h)),
    ):
        if not pts:
            break
        pts = clip_edge(pts, inside, cut)
    return pts


def area(poly: list[Point]) -> float:
    return (
        abs(
            sum(
                poly[i][0] * poly[(i + 1) % len(poly)][1] - poly[(i + 1) % len(poly)][0] * poly[i][1]
                for i in range(len(poly))
            )
        )
        / 2
    )


def backproject(
    poly: list[Point], steps: list[Step], localization: Localization = "native"
) -> BackProjection:
    """Map ``poly`` (variant coords after all ``steps``) back to the original render."""
    if len(poly) < 3 or localization == "unavailable":
        return BackProjection(None, "unavailable", "no_polygon")
    pts = list(poly)
    err = 0.0
    nonlinear = False
    for step in reversed(steps):
        if isinstance(step, MeshStep):
            nonlinear = True
            mapped, reason, e = _mesh_inverse(step, pts)
            if mapped is None:
                return BackProjection(None, "unavailable", reason)
            pts, err = mapped, err + e
        else:
            mapped, reason = _planar_inverse(step, pts)
            if mapped is None:
                return BackProjection(None, "unavailable", reason)
            if err:
                a = step.as_array()[:2, :2]
                err *= (
                    float(np.linalg.norm(np.linalg.inv(a), 2)) if abs(np.linalg.det(a)) > 1e-12 else math.inf
                )
            pts = mapped
    if not steps:
        return BackProjection(pts, localization)
    w, h = steps[0].src_size
    before = area(pts)
    clipped = _clip(pts, float(w), float(h))
    if len(clipped) < 3 or before <= 0:
        return BackProjection(None, "unavailable", "outside_valid_domain")
    kept = area(clipped) / before
    if kept < MIN_AREA_KEPT:
        return BackProjection(None, "unavailable", "mostly_outside_valid_domain")
    was_clipped = kept < 0.999
    loc: Localization = localization
    notes: list[str] = []
    if nonlinear and err > ESTIMATE_ABOVE_PX:
        loc, notes = "estimated", ["mesh_interpolation_error_exceeds_bound"]
    return BackProjection(clipped, loc, None, was_clipped, round(err, 3) if nonlinear else None, notes)
