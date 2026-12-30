"""Structure, region and control operators (CV24/25/28–31/36/37/41/42).

These emit layers and annotations (cells, ROIs, masks, states) rather than rewriting the page. Nothing
here transcribes signatures, decodes barcodes, fills occluded text or folds duplicate pages.
"""

from __future__ import annotations

from bisect import bisect_right
from typing import Any

import cv2
import numpy as np

from omniocr.cv.base import (
    MIN_SIDE,
    Diagnosis,
    Image,
    Operator,
    SkipOp,
    Variant,
    binary_ink,
    ink_mask,
    luma,
    mask_measurements,
    mask_text_height,
    sha,
    text_height,
    u8,
)
from omniocr.cv.base import (
    plan_tiles as plan_tiles,
)


def _components(m: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    n, _, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8, copy=False), connectivity=8)
    return [tuple(int(v) for v in stats[i]) for i in range(1, n)]  # type: ignore[misc]


def _positions(profile: np.ndarray, min_frac: float) -> list[int]:
    on = profile > min_frac * profile.max() if profile.max() > 0 else np.zeros_like(profile, bool)
    out, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j < len(on) and on[j]:
                j += 1
            out.append((i + j - 1) // 2)
            i = j
        else:
            i += 1
    return out


class LinedTable(Operator):
    """CV24: horizontal/vertical rule extraction, intersections and cell candidates (lines kept)."""

    op_id, name, priority, view = "CV24", "lined_table", "P1", "mask"

    def lines(self, gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        m = ink_mask(gray).astype(np.uint8)
        h, w = m.shape
        hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(15, w // 15), 1))
        vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(15, h // 15)))
        return cv2.morphologyEx(m, cv2.MORPH_OPEN, hk), cv2.morphologyEx(m, cv2.MORPH_OPEN, vk)

    def diagnose(self, img: Image) -> Diagnosis:
        hz, vt = self.lines(luma(img))
        rows = _positions(hz.sum(axis=1).astype(float), 0.3)
        cols = _positions(vt.sum(axis=0).astype(float), 0.3)
        trig = len(rows) >= 2 and len(cols) >= 2
        return Diagnosis(
            trig, "ruled_grid" if trig else "no_grid", {"rows": float(len(rows)), "cols": float(len(cols))}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        hz, vt = self.lines(gray)
        rows = _positions(hz.sum(axis=1).astype(float), 0.3)
        cols = _positions(vt.sum(axis=0).astype(float), 0.3)
        if len(rows) < 2 or len(cols) < 2:
            raise SkipOp("no_grid")
        cells = [
            {"row": r, "col": c, "box": [cols[c], rows[r], cols[c + 1], rows[r + 1]]}
            for r in range(len(rows) - 1)
            for c in range(len(cols) - 1)
        ]
        grid = ((hz | vt) * 255).astype(np.uint8)
        text_view = gray.copy()
        # Morphological opening also catches tall glyph stems in a tightly cropped table.
        # Erase only strokes supported by the same projections that qualified the grid.
        horizontal, vertical = hz.sum(axis=1), vt.sum(axis=0)
        rules = ((hz > 0) & (horizontal > 0.3 * horizontal.max())[:, None]) | (
            (vt > 0) & (vertical > 0.3 * vertical.max())[None, :]
        )
        text_view[rules] = 255
        return self.make(
            sha(img),
            p,
            seed,
            grid,
            layers={"text_without_rules": text_view},
            annotations={"cells": cells, "rows": rows, "cols": cols, "spans": "unverified"},
        )


def word_boxes(gray: np.ndarray) -> list[tuple[int, int, int, int]]:
    return word_boxes_from_mask(binary_ink(gray))


def word_boxes_from_mask(m: np.ndarray) -> list[tuple[int, int, int, int]]:
    return _word_boxes(m, mask_text_height(m))


MIN_CONTROL_WIDTH = 14


def layout_candidates(m: np.ndarray) -> tuple[list[tuple[int, int, int, int]], np.ndarray]:
    height, contours = mask_measurements(m, MIN_CONTROL_WIDTH)
    return _word_boxes(m, height), contours


def _word_boxes(m: np.ndarray, height: float | None) -> list[tuple[int, int, int, int]]:
    th = height or 10.0
    joined = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(th * 0.6)), 1)))
    _, labels, stats, centers = cv2.connectedComponentsWithStats(joined, connectivity=8)
    del labels, centers
    rows = stats[1:]
    valid = rows[rows[:, cv2.CC_STAT_AREA] >= 6, :4]
    # Bound the temporary Python lists even for highly fragmented scans.
    boxes: list[tuple[int, int, int, int]] = []
    for start in range(0, len(valid), 4096):
        boxes.extend((x, y, x + w, y + h) for x, y, w, h in valid[start : start + 4096].tolist())
    return boxes


class LinelessTable(Operator):
    """CV25: row/column clustering of word boxes; span uncertainty is explicit, empty cells stay empty."""

    op_id, name, priority, view = "CV25", "lineless_table", "P1", "mask"

    def grid(self, gray: np.ndarray) -> tuple[list[list[tuple[int, int, int, int]]], list[float]]:
        boxes = sorted(word_boxes(gray), key=lambda b: (b[1] + b[3]) / 2)
        rows: list[list[tuple[int, int, int, int]]] = []
        for b in boxes:
            cy = (b[1] + b[3]) / 2
            if rows and abs(cy - np.mean([(x[1] + x[3]) / 2 for x in rows[-1]])) < (b[3] - b[1]) * 0.6:
                rows[-1].append(b)
            else:
                rows.append([b])
        lefts = sorted((b[0], ri) for ri, r in enumerate(rows) for b in r)
        clusters: list[list[tuple[int, int]]] = []
        for x, ri in lefts:
            if clusters and x - clusters[-1][0][0] <= 10:
                clusters[-1].append((x, ri))
            else:
                clusters.append([(x, ri)])
        # A column is a tight left edge shared by at least half of the rows (prose word starts do not align).
        need = max(3, len(rows) // 2)
        cols = [float(np.median([x for x, _ in c])) for c in clusters if len({ri for _, ri in c}) >= need]
        return rows, cols

    def diagnose(self, img: Image) -> Diagnosis:
        rows, cols = self.grid(luma(img))
        multi = [r for r in rows if len(r) >= 3]
        trig = len(multi) >= 3 and 3 <= len(cols) <= 30
        return Diagnosis(
            trig, "aligned_columns" if trig else "prose", {"rows": float(len(rows)), "cols": float(len(cols))}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        if not self.diagnose(img).triggered:
            raise SkipOp("not_tabular")
        rows, cols = self.grid(gray)
        cells = []
        for ri, r in enumerate(rows):
            for b in sorted(r):
                ci = int(np.argmin([abs(b[0] - c) for c in cols]))
                span_uncertain = any(c > b[0] + 5 and c < b[2] for c in cols)
                cells.append({"row": ri, "col": ci, "box": list(b), "span_uncertain": span_uncertain})
        return self.make(
            sha(img),
            p,
            seed,
            None,
            view="layer",
            annotations={"cells": cells, "cols": cols, "fill_empty": False},
        )


class HandwritingRoi(Operator):
    """CV28: handwriting/signature ROIs routed to a specialised capability.

    Never transcribed or authenticated here."""

    op_id, name, priority, view = "CV28", "handwriting_roi", "P1", "layer"

    def rois(self, img: Image) -> list[list[int]]:
        if img.ndim != 3:
            return []
        hsv = cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2HSV)
        sat = (hsv[:, :, 1] > 60) & (hsv[:, :, 2] < 220)
        m = u8(cv2.dilate(sat.astype(np.uint8), np.ones((9, 9), np.uint8)))
        return [[x, y, x + w, y + h] for x, y, w, h, a in _components(m) if a > 400]

    def diagnose(self, img: Image) -> Diagnosis:
        r = self.rois(img)
        return Diagnosis(bool(r), "handwriting_candidate" if r else "none", {"rois": float(len(r))})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        rois = self.rois(img)
        if not rois:
            raise SkipOp("no_handwriting_candidate")
        layers = {
            f"roi_{i}": np.ascontiguousarray(img[y0:y1, x0:x1]) for i, (x0, y0, x1, y1) in enumerate(rois)
        }
        ann = [
            {
                "box": b,
                "route": "handwriting_or_signature_capability",
                "transcription": None,
                "authenticity": "not_assessed",
            }
            for b in rois
        ]
        return self.make(sha(img), p, seed, None, layers=layers, annotations={"rois": ann})


class ScreenCapture(Operator):
    """CV29: screenshots/code — keep original pixels, offer a nearest-neighbour 2× candidate only."""

    op_id, name, priority = "CV29", "screen_capture", "P1"

    def diagnose(self, img: Image) -> Diagnosis:
        g = luma(img)
        uniq = len(np.unique(g))
        flat = float((cv2.Laplacian(g, cv2.CV_16S) == 0).mean())
        trig = uniq <= 64 and flat > 0.7
        return Diagnosis(
            trig, "screen_render" if trig else "photo_or_scan", {"unique_levels": float(uniq), "flat": flat}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if not self.diagnose(img).triggered:
            raise SkipOp("not_screen_render")
        from omniocr.domain import geometry as g

        h, w = img.shape[:2]
        t = g.scale(2.0, 2.0, (w, h))
        out = cv2.resize(img, t.dst_size, interpolation=cv2.INTER_NEAREST)
        return self.make(sha(img), p, seed, out, transform=t, annotations={"whitespace": "preserve_exact"})


class FormulaRoi(Operator):
    """CV30: raised/lowered small glyphs (super/subscripts) → padded high-res ROI; no blob denoising."""

    op_id, name, priority = "CV30", "formula_roi", "P1"

    def rois(self, gray: np.ndarray) -> list[list[int]]:
        m = ink_mask(gray).astype(np.uint8)
        comps = [c for c in _components(m) if c[4] >= 4]
        if len(comps) < 3:
            return []
        ref = float(np.percentile([c[3] for c in comps], 75))
        out = []
        for x, y, w, h, _ in comps:
            # a smaller glyph whose centre sits high or low against the full glyph immediately to its left
            for X, Y, W, H, _ in comps:
                if 0.6 * ref > H or h >= 0.85 * H or abs(X + W - x) > H or x <= X:
                    continue
                cy = y + h / 2
                if cy < Y + 0.35 * H or cy > Y + 0.85 * H:
                    pad = int(ref)
                    out.append(
                        [max(0, X - pad), max(0, min(Y, y) - pad), x + w + pad, max(Y + H, y + h) + pad]
                    )
                    break
        return out

    def diagnose(self, img: Image) -> Diagnosis:
        r = self.rois(luma(img))
        return Diagnosis(bool(r), "script_glyphs" if r else "none", {"rois": float(len(r))})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        rois = self.rois(luma(img))
        if not rois:
            raise SkipOp("no_formula_candidate")
        h, w = img.shape[:2]
        layers = {}
        for i, (x0, y0, x1, y1) in enumerate(rois):
            roi = img[y0 : min(h, y1), x0 : min(w, x1)]
            layers[f"roi_{i}"] = cv2.resize(roi, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC)
        return self.make(
            sha(img),
            p,
            seed,
            None,
            view="layer",
            layers=layers,
            annotations={"rois": rois, "scale": 2.0, "structure": "2d_preserved"},
        )


class Occlusion(Operator):
    """CV31: solid occluders and edge truncation → partial/unreadable masks; never completes text."""

    op_id, name, priority, view = "CV31", "occlusion", "P1", "mask"

    def find(self, gray: np.ndarray) -> tuple[list[list[int]], list[str]]:
        dark = cv2.morphologyEx((gray < 60).astype(np.uint8), cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        blocks = []
        for x, y, w, h, a in _components(dark):
            if a > 0.005 * gray.size and a / float(w * h) > 0.95 and min(w, h) > 12:
                blocks.append([x, y, x + w, y + h])
        ink = ink_mask(gray)
        edges = [
            n
            for n, s in (("top", ink[0]), ("bottom", ink[-1]), ("left", ink[:, 0]), ("right", ink[:, -1]))
            if s.mean() > 0.02
        ]
        return blocks, edges

    def diagnose(self, img: Image) -> Diagnosis:
        b, e = self.find(luma(img))
        trig = bool(b or e)
        return Diagnosis(
            trig,
            "occluded_or_truncated" if trig else "complete",
            {"blocks": float(len(b)), "cut_edges": float(len(e))},
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        blocks, edges = self.find(gray)
        if not blocks and not edges:
            raise SkipOp("complete")
        m = np.zeros_like(gray)
        for x0, y0, x1, y1 in blocks:
            m[y0:y1, x0:x1] = 255
        return self.make(
            sha(img),
            p,
            seed,
            m,
            annotations={
                "unreadable": blocks,
                "truncated_edges": edges,
                "completeness": "partial",
                "fill": "none",
            },
        )


def dhash(gray: np.ndarray, n: int = 16) -> np.ndarray:
    s = cv2.resize(gray, (n + 1, n), interpolation=cv2.INTER_AREA)
    return (s[:, 1:] > s[:, :-1]).ravel()


def thumbnail_levels(gray: Image) -> tuple[float, float, float]:
    """Linear 0.1, 50, 99.9 percentiles for a bounded 8-bit thumbnail."""
    # OpenCV reports float32 counts. Below this bound every bin count is exact.
    if gray.ndim != 2 or gray.dtype != np.uint8 or not 0 < gray.size <= 2**24:
        raise ValueError("expected a bounded uint8 luminance plane")
    hist = cv2.calcHist([gray], [0], None, [256], [0, 256])
    cumulative = hist.cumsum(dtype=np.int64).tolist()

    def level(percent: float) -> float:
        rank = (gray.size - 1) * (percent / 100)
        low = int(rank)
        weight = rank - low
        a = bisect_right(cumulative, low)
        if weight == 0:
            return float(a)
        b = bisect_right(cumulative, low + 1)
        # Interpolate from the closer endpoint, matching NumPy at rounding ties.
        return a + (b - a) * weight if weight < 0.5 else b - (b - a) * (1 - weight)

    return level(0.1), level(50), level(99.9)


class PageContent(Operator):
    """CV36: blank vs sparse vs content; near-duplicates are diagnosed, never removed."""

    op_id, name, priority, view = "CV36", "page_content", "P0", "mask"
    need_texture = False

    def classify(self, img: Image) -> tuple[str, dict[str, float | None]]:
        gray = luma(img)
        if img.ndim == 3 and img.shape[2] == 4 and float(img[:, :, 3].max()) == 0:
            return "blank", {"ink": 0.0, "components": 0.0}
        return self.classify_gray(gray)

    def classify_gray(self, gray: Image, median: float | None = None) -> tuple[str, dict[str, float | None]]:
        if float(np.ptp(gray)) < 16:
            return "blank", {"ink": 0.0, "components": 0.0}
        if median is None:
            median = float(np.percentile(gray, 50))
        m = gray < min(200, median - 40)
        # Only areas are needed. Avoid allocating a Python tuple per speck on noisy scans.
        _, _, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=8)
        count = int(np.count_nonzero(stats[1:, cv2.CC_STAT_AREA] >= 3))
        ink = float(m.mean())
        if not count:
            return "blank", {"ink": ink, "components": 0.0}
        cls = "sparse" if ink < 0.003 or count < 8 else "content"
        return cls, {"ink": ink, "components": float(count)}

    def diagnose(self, img: Image) -> Diagnosis:
        cls, met = self.classify(img)
        return Diagnosis(cls != "content", cls, met)

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        cls, met = self.classify(img)
        return self.make(sha(img), p, seed, None, view="layer", annotations={"class": cls, **met})

    @staticmethod
    def near_duplicates(pages: list[Image], max_bits: int = 12) -> list[tuple[int, int, int]]:
        hs = [dhash(luma(p)) for p in pages]
        out = []
        for i in range(len(hs)):
            for j in range(i + 1, len(hs)):
                d = int(np.count_nonzero(hs[i] != hs[j]))
                if d <= max_bits:
                    out.append((i, j, d))
        return out


class RoiGuard(Operator):
    """CV37: tiny/flat/transparent/invalid ROI guard → defined skip reason, never a fake score."""

    op_id, name, priority = "CV37", "roi_guard", "P0"
    need_texture = True
    min_side = MIN_SIDE

    def diagnose(self, img: Image) -> Diagnosis:
        from omniocr.cv.base import preflight

        try:
            preflight(img, min_side=self.min_side)
        except SkipOp as e:
            return Diagnosis(True, e.reason, {"score": None})
        if img.ndim == 3 and img.shape[2] == 4 and float(img[:, :, 3].max()) == 0:
            return Diagnosis(True, "fully_transparent", {"score": None})
        return Diagnosis(False, "valid", {})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.diagnose(img)
        if d.triggered:
            raise SkipOp(d.reason)
        return self.make(sha(img), p, seed, img.copy(), annotations={"guard": "pass"})


class StrikeAnnotations(Operator):
    """CV41: strike-through lines and handwritten overlays as separate layers; amendments stay conflicts."""

    op_id, name, priority, view = "CV41", "strike_annotations", "P1", "mask"

    def strikes(self, gray: np.ndarray) -> list[list[int]]:
        th = text_height(gray) or 10.0
        m = ink_mask(gray).astype(np.uint8)
        hz = cv2.morphologyEx(m, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (int(th * 4), 1)))
        out = []
        for x, y, w, h, _ in _components(hz):
            above = m[max(0, y - int(th * 0.4)) : y, x : x + w].mean() if y > 0 else 0
            below = m[y + h : y + h + int(th * 0.4), x : x + w].mean()
            if above > 0.08 and below > 0.08:
                out.append([x, y, x + w, y + h])
        return out

    def diagnose(self, img: Image) -> Diagnosis:
        s = self.strikes(luma(img))
        hw = HandwritingRoi().rois(img) if img.ndim == 3 else []
        trig = bool(s or hw)
        return Diagnosis(
            trig, "amendments" if trig else "none", {"strikes": float(len(s)), "handwriting": float(len(hw))}
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        s = self.strikes(gray)
        hw = HandwritingRoi().rois(img) if img.ndim == 3 else []
        if not s and not hw:
            raise SkipOp("no_amendments")
        m = np.zeros_like(gray)
        for x0, y0, x1, y1 in s:
            m[y0:y1, x0:x1] = 255
        return self.make(
            sha(img),
            p,
            seed,
            m,
            annotations={
                "strikes": s,
                "handwriting": hw,
                "effective_version": None,
                "status": "conflict_unresolved" if (s or hw) else "none",
            },
        )


class FormControls(Operator):
    """CV42: checkbox detection, in-box fill → checked/unchecked/unknown, bound to the label on its right."""

    op_id, name, priority, view = "CV42", "form_controls", "P1", "layer"

    def controls(
        self, gray: np.ndarray, words: list[tuple[int, int, int, int]] | None = None
    ) -> list[dict[str, Any]]:
        """``words`` are ``word_boxes(gray)`` when the caller already computed them on the same image."""
        return self.controls_from_mask(binary_ink(gray), words)

    def controls_from_mask(
        self,
        inv: np.ndarray,
        words: list[tuple[int, int, int, int]] | None = None,
        *,
        contour_mask: np.ndarray | None = None,
    ) -> list[dict[str, Any]]:
        # Use the original mask for sides and fill, including isolated check marks.
        source = inv if contour_mask is None else contour_mask
        cnts, _ = cv2.findContours(source, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        boxes: list[tuple[int, int, int, int]] = []
        for c in cnts:
            x, y, w, h = cv2.boundingRect(c)
            if not (MIN_CONTROL_WIDTH <= w <= 60 and 0.8 <= w / h <= 1.25):
                continue
            if len(cv2.approxPolyDP(c, 0.08 * cv2.arcLength(c, True), True)) != 4:
                continue
            # all four straight sides must be inked (letters such as O, D, 0 fail at least one)
            sides = [
                inv[y : y + 3, x : x + w],
                inv[y + h - 3 : y + h, x : x + w],
                inv[y : y + h, x : x + 3],
                inv[y : y + h, x + w - 3 : x + w],
            ]
            if min(float((s > 0).any(axis=0 if s.shape[0] <= 3 else 1).mean()) for s in sides) < 0.9:
                continue
            if not any(abs(x - b[0]) < 6 and abs(y - b[1]) < 6 for b in boxes):
                boxes.append((x, y, w, h))
        words = word_boxes_from_mask(inv) if words is None else words
        out = []
        for x, y, w, h in boxes:
            # A frame-shaped glyph (e.g. 囗-radical characters) is part of a word whose ink starts well to
            # its left; a checkbox stands alone or has its label on the right.
            if any(b[0] <= x - 0.5 * w and b[2] >= x + w - 1 and b[1] <= y + h / 2 <= b[3] for b in words):
                continue
            inner = inv[y + 4 : y + h - 4, x + 4 : x + w - 4]
            fill = float((inner > 0).mean()) if inner.size else 0.0
            state = "unchecked" if fill < 0.04 else "checked" if fill > 0.12 else "unknown"
            label = None
            right = [
                b
                for b in words
                if b[0] > x + w and abs((b[1] + b[3]) / 2 - (y + h / 2)) < h and b[0] - x - w < 4 * w
            ]
            if right:
                best = min(right, key=lambda b: b[0])
                label = list(best)
            out.append({"box": [x, y, x + w, y + h], "fill": fill, "state": state, "label_box": label})
        return sorted(out, key=lambda c: (c["box"][1], c["box"][0]))

    def diagnose(self, img: Image) -> Diagnosis:
        c = self.controls(luma(img))
        return Diagnosis(bool(c), "controls" if c else "none", {"controls": float(len(c))})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        c = self.controls(luma(img))
        if not c:
            raise SkipOp("no_controls")
        return self.make(sha(img), p, seed, None, annotations={"controls": c, "codes": "not_decoded"})
