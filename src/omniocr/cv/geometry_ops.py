"""Geometric operators. Each emits the forward IR transform (variant→… src→dst) so evidence maps back.

Naming (FR-24.1): ``Variant.transform`` maps *source* coordinates to *variant* coordinates (src→dst,
used for IR projection); OpenCV warps sample dst→src internally, and ``nonlinear_map`` holds those
dst→src sampling maps for mesh operators.
"""

from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.base import (
    Diagnosis,
    Image,
    Operator,
    SkipOp,
    Variant,
    ink_mask,
    luma,
    text_height,
)
from omniocr.cv.base import (
    plan_tiles as plan_tiles,
)
from omniocr.domain import geometry as g


def _warp_affine(img: Image, t: g.Transform, border: int = 255) -> Image:
    m = t.as_array()[:2]
    bv = (border,) * (img.shape[2] if img.ndim == 3 else 1)
    return cv2.warpAffine(img, m, t.dst_size, flags=cv2.INTER_LINEAR, borderValue=bv)


def _valid_after(img: Image, t: g.Transform) -> np.ndarray:
    ones = np.full(img.shape[:2], 255, np.uint8)
    m = t.as_array()
    if t.op == "homography":
        out = cv2.warpPerspective(ones, m, t.dst_size, flags=cv2.INTER_NEAREST, borderValue=0)
    else:
        out = cv2.warpAffine(ones, m[:2], t.dst_size, flags=cv2.INTER_NEAREST, borderValue=0)
    return out > 0


def _small(gray: np.ndarray, side: int = 900) -> tuple[np.ndarray, float]:
    h, w = gray.shape
    f = min(1.0, side / max(h, w))
    if f < 1.0:
        gray = cv2.resize(gray, (int(w * f), int(h * f)), interpolation=cv2.INTER_AREA)
    return gray, f


