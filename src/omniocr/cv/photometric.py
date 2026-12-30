"""Photometric and colour operators (CV05–CV20). Outputs are working views; the colour original stays V0."""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from omniocr.cv.base import (
    Diagnosis,
    Image,
    Operator,
    SkipOp,
    Variant,
    contrast,
    ink_mask,
    luma,
    odd,
    sha,
    text_height,
    u8,
)


def _bg(gray: np.ndarray) -> np.ndarray:
    th = text_height(gray) or 10.0
    k = odd(max(15.0, th * 3))
    closed = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k)))
    return cv2.medianBlur(closed, odd(min(k, 255) | 1))


def _noise_sigma(gray: np.ndarray) -> float:
    lap = cv2.Laplacian(gray.astype(np.float32), cv2.CV_32F)
    return float(np.median(np.abs(lap - np.median(lap))) * 1.4826 / 2.0)


class BackgroundNormalize(Operator):
    """CV05: large-scale background estimate and bounded-gain division (shadow / uneven light)."""

    op_id, name, priority, view = "CV05", "background_normalize", "P0", "luma"
    MAX_GAIN = 3.0

    def diagnose(self, img: Image) -> Diagnosis:
        bg = _bg(luma(img)).astype(np.float32)
        var = float((np.percentile(bg, 95) - np.percentile(bg, 5)) / max(1.0, float(np.percentile(bg, 95))))
        return Diagnosis(var > 0.15, "uneven_background" if var > 0.15 else "even", {"bg_range": var})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if not self.diagnose(img).triggered:
            raise SkipOp("background_even")
        gray = luma(img)
        bg = _bg(gray).astype(np.float32)
        gain = np.minimum(255.0 / np.maximum(bg, 1.0), self.MAX_GAIN)
        out = np.clip(gray.astype(np.float32) * gain, 0, 255).astype(np.uint8)
        dark = bg * self.MAX_GAIN < 200
        return self.make(
            sha(img),
            p,
            seed,
            out,
            valid_mask=~dark,
            quality_before={"contrast": contrast(gray)},
            quality_after={"contrast": contrast(out)},
            warning="gain_capped_dark_region" if dark.any() else None,
        )


