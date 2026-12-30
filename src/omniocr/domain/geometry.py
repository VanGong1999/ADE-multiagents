"""Coordinate contract: original render pixels, origin top-left, x right, y down.

BBox is half-open [xmin, ymin, xmax, ymax). Transforms are homogeneous 3x3 matrices;
H_total = H_n @ ... @ H_1. Inversion is guarded by a condition-number bound; degenerate
or non-invertible chains return ``None`` with a reason instead of fabricating coordinates.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict, model_validator

Point = tuple[float, float]
MAX_CONDITION = 1e8


class BBox(BaseModel):
    model_config = ConfigDict(frozen=True)

    xmin: float
    ymin: float
    xmax: float
    ymax: float

    @model_validator(mode="after")
    def _ordered(self) -> BBox:
        if not all(math.isfinite(v) for v in (self.xmin, self.ymin, self.xmax, self.ymax)):
            raise ValueError("bbox coordinates must be finite")
        if self.xmax < self.xmin or self.ymax < self.ymin:
            raise ValueError("bbox must satisfy xmin<=xmax and ymin<=ymax")
        return self

    @property
    def area(self) -> float:
        return (self.xmax - self.xmin) * (self.ymax - self.ymin)

    def contains(self, x: float, y: float) -> bool:
        return self.xmin <= x < self.xmax and self.ymin <= y < self.ymax

    def iou(self, other: BBox) -> float:
        ix = max(0.0, min(self.xmax, other.xmax) - max(self.xmin, other.xmin))
        iy = max(0.0, min(self.ymax, other.ymax) - max(self.ymin, other.ymin))
        inter = ix * iy
        union = self.area + other.area - inter
        return inter / union if union > 0 else 0.0

    def as_polygon(self) -> list[Point]:
        return [
            (self.xmin, self.ymin),
            (self.xmax, self.ymin),
            (self.xmax, self.ymax),
            (self.xmin, self.ymax),
        ]


def polygon_bbox(poly: list[Point]) -> BBox:
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return BBox(xmin=min(xs), ymin=min(ys), xmax=max(xs), ymax=max(ys))


def validate_polygon(poly: list[Point]) -> None:
    if len(poly) < 3:
        raise ValueError("polygon needs at least 3 vertices")
    for x, y in poly:
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("polygon vertices must be finite")


@dataclass(frozen=True)
class Transform:
    """One step of a transform chain. ``matrix`` maps source coords to destination coords."""

    op: str
    matrix: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]
    src_size: tuple[int, int]
    dst_size: tuple[int, int]
    params: dict[str, float | int | str] = field(default_factory=dict)

    def as_array(self) -> NDArray[np.float64]:
        return np.array(self.matrix, dtype=np.float64)

    @staticmethod
    def from_array(
        op: str,
        m: NDArray[np.float64],
        src: tuple[int, int],
        dst: tuple[int, int],
        **params: float | int | str,
    ) -> Transform:
        rows = tuple(tuple(float(v) for v in row) for row in m.tolist())
        return Transform(op, rows, src, dst, dict(params))  # type: ignore[arg-type]


def translate(dx: float, dy: float, src: tuple[int, int], dst: tuple[int, int]) -> Transform:
    m = np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1]], dtype=np.float64)
    return Transform.from_array("translate", m, src, dst, dx=dx, dy=dy)


def scale(sx: float, sy: float, src: tuple[int, int]) -> Transform:
    dst = (round(src[0] * sx), round(src[1] * sy))
    m = np.array([[sx, 0, 0], [0, sy, 0], [0, 0, 1]], dtype=np.float64)
    return Transform.from_array("resize", m, src, dst, sx=sx, sy=sy)


def crop(x0: int, y0: int, w: int, h: int, src: tuple[int, int]) -> Transform:
    return Transform.from_array(
        "crop", np.array([[1, 0, -x0], [0, 1, -y0], [0, 0, 1]], dtype=np.float64), src, (w, h), x0=x0, y0=y0
    )


def rotate(angle_deg: float, src: tuple[int, int]) -> Transform:
    """Rotate around the image centre and re-centre into the expanded canvas (counter-clockwise)."""
    w, h = src
    a = math.radians(angle_deg)
    c, s = math.cos(a), math.sin(a)
    nw = abs(w * c) + abs(h * s)
    nh = abs(w * s) + abs(h * c)
    to_origin = np.array([[1, 0, -w / 2], [0, 1, -h / 2], [0, 0, 1]], dtype=np.float64)
    rot = np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]], dtype=np.float64)
    back = np.array([[1, 0, nw / 2], [0, 1, nh / 2], [0, 0, 1]], dtype=np.float64)
    return Transform.from_array(
        "rotate", back @ rot @ to_origin, src, (math.ceil(nw), math.ceil(nh)), angle_deg=angle_deg
    )


def homography(m: NDArray[np.float64], src: tuple[int, int], dst: tuple[int, int]) -> Transform:
    return Transform.from_array("homography", m, src, dst)


@dataclass(frozen=True)
class InverseResult:
    points: list[Point] | None
    reason: str | None = None
    clipped: bool = False


@dataclass(frozen=True)
class TransformChain:
    """Ordered list of transforms from the original render to a derived variant."""

    steps: tuple[Transform, ...] = ()
    nonlinear: bool = False

    def then(self, t: Transform) -> TransformChain:
        if self.steps and self.steps[-1].dst_size != t.src_size:
            raise ValueError("transform chain size mismatch")
        return TransformChain(self.steps + (t,), self.nonlinear)

    def total(self) -> NDArray[np.float64]:
        h = np.eye(3, dtype=np.float64)
        for t in self.steps:
            h = t.as_array() @ h
        return h

    @property
    def original_size(self) -> tuple[int, int] | None:
        return self.steps[0].src_size if self.steps else None

    def forward(self, pts: list[Point]) -> list[Point]:
        return _apply(self.total(), pts)

    def inverse(self, pts: list[Point]) -> InverseResult:
        """Map variant coordinates back to the original render; clip to the original domain."""
        if self.nonlinear:
            return InverseResult(None, "nonlinear_chain_requires_mesh_inverse")
        h = self.total()
        if not self._well_conditioned(h):
            return InverseResult(None, "degenerate_transform")
        inv = np.linalg.inv(h)
        out = _apply(inv, pts)
        if any(not (math.isfinite(x) and math.isfinite(y)) for x, y in out):
            return InverseResult(None, "projective_point_at_infinity")
        size = self.original_size
        clipped = False
        if size is not None:
            w, h_ = size
            clipped_pts = [(min(max(x, 0.0), float(w)), min(max(y, 0.0), float(h_))) for x, y in out]
            clipped = clipped_pts != out
            out = clipped_pts
        return InverseResult(out, None, clipped)

    def _well_conditioned(self, h: NDArray[np.float64]) -> bool:
        # Condition number on coordinates normalised to the unit square, so pixel-scale
        # translations do not masquerade as degeneracy.
        if not np.all(np.isfinite(h)):
            return False
        if not self.steps:
            return True
        if any(min(*t.src_size, *t.dst_size) <= 0 for t in self.steps):
            return False
        sw, sh = self.steps[0].src_size
        dw, dh = self.steps[-1].dst_size
        s_src = np.diag([max(sw, 1), max(sh, 1), 1.0])
        s_dst_inv = np.diag([1.0 / max(dw, 1), 1.0 / max(dh, 1), 1.0])
        cond = float(np.linalg.cond(s_dst_inv @ h @ s_src))
        return math.isfinite(cond) and cond <= MAX_CONDITION

    def to_json(self) -> list[dict[str, object]]:
        return [
            {
                "op": t.op,
                "matrix": [list(r) for r in t.matrix],
                "src_size": list(t.src_size),
                "dst_size": list(t.dst_size),
                "params": dict(t.params),
            }
            for t in self.steps
        ]


def _apply(m: NDArray[np.float64], pts: list[Point]) -> list[Point]:
    if not pts:
        return []
    arr = np.hstack([np.array(pts, dtype=np.float64), np.ones((len(pts), 1))])
    res = arr @ m.T
    w = res[:, 2:3]
    with np.errstate(divide="ignore", invalid="ignore"):
        xy = res[:, :2] / w
    xy[np.abs(w[:, 0]) < 1e-12] = np.inf
    return [(float(x), float(y)) for x, y in xy]