def _profile_score(mask: np.ndarray, deg: float) -> float:
    h, w = mask.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    r = cv2.warpAffine(mask, m, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
    rows = r.sum(axis=1).astype(np.float64)
    return float(np.sum(np.diff(rows) ** 2))


# --------------------------------------------------------------------------------------------- CV01


class Orientation(Operator):
    """CV01: 0/90/180/270 page orientation from projection anisotropy and ascender/descender balance."""

    op_id, name, priority = "CV01", "orientation", "P0"
    MIN_INK = 400
    UPDOWN = 0.025

    def _estimate(self, gray: np.ndarray) -> tuple[list[int], float, float]:
        small, _ = _small(gray)
        m = ink_mask(small).astype(np.uint8)
        if int(m.sum()) < self.MIN_INK:
            return [0], 0.0, 0.0
        horiz = _profile_score(m, 0.0) + 1.0
        vert = _profile_score(np.ascontiguousarray(m.T), 0.0) + 1.0
        axis_conf = abs(math.log(horiz / vert))
        base = 0 if horiz >= vert else 90
        mm = m if base == 0 else np.ascontiguousarray(np.rot90(m, 1))
        updown = self._updown(mm)
        t = self.UPDOWN
        if base == 0:
            cands = [0] if updown > t else [180] if updown < -t else [0, 180]
        else:
            cands = [90] if updown > t else [270] if updown < -t else [90, 270]
        return cands, axis_conf, updown

    TALL_BAND = 2.5  # bands this many times the median line height are bars/figures, not text lines

    @classmethod
    def _updown(cls, m: np.ndarray) -> float:
        """Positive when ink mass sits below line middles (upright Latin lowercase), negative if inverted.
        Each text-line band votes by its height, not its ink mass, so one solid bar or figure cannot
        outvote the lines."""
        rows = m.sum(axis=1)
        on = rows > 0.02 * max(1, rows.max())
        bands: list[np.ndarray] = []
        y = 0
        while y < len(on):
            if not on[y]:
                y += 1
                continue
            y0 = y
            while y < len(on) and on[y]:
                y += 1
            band = rows[y0:y].astype(np.float64)
            if len(band) >= 4 and band.sum() > 0:
                bands.append(band)
        if not bands:
            return 0.0
        typical = float(np.median([len(b) for b in bands]))
        scores, weights = [], []
        for band in bands:
            if len(band) > cls.TALL_BAND * typical:
                continue
            ys = np.arange(len(band))
            centroid = float((band * ys).sum() / band.sum()) / (len(band) - 1)
            scores.append(centroid - 0.5)
            weights.append(float(len(band)))
        if not scores:
            return 0.0
        return float(np.average(scores, weights=weights))

    def diagnose(self, img: Image) -> Diagnosis:
        cands, conf, ud = self._estimate(luma(img))
        trig = cands != [0]
        reason = "rotated" if trig and len(cands) == 1 else "ambiguous" if trig else "upright"
        return Diagnosis(trig, reason, {"axis_confidence": conf, "updown": ud, "candidates": len(cands)})

    def candidates(self, img: Image) -> list[int]:
        return self._estimate(luma(img))[0]

    def defaults(self) -> dict[str, Any]:
        return {"rotation": None}

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        rot = p["rotation"]
        cands = self.candidates(img)
        if rot is None:
            if len(cands) != 1:
                raise SkipOp("orientation_ambiguous_try_candidates")
            rot = cands[0]
        if rot not in (0, 90, 180, 270):
            raise SkipOp("unsupported_rotation")
        h, w = img.shape[:2]
        # rotation = clockwise degrees the content is rotated by; undo it counter-clockwise.
        t = g.rotate(float(rot), (w, h))
        out = np.ascontiguousarray(np.rot90(img, k=rot // 90))
        return self.make(
            sha_of(img), {**p, "rotation": rot}, seed, out, transform=t, annotations={"candidates": cands}
        )


def sha_of(img: Image) -> str:
    from omniocr.cv.base import sha

    return sha(img)


# --------------------------------------------------------------------------------------------- CV02


class Deskew(Operator):
    """CV02: small-angle skew from projection-profile sharpness; expands the canvas, never crops."""

    op_id, name, priority = "CV02", "deskew", "P0"
    MIN_ANGLE, MAX_ANGLE = 0.5, 15.0

    def estimate(self, gray: np.ndarray) -> tuple[float | None, float]:
        small, _ = _small(gray, 700)
        m = ink_mask(small).astype(np.uint8)
        if int(m.sum()) < 300:
            return None, 0.0
        coarse = np.arange(-self.MAX_ANGLE, self.MAX_ANGLE + 0.01, 0.5)
        scores = [_profile_score(m, a) for a in coarse]
        best = float(coarse[int(np.argmax(scores))])
        fine = np.arange(best - 0.5, best + 0.51, 0.1)
        fs = [_profile_score(m, a) for a in fine]
        angle = float(fine[int(np.argmax(fs))])
        gain = max(fs) / max(_profile_score(m, 0.0), 1.0)
        return angle, gain

    def diagnose(self, img: Image) -> Diagnosis:
        a, gain = self.estimate(luma(img))
        if a is None:
            return Diagnosis(False, "insufficient_text", {"angle": None})
        trig = abs(a) >= self.MIN_ANGLE and gain > 1.15
        return Diagnosis(trig, "skewed" if trig else "straight", {"angle": a, "gain": gain})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.diagnose(img)
        a = d.metrics.get("angle")
        if not d.triggered or a is None:
            raise SkipOp(f"no_reliable_skew:{d.reason}")
        h, w = img.shape[:2]
        t = g.rotate(float(a), (w, h))
        out = _warp_affine(img, t)
        return self.make(
            sha_of(img),
            {**p, "angle": a},
            seed,
            out,
            transform=t,
            valid_mask=_valid_after(img, t),
            quality_before={"angle": a},
            quality_after={"angle": self.estimate(luma(out))[0]},
        )


# --------------------------------------------------------------------------------------------- CV03


def order_quad(pts: np.ndarray) -> np.ndarray:
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1)[:, 0]
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def _quad_ok(q: np.ndarray, area_img: float) -> str | None:
    if not cv2.isContourConvex(q.astype(np.int32)):
        return "non_convex"
    area = cv2.contourArea(q)
    if area < 0.2 * area_img:
        return "quad_too_small"
    for i in range(4):
        a, b, c = q[i - 1], q[i], q[(i + 1) % 4]
        v1, v2 = a - b, c - b
        cosang = float(np.dot(v1, v2) / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-9))
        ang = math.degrees(math.acos(max(-1.0, min(1.0, cosang))))
        if not 45 <= ang <= 135:
            return "corner_angle_out_of_range"
    return None


def find_quads(gray: np.ndarray, max_quads: int = 4) -> list[np.ndarray]:
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    quads = []
    for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:max_quads]:
        peri = cv2.arcLength(c, True)
        ap = cv2.approxPolyDP(c, 0.02 * peri, True)
        if len(ap) == 4:
            quads.append(order_quad(ap.reshape(4, 2).astype(np.float32)))
    return quads