class Clahe(Operator):
    """CV06: CLAHE plus percentile stretch for low-contrast / faded pages."""

    op_id, name, priority, view = "CV06", "clahe", "P0", "luma"

    def defaults(self) -> dict[str, Any]:
        return {"clip": 2.0, "tile": 8}

    def diagnose(self, img: Image) -> Diagnosis:
        c = contrast(luma(img))
        return Diagnosis(c < 110, "low_contrast" if c < 110 else "ok", {"contrast": c})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if not 1.0 <= float(p["clip"]) <= 4.0:
            raise SkipOp("clip_out_of_range")
        gray = luma(img)
        if min(gray.shape) < 2 * int(p["tile"]):
            raise SkipOp("roi_smaller_than_tiles")
        lo, hi = np.percentile(gray, [1, 99])
        if hi - lo < 4:
            raise SkipOp("no_dynamic_range")
        st = np.clip((gray.astype(np.float32) - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
        out = cv2.createCLAHE(float(p["clip"]), (int(p["tile"]), int(p["tile"]))).apply(st)
        return self.make(
            sha(img),
            p,
            seed,
            out,
            quality_before={"contrast": contrast(gray)},
            quality_after={"contrast": contrast(out)},
        )


class Gamma(Operator):
    """CV07: bounded gamma for under-exposure; saturated (clipped) pixels are not 'recovered'."""

    op_id, name, priority, view = "CV07", "gamma", "P0", "luma"

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        p90 = float(np.percentile(gray, 90))
        return Diagnosis(
            p90 < 150,
            "underexposed" if p90 < 150 else "ok",
            {"p90": p90, "black_clip": float((gray <= 2).mean())},
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.diagnose(img)
        if not d.triggered:
            raise SkipOp("exposure_ok")
        gray = luma(img)
        p90 = max(float(d.metrics["p90"] or 1.0), 1.0)
        gamma = float(np.clip(np.log(220 / 255) / np.log(p90 / 255), 0.25, 1.0))
        lut = np.array([((i / 255.0) ** gamma) * 255 for i in range(256)], np.uint8)
        out = cv2.LUT(gray, lut)
        clipped = gray <= 2
        return self.make(
            sha(img),
            {**p, "gamma": gamma},
            seed,
            out,
            valid_mask=~clipped,
            warning="clipped_shadows_not_recovered" if clipped.mean() > 0.01 else None,
        )


class Glare(Operator):
    """CV08: blown highlight mask (high luma, no texture) → unreadable regions; never inpaints text."""

    op_id, name, priority, view = "CV08", "glare_mask", "P1", "mask"

    def mask(self, gray: np.ndarray) -> np.ndarray:
        sat = (gray >= 250).astype(np.uint8)
        sat = u8(cv2.morphologyEx(sat, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8)))
        n, lab, stats, _ = cv2.connectedComponentsWithStats(sat)
        out = np.zeros_like(sat, bool)
        for i in range(1, n):
            if stats[i, cv2.CC_STAT_AREA] >= 0.002 * gray.size:
                out |= lab == i
        return out

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        paper = float(np.median(gray))
        m = self.mask(gray) if paper < 245 else np.zeros_like(gray, bool)
        return Diagnosis(bool(m.any()), "glare" if m.any() else "none", {"glare_fraction": float(m.mean())})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        if float(np.median(gray)) >= 245:
            raise SkipOp("paper_already_white_glare_undetectable")
        m = self.mask(gray)
        if not m.any():
            raise SkipOp("no_glare")
        n, _, stats, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8))
        regions = [[int(v) for v in stats[i, :4]] for i in range(1, n)]
        return self.make(
            sha(img),
            p,
            seed,
            (m * 255).astype(np.uint8),
            annotations={"unreadable_regions": regions, "fill": "none"},
        )


class ImpulseDenoise(Operator):
    """CV09: selective median for isolated salt/pepper pixels; dots/colons (multi-pixel blobs) survive."""

    op_id, name, priority, view = "CV09", "impulse_denoise", "P0", "luma"

    def _impulses(self, gray: np.ndarray, k: int) -> np.ndarray:
        med = cv2.medianBlur(gray, k)
        diff = np.abs(gray.astype(np.int16) - med.astype(np.int16)) > 100
        n, lab, stats, _ = cv2.connectedComponentsWithStats(diff.astype(np.uint8), connectivity=8)
        small = np.zeros(n, bool)
        small[1:] = stats[1:, cv2.CC_STAT_AREA] <= 2
        hits: np.ndarray = small[lab]
        return hits

    def diagnose(self, img: Image) -> Diagnosis:
        frac = float(self._impulses(luma(img), 3).mean())
        return Diagnosis(
            frac > 0.003, "impulse_noise" if frac > 0.003 else "clean", {"impulse_fraction": frac}
        )

    def defaults(self) -> dict[str, Any]:
        return {"k": 3}

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        k = int(p["k"])
        if k not in (3, 5):
            raise SkipOp("kernel_not_3_or_5")
        gray = luma(img)
        imp = self._impulses(gray, k)
        if imp.mean() <= 0.003:
            raise SkipOp("clean")
        out = gray.copy()
        out[imp] = cv2.medianBlur(gray, k)[imp]
        return self.make(
            sha(img),
            p,
            seed,
            out,
            quality_before={"impulse": float(imp.mean())},
            quality_after={"impulse": float(self._impulses(out, k).mean())},
        )


