"""Operator contract for non-destructive image restoration (FR-03, CV01–42).

Every operator is pure: ``apply`` never mutates its input and returns a new :class:`Variant` carrying the
parent hash, operator id/version/params/seed, the view type, quality before/after, an optional validity
mask and — for geometric operators — the forward IR transform (src→dst) used for back-projection. The
original page (V0) is never replaced; a variant that could not be produced safely is a *skip* with a
reason, never a fabricated image or score.
"""

from __future__ import annotations

import hashlib
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import cv2
import numpy as np
from numpy.typing import NDArray

if TYPE_CHECKING:
    from omniocr.domain.geometry import Transform

Image = NDArray[Any]
View = Literal["natural_color", "luma", "binary", "mask", "layer"]
Priority = Literal["P0", "P1", "P2"]

MAX_BYTES = 256 * 1024 * 1024
MAX_SIDE = 60_000
MIN_SIDE = 8


def sha(img: Image) -> str:
    h = hashlib.sha256()
    h.update(f"{img.dtype.str}|{img.shape}".encode())
    h.update(np.ascontiguousarray(img).tobytes())
    return h.hexdigest()


def u8(a: Any) -> NDArray[np.uint8]:
    """Narrow an OpenCV result (loosely typed by its stubs) to the uint8 array it must be."""
    out: NDArray[Any] = np.asarray(a)
    if out.dtype != np.uint8:
        raise TypeError(f"expected uint8, got {out.dtype}")
    return out


def luma(img: Image) -> NDArray[np.uint8]:
    """8-bit luminance working view; never called on the original buffer in place."""
    if img.dtype != np.uint8:
        raise ValueError("luma expects a uint8 working view (decode with omniocr.cv.decode first)")
    if img.ndim == 2:
        return img
    if img.shape[2] == 4:
        img = img[:, :, :3]
    return u8(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY))