class Perspective(Operator):
    """CV03: four-corner page rectification with convexity/area/angle/condition checks."""

    op_id, name, priority = "CV03", "perspective", "P0"
    MAX_COND = 1e7

    def _quad(self, img: Image) -> tuple[np.ndarray | None, str]:
        gray = luma(img)
        h, w = gray.shape
        quads = find_quads(gray, 1)
        if not quads:
            return None, "no_quad"
        q = quads[0]
        bad = _quad_ok(q, float(h * w))
        if bad:
            return None, bad
        border = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
        if float(np.abs(q - border).max()) < 0.01 * max(w, h):
            return None, "page_fills_frame"
        edge = 0.005 * max(w, h) + 1
        if any(x <= edge or y <= edge or x >= w - 1 - edge or y >= h - 1 - edge for x, y in q):
            return None, "corner_on_frame_edge"
        return q, "page_quad"

    def diagnose(self, img: Image) -> Diagnosis:
        q, reason = self._quad(img)
        return Diagnosis(q is not None, reason, {"corners": None if q is None else 4.0})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        q, reason = self._quad(img)
        if q is None:
            raise SkipOp(f"no_reliable_quad:{reason}")
        wa = float(np.linalg.norm(q[1] - q[0]))
        wb = float(np.linalg.norm(q[2] - q[3]))
        ha = float(np.linalg.norm(q[3] - q[0]))
        hb = float(np.linalg.norm(q[2] - q[1]))
        W, H = int(round(max(wa, wb))), int(round(max(ha, hb)))
        dst = np.array([[0, 0], [W, 0], [W, H], [0, H]], dtype=np.float32)
        m = cv2.getPerspectiveTransform(q, dst).astype(np.float64)
        ih, iw = img.shape[:2]
        t = g.homography(m, (iw, ih), (W, H))
        if not g.TransformChain((t,))._well_conditioned(m):
            raise SkipOp("ill_conditioned_homography")
        out = cv2.warpPerspective(img, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255))
        return self.make(
            sha_of(img), {**p, "quad": q.tolist()}, seed, out, transform=t, valid_mask=_valid_after(img, t)
        )


# --------------------------------------------------------------------------------------------- CV04


def _line_centres(gray: np.ndarray) -> list[np.ndarray]:
    """Per text line: (x, y) centres of ink columns, for curvature estimation."""
    m = ink_mask(gray).astype(np.uint8)
    th = text_height(gray) or 10.0
    k = cv2.getStructuringElement(cv2.MORPH_RECT, (int(th * 2.5), 1))
    joined = cv2.dilate(m, k)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(joined)
    out = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if w < gray.shape[1] * 0.3 or h > th * 4:
            continue
        sel = (lab == i) & (m > 0)
        ys, xs = np.nonzero(sel)
        bins = np.linspace(x, x + w, 25)
        pts = []
        for b0, b1 in zip(bins[:-1], bins[1:], strict=True):
            s = (xs >= b0) & (xs < b1)
            if s.sum() > 3:
                pts.append(((b0 + b1) / 2, float(np.median(ys[s]))))
        if len(pts) >= 8:
            out.append(np.array(pts))
    return out