class NlmDenoise(Operator):
    """CV10: fastNlMeans scaled to estimated noise; bounded pixel cost."""

    op_id, name, priority, view = "CV10", "nlm_denoise", "P0", "luma"
    MAX_PIXELS = 12_000_000

    def diagnose(self, img: Image) -> Diagnosis:
        s = _noise_sigma(luma(img))
        return Diagnosis(s > 6.0, "noisy" if s > 6.0 else "clean", {"sigma": s})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        s = _noise_sigma(gray)
        if s <= 6.0:
            raise SkipOp("clean")
        if gray.size > self.MAX_PIXELS:
            raise SkipOp("cost_budget_exceeded")
        h = float(np.clip(s * 0.9, 5, 30))
        out = cv2.fastNlMeansDenoising(gray, None, h, 7, 21)
        return self.make(
            sha(img),
            {**p, "h": h},
            seed,
            out,
            quality_before={"sigma": s},
            quality_after={"sigma": _noise_sigma(out)},
        )


def blockiness(gray: np.ndarray) -> float:
    g = gray.astype(np.float32)
    d = np.abs(np.diff(g, axis=1))
    edge = d[:, 7::8].mean()
    inner = np.delete(d, np.s_[7::8], axis=1).mean()
    return float(edge / max(inner, 1e-3))


def moire_peak(gray: np.ndarray) -> tuple[float, float]:
    row = gray.astype(np.float32).mean(axis=0)
    row = row - row.mean()
    spec = np.abs(np.fft.rfft(row))
    freqs = np.fft.rfftfreq(len(row))
    band = freqs > 0.22
    if not band.any() or spec[1:].sum() == 0:
        return 0.0, 0.0
    i = int(np.argmax(spec * band))
    return float(spec[i] / (np.median(spec[1:]) + 1e-6)), float(1.0 / freqs[i]) if freqs[i] else 0.0