def binary_ink(gray: NDArray[np.uint8]) -> NDArray[np.uint8]:
    """Otsu foreground as 0/1 bytes for connected components, contours and rule detection."""
    _, mask = cv2.threshold(gray, 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    return u8(mask)


def ink_mask(gray: NDArray[np.uint8]) -> NDArray[np.bool_]:
    """Foreground estimate for metrics only (Otsu on luminance, dark-on-light)."""
    return binary_ink(gray).view(np.bool_)


def contrast(gray: NDArray[np.uint8]) -> float:
    lo, hi = np.percentile(gray, [2, 98])
    return float(hi - lo)


@dataclass(frozen=True)
class Diagnosis:
    triggered: bool
    reason: str
    metrics: dict[str, float | None] = field(default_factory=dict)
    sample_size: int = 0


@dataclass(frozen=True)
class Variant:
    op_id: str
    op_version: str
    params: dict[str, Any]
    seed: int
    parent_sha256: str
    view: View
    image: Image | None
    transform: Transform | None = None
    nonlinear_map: tuple[NDArray[np.float32], NDArray[np.float32]] | None = None
    valid_mask: NDArray[np.bool_] | None = None
    quality_before: dict[str, float | None] = field(default_factory=dict)
    quality_after: dict[str, float | None] = field(default_factory=dict)
    warning: str | None = None
    skipped: str | None = None
    layers: dict[str, Image] = field(default_factory=dict)
    annotations: dict[str, Any] = field(default_factory=dict)

    @property
    def sha256(self) -> str | None:
        return sha(self.image) if self.image is not None else None

    def record(self) -> dict[str, Any]:
        """Metadata persisted with the variant (FR-36.1); pixels are stored as a separate artifact."""
        img = self.image
        return {
            "op": self.op_id,
            "version": self.op_version,
            "params": self.params,
            "seed": self.seed,
            "parent_sha256": self.parent_sha256,
            "sha256": self.sha256,
            "view": self.view,
            "dtype": str(img.dtype) if img is not None else None,
            "shape": list(img.shape) if img is not None else None,
            "transform": None
            if self.transform is None
            else {"op": self.transform.op, "matrix": [list(r) for r in self.transform.matrix]},
            "nonlinear": self.nonlinear_map is not None,
            "valid_fraction": float(self.valid_mask.mean()) if self.valid_mask is not None else None,
            "quality_before": self.quality_before,
            "quality_after": self.quality_after,
            "warning": self.warning,
            "skipped": self.skipped,
            "opencv": cv2.__version__,
        }


class SkipOp(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def preflight(img: Image, *, min_side: int = MIN_SIDE, need_texture: bool = True) -> None:
    """CV37/CV40 guards shared by every operator: bounded size/bytes, finite, non-degenerate input."""
    if img.ndim not in (2, 3) or (img.ndim == 3 and img.shape[2] not in (1, 3, 4)):
        raise SkipOp("unsupported_shape")
    h, w = img.shape[:2]
    if h < min_side or w < min_side:
        raise SkipOp("roi_too_small")
    if h > MAX_SIDE or w > MAX_SIDE or img.nbytes > MAX_BYTES:
        raise SkipOp("roi_exceeds_bounds")
    if img.dtype.kind == "f" and not np.isfinite(img).all():
        raise SkipOp("non_finite_pixels")
    if need_texture and img.size and float(np.ptp(img)) == 0.0:
        raise SkipOp("flat_roi")


class Operator(ABC):
    op_id: str = ""
    name: str = ""
    priority: Priority = "P0"
    version: str = "1"
    view: View = "natural_color"
    geometric: bool = False
    experimental: bool = False
    min_side: int = MIN_SIDE
    need_texture: bool = True

    @abstractmethod
    def diagnose(self, img: Image) -> Diagnosis: ...

    @abstractmethod
    def _apply(self, img: Image, params: dict[str, Any], seed: int) -> Variant: ...

    def defaults(self) -> dict[str, Any]:
        return {}

    def apply(self, img: Image, params: dict[str, Any] | None = None, seed: int = 0) -> Variant:
        if self.experimental:
            raise PermissionError(f"{self.op_id} is an experimental, disabled-by-contract operator")
        p = {**self.defaults(), **(params or {})}
        parent = sha(img)
        before = img.copy()
        try:
            preflight(img, min_side=self.min_side, need_texture=self.need_texture)
            v = self._apply(img, p, seed)
        except SkipOp as exc:
            v = self.skip(parent, p, seed, exc.reason)
        if not np.array_equal(before, img):
            raise AssertionError(f"{self.op_id} mutated its input")
        return v

    def make(self, parent: str, params: dict[str, Any], seed: int, image: Image | None, **kw: Any) -> Variant:
        return Variant(self.op_id, self.version, params, seed, parent, kw.pop("view", self.view), image, **kw)

    def skip(self, parent: str, params: dict[str, Any], seed: int, reason: str) -> Variant:
        return Variant(self.op_id, self.version, params, seed, parent, self.view, None, skipped=reason)


def plan_tiles(w: int, h: int, tile: int, overlap: float) -> list[tuple[int, int, int, int]]:
    step = max(1, int(tile * (1 - overlap)))
    out = []
    ys = list(range(0, max(1, h - tile), step)) + [max(0, h - tile)]
    xs = list(range(0, max(1, w - tile), step)) + [max(0, w - tile)]
    for y in sorted(set(ys)):
        for x in sorted(set(xs)):
            out.append((x, y, min(w, x + tile), min(h, y + tile)))
    return out


def identity_transform(img: Image, op: str) -> Transform:
    from omniocr.domain.geometry import Transform

    h, w = img.shape[:2]
    return Transform.from_array(op, np.eye(3), (w, h), (w, h))


def odd(n: float) -> int:
    k = max(3, int(round(n)))
    return k if k % 2 else k + 1


def text_height(gray: NDArray[np.uint8]) -> float | None:
    """Median connected-component height of ink, a scale reference for kernel sizes (None if no ink)."""
    return mask_text_height(ink_mask(gray).astype(np.uint8))


def mask_text_height(m: NDArray[np.uint8]) -> float | None:
    return mask_measurements(m)[0]


def mask_measurements(
    m: NDArray[np.uint8], contour_width: int | None = None
) -> tuple[float | None, NDArray[np.uint8]]:
    """Measure all ink. Optionally reuse labels to prune narrow contour candidates on noisy pages."""
    n, labels, stats, centers = cv2.connectedComponentsWithStats(m, connectivity=8)
    del centers
    foreground = stats[1:]
    hs = foreground[foreground[:, cv2.CC_STAT_AREA] >= 4, cv2.CC_STAT_HEIGHT]
    height = None
    if hs.size:
        left, right = (hs.size - 1) // 2, hs.size // 2
        hs.partition((left, right))
        height = (int(hs[left]) + int(hs[right])) / 2
    # A contour (including a hole boundary) cannot be wider than its
    # 8-connected foreground component. Avoid an extra plane on clean pages.
    if contour_width is not None and n > 4096:
        keep = (stats[:, cv2.CC_STAT_WIDTH] >= contour_width).astype(np.uint8)
        keep[0] = 0
        return height, u8(keep[labels])
    return height, m


def angle_of(v: float) -> float:
    return math.degrees(v)