class Dewarp(Operator):
    """CV04: baseline-curvature mesh dewarp (column-wise vertical displacement). Not a homography."""

    op_id, name, priority = "CV04", "dewarp", "P1"
    MIN_DISP = 6.0

    def _displacement(self, gray: np.ndarray) -> tuple[np.ndarray | None, float]:
        lines = _line_centres(gray)
        if len(lines) < 3:
            return None, 0.0
        w = gray.shape[1]
        xs = np.arange(w, dtype=np.float64)
        prof = []
        for ln in lines:
            # Quadratic per line, evaluated only inside the observed span (no polynomial extrapolation).
            c = np.polyfit(ln[:, 0], ln[:, 1], 2)
            d = np.polyval(c, np.clip(xs, ln[:, 0].min(), ln[:, 0].max()))
            prof.append(d - np.median(d))
        disp = np.median(np.array(prof), axis=0)
        resid = float(
            np.median(
                [np.std(np.polyval(np.polyfit(ln[:, 0], ln[:, 1], 1), ln[:, 0]) - ln[:, 1]) for ln in lines]
            )
        )
        return disp, resid

    def diagnose(self, img: Image) -> Diagnosis:
        d, resid = self._displacement(luma(img))
        if d is None:
            return Diagnosis(False, "insufficient_lines", {"max_disp": None})
        amp = float(np.ptp(d))
        trig = amp >= self.MIN_DISP
        return Diagnosis(trig, "curved" if trig else "flat", {"max_disp": amp, "linear_residual": resid})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        d, _ = self._displacement(gray)
        dg = self.diagnose(img)
        if d is None or not dg.triggered:
            raise SkipOp(f"no_reliable_curvature:{dg.reason}")
        h, w = gray.shape
        xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
        map_y = (ys + d.astype(np.float32)[None, :]).astype(np.float32)
        out = cv2.remap(img, xs, map_y, cv2.INTER_LINEAR, borderValue=(255, 255, 255))
        valid = (map_y >= 0) & (map_y <= h - 1)
        return self.make(
            sha_of(img),
            {**p, "model": "column_displacement"},
            seed,
            out,
            nonlinear_map=(xs, map_y),
            valid_mask=valid,
            annotations={"displacement": d.astype(float).tolist()},
        )