class Deblock(Operator):
    """CV11: JPEG 8×8 boundary smoothing and high-frequency moiré resampling candidates (diagnosed)."""

    op_id, name, priority, view = "CV11", "deblock_demoire", "P1", "luma"

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        b = blockiness(gray)
        peak, period = moire_peak(gray)
        trig = b > 1.6 or (peak > 25 and period < 4.0)
        return Diagnosis(
            trig,
            "blocking" if b > 1.6 else "moire" if trig else "clean",
            {"blockiness": b, "moire_peak": peak, "moire_period": period},
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        d = self.diagnose(img)
        if not d.triggered:
            raise SkipOp("no_artifacts")
        gray = luma(img)
        if d.reason == "blocking":
            sm = cv2.GaussianBlur(gray, (3, 3), 0.8)
            out = gray.copy()
            for off in (7, 8):
                out[:, off::8] = sm[:, off::8]
                out[off::8, :] = sm[off::8, :]
        else:
            h, w = gray.shape
            small = cv2.resize(gray, (w // 2, h), interpolation=cv2.INTER_AREA)
            out = u8(cv2.resize(small, (w, h), interpolation=cv2.INTER_CUBIC))
        return self.make(sha(img), {**p, "mode": d.reason}, seed, out)


class Unsharp(Operator):
    """CV12: bounded unsharp mask; severe blur is flagged instead of sharpened."""

    op_id, name, priority, view = "CV12", "unsharp", "P0", "luma"

    def defaults(self) -> dict[str, Any]:
        return {"sigma": 1.0, "alpha": 0.6}

    def sharpness(self, gray: np.ndarray) -> float:
        return float(cv2.Laplacian(gray, cv2.CV_64F).var() / max(contrast(gray), 1.0) ** 2 * 1e3)

    def diagnose(self, img: Image) -> Diagnosis:
        s = self.sharpness(luma(img))
        reason = "severe_blur" if s < 3 else "mild_blur" if s < 25 else "sharp"
        return Diagnosis(reason == "mild_blur", reason, {"sharpness": s})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if not (0.8 <= float(p["sigma"]) <= 1.5 and 0.3 <= float(p["alpha"]) <= 0.8):
            raise SkipOp("params_out_of_range")
        d = self.diagnose(img)
        if not d.triggered:
            raise SkipOp(d.reason)
        gray = luma(img).astype(np.float32)
        bl = cv2.GaussianBlur(gray, (0, 0), float(p["sigma"]))
        out = np.clip(gray + float(p["alpha"]) * (gray - bl), 0, 255).astype(np.uint8)
        return self.make(
            sha(img),
            p,
            seed,
            out,
            quality_before={"sharpness": d.metrics["sharpness"]},
            quality_after={"sharpness": self.sharpness(out)},
        )


class MotionDeblur(Operator):
    """CV13 (P2): disabled-by-contract experimental deconvolution; apply() refuses."""

    op_id, name, priority, experimental = "CV13", "motion_deblur", "P2", True

    def diagnose(self, img: Image) -> Diagnosis:
        return Diagnosis(False, "experimental_disabled", {})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:  # pragma: no cover
        raise SkipOp("experimental_disabled")


def sauvola(gray: np.ndarray, win: int, k: float = 0.2, r: float = 128.0) -> np.ndarray:
    g = gray.astype(np.float64)
    mean = cv2.boxFilter(g, -1, (win, win), borderType=cv2.BORDER_REFLECT)
    sq = cv2.boxFilter(g * g, -1, (win, win), borderType=cv2.BORDER_REFLECT)
    std = np.sqrt(np.maximum(sq - mean * mean, 0))
    t = mean * (1 + k * (std / r - 1))
    return np.where(g > t, 255, 0).astype(np.uint8)


class Binarize(Operator):
    """CV14: Otsu / adaptive Gaussian / Sauvola binary views; block size scales with text height."""

    op_id, name, priority, view = "CV14", "binarize", "P0", "binary"

    def defaults(self) -> dict[str, Any]:
        return {"method": "adaptive"}

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        colourful = (
            img.ndim == 3 and float(cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2HSV)[:, :, 1].mean()) > 40
        )
        return Diagnosis(
            not colourful,
            "colour_kept" if colourful else "binary_view_available",
            {"text_height": text_height(gray)},
        )

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        th = text_height(gray)
        if th is None:
            raise SkipOp("no_text_scale")
        block = odd(max(31.0, th * 3))
        if min(gray.shape) < block:
            raise SkipOp("roi_smaller_than_block")
        m = p["method"]
        if m == "otsu":
            _, out = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        elif m == "adaptive":
            out = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 10
            )
        elif m == "sauvola":
            out = sauvola(gray, block)
        else:
            raise SkipOp("unknown_method")
        return self.make(sha(img), {**p, "block": block}, seed, out)


class Polarity(Operator):
    """CV15: region-wise inversion for white-on-black blocks; mixed pages invert only dark regions."""

    op_id, name, priority, view = "CV15", "polarity", "P0", "luma"
    TILE = 64

    def dark_tiles(self, gray: np.ndarray) -> np.ndarray:
        h, w = gray.shape
        t = self.TILE
        m = np.zeros_like(gray, bool)
        for y in range(0, h, t):
            for x in range(0, w, t):
                blk = gray[y : y + t, x : x + t]
                if float(np.median(blk)) < 90 and float(np.percentile(blk, 98)) > 160:
                    m[y : y + t, x : x + t] = True
        return m

    def diagnose(self, img: Image) -> Diagnosis:
        f = float(self.dark_tiles(luma(img)).mean())
        return Diagnosis(f > 0.02, "inverted_regions" if f > 0.02 else "normal", {"inverted_fraction": f})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        m = self.dark_tiles(gray)
        if m.mean() <= 0.02:
            raise SkipOp("normal_polarity")
        out = gray.copy()
        out[m] = 255 - gray[m]
        return self.make(sha(img), p, seed, out, annotations={"inverted_fraction": float(m.mean())})


class Morphology(Operator):
    """CV16: one small-kernel morphology op per candidate (open/close/erode/dilate), never chained."""

    op_id, name, priority, view = "CV16", "morphology", "P1", "luma"

    def defaults(self) -> dict[str, Any]:
        return {"op": "close", "k": 2}

    def stroke(self, gray: np.ndarray) -> float | None:
        m = ink_mask(gray).astype(np.uint8)
        if m.sum() < 200:
            return None
        dt = cv2.distanceTransform(m, cv2.DIST_L2, 3)
        skel = dt[(dt > 0) & (dt >= cv2.dilate(dt, np.ones((3, 3), np.uint8)))]
        return float(np.median(skel) * 2) if skel.size else None

    def diagnose(self, img: Image) -> Diagnosis:
        gray = luma(img)
        s, th = self.stroke(gray), text_height(gray)
        if s is None or th is None:
            return Diagnosis(False, "no_strokes", {"stroke": s})
        r = s / th
        reason = "thin_or_broken" if r < 0.06 else "thick_or_merged" if r > 0.3 else "normal"
        return Diagnosis(reason != "normal", reason, {"stroke": s, "stroke_ratio": r})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        ops = {
            "open": cv2.MORPH_OPEN,
            "close": cv2.MORPH_CLOSE,
            "erode": cv2.MORPH_ERODE,
            "dilate": cv2.MORPH_DILATE,
        }
        if p["op"] not in ops or int(p["k"]) not in (2, 3):
            raise SkipOp("unsupported_morphology")
        gray = luma(img)
        k = np.ones((int(p["k"]), int(p["k"])), np.uint8)
        # Ink is dark: operate on the inverted image so "dilate" thickens strokes.
        out = u8(255 - np.asarray(cv2.morphologyEx(255 - gray, ops[p["op"]], k)))
        n0 = cv2.connectedComponents(ink_mask(gray).astype(np.uint8))[0]
        n1 = cv2.connectedComponents(ink_mask(out).astype(np.uint8))[0]
        return self.make(
            sha(img),
            p,
            seed,
            out,
            quality_before={"components": float(n0)},
            quality_after={"components": float(n1)},
        )


def red_mask(img: Image) -> np.ndarray:
    hsv = cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2HSV)
    a = cv2.inRange(hsv, (0, 70, 50), (10, 255, 255))
    b = cv2.inRange(hsv, (170, 70, 50), (179, 255, 255))
    m: np.ndarray = (np.asarray(a) | np.asarray(b)) > 0
    return m