def mesh_forward(v: Variant, pts: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
    """Map source points into a column-displacement dewarped variant (src→dst)."""
    disp = v.annotations.get("displacement")
    if disp is None:
        return None
    d = np.asarray(disp)
    out = []
    for x, y in pts:
        xi = int(min(max(round(x), 0), len(d) - 1))
        out.append((x, y - float(d[xi])))
    return out


def mesh_inverse(v: Variant, pts: list[tuple[float, float]]) -> list[tuple[float, float]] | None:
    """Map dewarped variant points back to the source (dst→src) through the sampling map."""
    if v.nonlinear_map is None:
        return None
    mx, my = v.nonlinear_map
    h, w = mx.shape
    out = []
    for x, y in pts:
        xi, yi = int(min(max(round(x), 0), w - 1)), int(min(max(round(y), 0), h - 1))
        if v.valid_mask is not None and not v.valid_mask[yi, xi]:
            return None
        out.append((float(mx[yi, xi]) + (x - xi), float(my[yi, xi]) + (y - yi)))
    return out


# --------------------------------------------------------------------------------------------- CV21


class BorderCrop(Operator):
    """CV21: remove scanner black borders; crops only confidently empty edges and keeps a margin."""

    op_id, name, priority = "CV21", "border_crop", "P0"
    DARK = 60

    def _bounds(self, gray: np.ndarray) -> tuple[int, int, int, int]:
        h, w = gray.shape

        def run(profile: np.ndarray) -> int:
            n = 0
            for v in profile:
                if v >= self.DARK:
                    break
                n += 1
            return n

        top = run(gray.mean(axis=1))
        bot = run(gray.mean(axis=1)[::-1])
        left = run(gray.mean(axis=0))
        right = run(gray.mean(axis=0)[::-1])
        return left, top, w - right, h - bot

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        x0, y0, x1, y1 = self._bounds(gray)
        h, w = gray.shape
        border = max(x0, y0, w - x1, h - y1)
        empty = x1 - x0 < w * 0.3 or y1 - y0 < h * 0.3
        trig = border >= 3 and not empty
        return Diagnosis(trig, "dark_border" if trig else "none", {"border_px": float(border)})

    def defaults(self) -> dict[str, Any]:
        return {"margin": 4}

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if not self.diagnose(img).triggered:
            raise SkipOp("no_trusted_border")
        gray = luma(img)
        x0, y0, x1, y1 = self._bounds(gray)
        m = int(p["margin"])
        h, w = gray.shape
        x0, y0 = max(0, x0 + m), max(0, y0 + m)
        x1, y1 = min(w, x1 - m), min(h, y1 - m)
        t = g.crop(x0, y0, x1 - x0, y1 - y0, (w, h))
        out = np.ascontiguousarray(img[y0:y1, x0:x1])
        return self.make(sha_of(img), {**p, "box": [x0, y0, x1, y1]}, seed, out, transform=t)


# --------------------------------------------------------------------------------------------- CV22


class SmallTextUpscale(Operator):
    """CV22: 1.5–2× bicubic ROI upscale for small text; never claims recovered detail; pixel budget."""

    op_id, name, priority = "CV22", "small_text_upscale", "P0"
    MIN_TEXT_PX = 14.0
    MAX_PIXELS = 40_000_000

    def diagnose(self, img: Image) -> Diagnosis:
        th = text_height(luma(img))
        if th is None:
            return Diagnosis(False, "no_text", {"text_height": None})
        return Diagnosis(
            th < self.MIN_TEXT_PX, "small_text" if th < self.MIN_TEXT_PX else "ok", {"text_height": th}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        th = self.diagnose(img).metrics.get("text_height")
        if th is None or th >= self.MIN_TEXT_PX:
            raise SkipOp("text_not_small")
        f = float(p.get("factor") or min(2.0, max(1.5, 20.0 / th)))
        h, w = img.shape[:2]
        if h * w * f * f > self.MAX_PIXELS:
            raise SkipOp("pixel_budget_exceeded")
        t = g.scale(f, f, (w, h))
        out = cv2.resize(img, t.dst_size, interpolation=cv2.INTER_CUBIC)
        return self.make(
            sha_of(img),
            {**p, "factor": f},
            seed,
            out,
            transform=t,
            warning="interpolated_pixels_no_new_detail",
        )


# --------------------------------------------------------------------------------------------- CV23


class Tiling(Operator):
    """CV23/CV40: overlap tiles with context offsets for very large or very long canvases."""

    op_id, name, priority = "CV23", "tiling", "P1"
    need_texture = False

    def defaults(self) -> dict[str, Any]:
        return {"tile": 2048, "overlap": 0.15}

    def diagnose(self, img: Image) -> Diagnosis:
        h, w = img.shape[:2]
        trig = max(h, w) > 4096 or max(h, w) / max(1, min(h, w)) > 6
        return Diagnosis(trig, "large_or_long" if trig else "fits", {"long_side": float(max(h, w))})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        h, w = img.shape[:2]
        tile = int(min(p["tile"], max(h, w)))
        if not 0.1 <= float(p["overlap"]) <= 0.2:
            raise SkipOp("overlap_out_of_range")
        tiles = plan_tiles(w, h, tile, float(p["overlap"]))
        layers = {
            f"tile_{i}": np.ascontiguousarray(img[y0:y1, x0:x1]) for i, (x0, y0, x1, y1) in enumerate(tiles)
        }
        return self.make(
            sha_of(img),
            p,
            seed,
            None,
            view="layer",
            layers=layers,
            annotations={"tiles": tiles, "order": "row_major"},
        )


# --------------------------------------------------------------------------------------------- CV26


class SpreadSplit(Operator):
    """CV26: two-page spread split at a verified gutter (dark spine line plus blank margin)."""

    op_id, name, priority = "CV26", "spread_split", "P1"

    def _gutter(self, gray: np.ndarray) -> int | None:
        h, w = gray.shape
        lo, hi = int(w * 0.35), int(w * 0.65)
        cols = gray[:, lo:hi].astype(np.float64)
        dark = (cols < 80).mean(axis=0)
        i = int(np.argmax(dark))
        if dark[i] < 0.9:
            return None
        x = lo + i
        ink = ink_mask(gray)
        band = ink[:, max(0, x - 12) : x - 4].mean() + ink[:, x + 5 : x + 13].mean()
        return x if band < 0.02 else None

    def diagnose(self, img: Image) -> Diagnosis:
        x = self._gutter(luma(img))
        return Diagnosis(x is not None, "spine" if x is not None else "single_page", {"gutter_x": x})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        x = self._gutter(gray)
        if x is None:
            raise SkipOp("no_verified_gutter")
        h, w = gray.shape
        left = np.ascontiguousarray(img[:, :x])
        right = np.ascontiguousarray(img[:, x + 1 :])
        return self.make(
            sha_of(img),
            p,
            seed,
            None,
            view="layer",
            layers={"left": left, "right": right},
            annotations={"pages": [[0, 0, x, h], [x + 1, 0, w, h]], "physical_page": "same"},
        )


# --------------------------------------------------------------------------------------------- CV27


class LocalOrientation(Operator):
    """CV27: blocks whose text-line direction disagrees with the page get a local rotated ROI candidate."""

    op_id, name, priority = "CV27", "local_orientation", "P1"

    def blocks(self, gray: np.ndarray) -> list[tuple[int, int, int, int, str]]:
        m = ink_mask(gray).astype(np.uint8)
        th = text_height(gray) or 10.0
        k = int(th * 1.6)
        hz = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 1)))
        vt = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (1, k)))
        blobs = cv2.dilate(m, np.ones((k, k), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(blobs)
        out = []
        for i in range(1, n):
            x, y, w, h, area = stats[i]
            if area < 30 * th * th:
                continue
            nh = cv2.connectedComponents(hz[y : y + h, x : x + w])[0]
            nv = cv2.connectedComponents(vt[y : y + h, x : x + w])[0]
            out.append(
                (int(x), int(y), int(x + w), int(y + h), "vertical" if nh > nv * 1.5 else "horizontal")
            )
        return out

    def diagnose(self, img: Image) -> Diagnosis:
        b = self.blocks(luma(img))
        v = [x for x in b if x[4] == "vertical"]
        trig = bool(v) and len(v) < len(b)
        return Diagnosis(trig, "mixed_direction" if trig else "uniform", {"vertical_blocks": float(len(v))})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        blocks = self.blocks(luma(img))
        v = [x for x in blocks if x[4] == "vertical"]
        if not v or len(v) == len(blocks):
            raise SkipOp("no_local_direction_conflict")
        layers, rois = {}, []
        for i, (x0, y0, x1, y1, _) in enumerate(v):
            roi = np.ascontiguousarray(np.rot90(img[y0:y1, x0:x1], k=-1))
            layers[f"roi_{i}"] = roi
            rois.append({"box": [x0, y0, x1, y1], "rotation": 270, "irreversible": False})
        return self.make(sha_of(img), p, seed, None, view="layer", layers=layers, annotations={"rois": rois})


# --------------------------------------------------------------------------------------------- CV35


EXIF_MIRRORED = {2, 4, 5, 7}


class MirrorCandidate(Operator):
    """CV35: mirrored candidate only when metadata/independent sampling suggests it; EXIF applied once."""

    op_id, name, priority = "CV35", "mirror_candidate", "P1"

    def defaults(self) -> dict[str, Any]:
        return {"exif_orientation": None, "exif_applied": True, "mirror_signal": False}

    def diagnose(self, img: Image) -> Diagnosis:
        return Diagnosis(False, "needs_metadata_or_sampling", {})

    def decide(self, p: dict[str, Any]) -> Diagnosis:
        o = p.get("exif_orientation")
        if o in EXIF_MIRRORED and not p.get("exif_applied"):
            return Diagnosis(True, "exif_mirror_unapplied", {"orientation": float(o)})
        if p.get("mirror_signal"):
            return Diagnosis(True, "independent_sampling", {})
        return Diagnosis(False, "exif_applied_once" if o else "no_signal", {})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.decide(p)
        if not d.triggered:
            raise SkipOp(d.reason)
        h, w = img.shape[:2]
        m = np.array([[-1, 0, w], [0, 1, 0], [0, 0, 1]], np.float64)
        t = g.Transform.from_array("mirror", m, (w, h), (w, h))
        return self.make(
            sha_of(img),
            p,
            seed,
            np.ascontiguousarray(img[:, ::-1]),
            transform=t,
            annotations={"reason": d.reason},
        )


# --------------------------------------------------------------------------------------------- CV38


class MultiSheet(Operator):
    """CV38: several sheets in one frame → per-sheet ROIs with their own verified quads (no global warp)."""

    op_id, name, priority = "CV38", "multi_sheet", "P1"

    def sheets(self, gray: np.ndarray) -> list[np.ndarray]:
        h, w = gray.shape
        _, th = cv2.threshold(cv2.GaussianBlur(gray, (5, 5), 0), 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        th = cv2.morphologyEx(th, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        cnts, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        out = []
        for c in cnts:
            if cv2.contourArea(c) < 0.05 * h * w:
                continue
            ap = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
            if len(ap) == 4 and cv2.isContourConvex(ap):
                out.append(order_quad(ap.reshape(4, 2).astype(np.float32)))
        return out

    def diagnose(self, img: Image) -> Diagnosis:
        s = self.sheets(luma(img))
        return Diagnosis(
            len(s) >= 2, "multiple_sheets" if len(s) >= 2 else "single", {"sheets": float(len(s))}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        quads = self.sheets(luma(img))
        if len(quads) < 2:
            raise SkipOp("not_multi_sheet")
        layers, info = {}, []
        for i, q in enumerate(sorted(quads, key=lambda q: (float(q[:, 0].min()), float(q[:, 1].min())))):
            W = int(round(max(np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[3]))))
            H = int(round(max(np.linalg.norm(q[3] - q[0]), np.linalg.norm(q[2] - q[1]))))
            m = cv2.getPerspectiveTransform(q, np.array([[0, 0], [W, 0], [W, H], [0, H]], dtype=np.float32))
            layers[f"sheet_{i}"] = cv2.warpPerspective(img, m, (W, H), borderValue=(255, 255, 255))
            info.append({"quad": q.tolist(), "homography": m.tolist(), "size": [W, H]})
        return self.make(
            sha_of(img),
            p,
            seed,
            None,
            view="layer",
            layers=layers,
            annotations={"sheets": info, "physical_page": "same"},
        )


# --------------------------------------------------------------------------------------------- CV39


def run_lengths(mask: NDArray[np.bool_]) -> NDArray[np.int64]:
    m = mask.astype(np.int8)
    d = np.diff(np.pad(m, ((0, 0), (1, 1))), axis=1)
    starts = np.argwhere(d == 1)
    ends = np.argwhere(d == -1)
    return (ends[:, 1] - starts[:, 1]).astype(np.int64)


class Anisotropy(Operator):
    """CV39: horizontal/vertical stroke-width ratio reveals anisotropic pixels; reported DPI is weak."""

    op_id, name, priority = "CV39", "anisotropy", "P1"
    TOL = 1.25

    def ratio(self, gray: np.ndarray) -> float | None:
        m = ink_mask(gray)
        if m.sum() < 500:
            return None
        hr = run_lengths(m)
        vr = run_lengths(np.ascontiguousarray(m.T))
        hr, vr = hr[hr <= np.percentile(hr, 60)], vr[vr <= np.percentile(vr, 60)]
        if len(hr) < 50 or len(vr) < 50:
            return None
        return float(np.median(hr) / max(np.median(vr), 1e-6))

    def diagnose(self, img: Image) -> Diagnosis:
        r = self.ratio(luma(img))
        if r is None:
            return Diagnosis(False, "insufficient_strokes", {"ratio": None})
        trig = r > self.TOL or r < 1 / self.TOL
        return Diagnosis(trig, "anisotropic" if trig else "isotropic", {"ratio": r})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.diagnose(img)
        r = d.metrics.get("ratio")
        if not d.triggered or r is None:
            raise SkipOp("no_measured_anisotropy")
        h, w = img.shape[:2]
        t = g.scale(1.0 / r, 1.0, (w, h))
        out = cv2.resize(img, t.dst_size, interpolation=cv2.INTER_AREA if r > 1 else cv2.INTER_CUBIC)
        return self.make(
            sha_of(img), {**p, "ratio": r}, seed, out, transform=t, warning="aspect_changed_recorded"
        )