class RedStamp(Operator):
    """CV17: red seal separation — seal layer kept intact; text view from the red channel (no inpaint)."""

    op_id, name, priority, view = "CV17", "red_stamp", "P0", "luma"

    def diagnose(self, img: Image) -> Diagnosis:
        if img.ndim != 3:
            return Diagnosis(False, "grayscale_input", {})
        f = float(red_mask(img).mean())
        return Diagnosis(f > 0.002, "red_seal" if f > 0.002 else "none", {"red_fraction": f})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if img.ndim != 3:
            raise SkipOp("grayscale_input")
        m = red_mask(img)
        if m.mean() <= 0.002:
            raise SkipOp("no_red")
        text_view = np.ascontiguousarray(img[:, :, 2])
        seal = np.where(m[:, :, None], img[:, :, :3], 255).astype(np.uint8)
        return self.make(
            sha(img),
            p,
            seed,
            text_view,
            layers={"seal": seal, "seal_mask": (m * 255).astype(np.uint8)},
            annotations={"seal_content": "kept_as_layer", "overlap_inpainted": False},
        )


class ColorLayers(Operator):
    """CV18: chromatic ink clustering → per-colour layers; black text view suppresses coloured ink."""

    op_id, name, priority, view = "CV18", "color_layers", "P1", "luma"

    def chroma(self, img: Image) -> np.ndarray:
        lab = cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2LAB).astype(np.float32)
        return np.hypot(lab[:, :, 1] - 128, lab[:, :, 2] - 128)

    def diagnose(self, img: Image) -> Diagnosis:
        if img.ndim != 3:
            return Diagnosis(False, "grayscale_input", {})
        f = float((self.chroma(img) > 25).mean())
        return Diagnosis(f > 0.002, "chromatic_ink" if f > 0.002 else "achromatic", {"chromatic_fraction": f})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        if img.ndim != 3:
            raise SkipOp("grayscale_input")
        mask = self.chroma(img) > 25
        if mask.mean() <= 0.002:
            raise SkipOp("achromatic")
        pix = img[:, :, :3][mask].astype(np.float32)
        k = int(min(3, max(1, len(pix) // 500)))
        crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0)
        cv2.setRNGSeed(seed)
        _, labels, centres = cv2.kmeans(pix, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)  # type: ignore[call-overload]
        layers: dict[str, Image] = {}
        idx = np.argwhere(mask)
        for c in range(k):
            lay = np.full_like(img[:, :, :3], 255)
            sel = idx[labels[:, 0] == c]
            lay[sel[:, 0], sel[:, 1]] = img[:, :, :3][sel[:, 0], sel[:, 1]]
            layers[f"color_{c}"] = lay
        text_view = luma(img).copy()
        text_view[mask] = np.max(img[:, :, :3], axis=2)[mask]
        return self.make(
            sha(img),
            p,
            seed,
            text_view,
            layers=layers,
            annotations={"centres_bgr": centres.astype(int).tolist()},
        )


class WatermarkLayer(Operator):
    """CV19: mid-tone large-stroke watermark as its own layer; text view clips that tone band."""

    op_id, name, priority, view = "CV19", "watermark_layer", "P1", "luma"

    def band(self, gray: np.ndarray) -> tuple[np.ndarray, float, float]:
        paper = float(np.percentile(gray, 90))
        ink = float(np.percentile(gray, 1))
        lo, hi = ink + 0.5 * (paper - ink), paper - 12
        m = (gray > lo) & (gray < hi)
        core = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        rim = cv2.dilate(core, np.ones((5, 5), np.uint8)) > 0
        return rim & (gray > lo) & (gray < paper), lo, hi

    def diagnose(self, img: Image) -> Diagnosis:
        m, _, _ = self.band(luma(img))
        f = float(m.mean())
        return Diagnosis(f > 0.01, "watermark_band" if f > 0.01 else "none", {"band_fraction": f})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        m, lo, hi = self.band(gray)
        if m.mean() <= 0.01:
            raise SkipOp("no_watermark")
        out = gray.copy()
        out[m] = 255
        return self.make(
            sha(img),
            p,
            seed,
            out,
            layers={"watermark": np.where(m, gray, 255).astype(np.uint8)},
            annotations={"band": [lo, hi], "occluded_text": "flag_if_overlap"},
        )


class BleedThrough(Operator):
    """CV20: removes only very faint background marks; weak but real text and seals are kept."""

    op_id, name, priority, view = "CV20", "bleed_through", "P1", "luma"
    FAINT = 165

    def faint(self, gray: np.ndarray) -> np.ndarray:
        paper = float(np.percentile(gray, 90))
        # Anti-aliased rims of real strokes are not marks: exclude a halo around genuine ink.
        ink = cv2.dilate((gray < 150).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
        return (gray >= self.FAINT) & (gray < paper - 15) & ~ink

    def diagnose(self, img: Image) -> Diagnosis:
        f = float(self.faint(luma(img)).mean())
        return Diagnosis(f > 0.005, "faint_marks" if f > 0.005 else "clean", {"faint_fraction": f})

    def _apply(self, img: Image, p: dict[str, Any], seed: int) -> Variant:
        gray = luma(img)
        m = self.faint(gray)
        if m.mean() <= 0.005:
            raise SkipOp("clean")
        if img.ndim == 3:
            m &= ~red_mask(img)
        out = gray.copy()
        out[m] = 255
        severe = float(m.mean()) > 0.2
        return self.make(
            sha(img),
            p,
            seed,
            out,
            layers={"removed": (m * 255).astype(np.uint8)},
            warning="severe_occlusion_review" if severe else None,
        )
