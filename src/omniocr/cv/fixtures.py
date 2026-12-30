"""Deterministic synthetic pages and degradations for operator fixtures (FR-19.3 subset, dev only).

Pages are drawn with OpenCV Hershey fonts (Latin) so the fixtures need no external font. Every
degradation returns the degraded image and, where geometry changes, the forward 3x3 matrix that maps
clean-page coordinates into the degraded image so tests can check back-projection against known anchors.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np
from numpy.typing import NDArray

from omniocr.cv.base import u8

U8 = NDArray[np.uint8]

WORDS = [
    "invoice",
    "total",
    "amount",
    "12.50",
    "tax",
    "0.75",
    "date",
    "2026-01-31",
    "contract",
    "HT-2041",
    "paid",
    "due",
    "net",
    "qty",
]


@dataclass(frozen=True)
class Page:
    image: U8
    boxes: list[tuple[int, int, int, int]]
    texts: list[str]


def text_page(w: int = 800, h: int = 1000, lines: int = 14, seed: int = 0, scale: float = 0.9) -> Page:
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), 255, np.uint8)
    boxes, texts = [], []
    y = 70
    for _ in range(lines):
        words = [WORDS[int(i)] for i in rng.integers(0, len(WORDS), 5)]
        t = " ".join(words)
        (tw, th), base = cv2.getTextSize(t, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
        x = 60
        cv2.putText(img, t, (x, y), cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), 2, cv2.LINE_AA)
        boxes.append((x, y - th, x + tw, y + base))
        texts.append(t)
        y += int(th * 2.2)
        if y > h - 60:
            break
    return Page(img, boxes, texts)


ANCHOR = 12  # half side of the solid anchor squares


def with_anchors(img: U8) -> tuple[U8, list[tuple[float, float]]]:
    """Stamp four solid squares (independent anchors, FR-24.1) near the corners; returns centres."""
    out = img.copy()
    h, w = out.shape[:2]
    pts = [(40.0, 34.0), (w - 44.0, 30.0), (w - 40.0, h - 36.0), (36.0, h - 40.0)]
    for x, y in pts:
        cv2.rectangle(
            out, (int(x) - ANCHOR, int(y) - ANCHOR), (int(x) + ANCHOR - 1, int(y) + ANCHOR - 1), (0, 0, 0), -1
        )
    return out, [(x - 0.5, y - 0.5) for x, y in pts]


def anchor_page(w: int = 600, h: int = 800) -> tuple[U8, list[tuple[float, float]]]:
    return with_anchors(np.full((h, w, 3), 255, np.uint8))


def find_squares(img: U8, scale: float = 1.0) -> list[tuple[float, float]]:
    """Centres of solid, roughly square blobs of anchor size (text glyphs are not solid)."""
    gray = img if img.ndim == 2 else cv2.cvtColor(img[:, :, :3], cv2.COLOR_BGR2GRAY)
    _, m = cv2.threshold(gray, 100, 255, cv2.THRESH_BINARY_INV)
    n, _, stats, cents = cv2.connectedComponentsWithStats(m)
    side = 2 * ANCHOR * scale
    out = []
    for i in range(1, n):
        x, y, w, h, a = stats[i]
        if 0.5 * side * side <= a <= 2.2 * side * side and a / float(w * h) > 0.55 and 0.5 < w / h < 2:
            out.append((float(cents[i][0]), float(cents[i][1])))
    return out


def match(found: list[tuple[float, float]], truth: list[tuple[float, float]]) -> float:
    """Max distance from each truth anchor to its nearest found anchor (inf if none found)."""
    if not found:
        return float("inf")
    return max(min(math.dist(t, f) for f in found) for t in truth)


# ------------------------------------------------------------------ geometric degradations


def rotate_bound(img: U8, deg: float, border: int = 255) -> tuple[U8, NDArray[np.float64]]:
    h, w = img.shape[:2]
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    nw, nh = int(math.ceil(abs(w * c) + abs(h * s))), int(math.ceil(abs(w * s) + abs(h * c)))
    m = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    m[0, 2] += nw / 2 - w / 2
    m[1, 2] += nh / 2 - h / 2
    out = cv2.warpAffine(img, m, (nw, nh), flags=cv2.INTER_LINEAR, borderValue=(border,) * 3)
    return u8(out), np.vstack([m, [0, 0, 1]])


def perspective(img: U8, inset: float = 0.12, seed: int = 0) -> tuple[U8, NDArray[np.float64]]:
    """Photograph-like keystone: the page quad is placed on a darker desk background."""
    h, w = img.shape[:2]
    pad = int(0.15 * max(w, h))
    W, H = w + 2 * pad, h + 2 * pad
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    d = inset * w
    dst = np.array(
        [[pad + d, pad], [pad + w - d, pad + 0.04 * h], [pad + w, pad + h], [pad, pad + h - 0.03 * h]],
        dtype=np.float32,
    )
    m = cv2.getPerspectiveTransform(src, dst)
    out = cv2.warpPerspective(img, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=(70, 70, 70))
    return u8(out), np.asarray(m).astype(np.float64)


def curl(img: U8, amp: float = 18.0) -> tuple[U8, NDArray[np.float32], NDArray[np.float32]]:
    """Book-spine curvature: rows bend sinusoidally. Returns the image and the dst->src sampling maps."""
    h, w = img.shape[:2]
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_y = ys + amp * np.sin(np.pi * xs / w).astype(np.float32)
    out = cv2.remap(img, xs, map_y, cv2.INTER_LINEAR, borderValue=(255, 255, 255))
    return u8(out), xs, map_y


def borders(img: U8, px: int = 40) -> U8:
    return u8(cv2.copyMakeBorder(img, px, px, px, px, cv2.BORDER_CONSTANT, value=(15, 15, 15)))


def two_pages(a: U8, b: U8, gutter: int = 30) -> U8:
    h = max(a.shape[0], b.shape[0])
    mid = np.full((h, gutter, 3), 200, np.uint8)
    mid[:, gutter // 2 - 2 : gutter // 2 + 2] = 40
    return np.hstack([a[:h], mid, b[:h]])


def anisotropic(img: U8, sx: float = 1.6) -> U8:
    h, w = img.shape[:2]
    return u8(cv2.resize(img, (int(w * sx), h), interpolation=cv2.INTER_LINEAR))


def mirror(img: U8) -> U8:
    return np.ascontiguousarray(img[:, ::-1])


# ------------------------------------------------------------------ photometric degradations


def shadow(img: U8, strength: float = 0.65) -> U8:
    h, w = img.shape[:2]
    g = np.linspace(1.0, 1.0 - strength, w, dtype=np.float32)[None, :, None]
    return u8(np.clip(img.astype(np.float32) * g, 0, 255).astype(np.uint8))


def low_contrast(img: U8, lo: int = 120, hi: int = 190) -> U8:
    f = img.astype(np.float32) / 255.0
    return (lo + f * (hi - lo)).astype(np.uint8)


def dark(img: U8, gamma: float = 2.6, exposure: float = 0.45) -> U8:
    lut = np.array([((i / 255.0) ** gamma) * 255 * exposure for i in range(256)], np.uint8)
    return u8(cv2.LUT(img, lut))


def glare(img: U8, cx: float = 0.5, cy: float = 0.4, r: float = 0.18) -> U8:
    h, w = img.shape[:2]
    out = img.copy()
    cv2.circle(out, (int(cx * w), int(cy * h)), int(r * min(w, h)), (255, 255, 255), -1)
    return out


def salt_pepper(img: U8, amount: float = 0.04, seed: int = 0) -> U8:
    rng = np.random.default_rng(seed)
    out = img.copy()
    m = rng.random(img.shape[:2])
    out[m < amount / 2] = 0
    out[m > 1 - amount / 2] = 255
    return out


def gauss_noise(img: U8, sigma: float = 18.0, seed: int = 0) -> U8:
    rng = np.random.default_rng(seed)
    return np.clip(img.astype(np.float32) + rng.normal(0, sigma, img.shape), 0, 255).astype(np.uint8)


def jpeg(img: U8, q: int = 8) -> U8:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    assert ok
    return u8(cv2.imdecode(buf, cv2.IMREAD_COLOR))


def blur(img: U8, sigma: float = 1.6) -> U8:
    return u8(cv2.GaussianBlur(img, (0, 0), sigma))


def motion_blur(img: U8, length: int = 15) -> U8:
    k = np.zeros((length, length), np.float32)
    k[length // 2, :] = 1.0 / length
    return u8(cv2.filter2D(img, -1, k))


def invert_region(img: U8, frac: float = 0.4) -> U8:
    out = img.copy()
    h = out.shape[0]
    out[: int(h * frac)] = 255 - out[: int(h * frac)]
    return out


def thin_strokes(img: U8) -> U8:
    return u8(cv2.dilate(img, np.ones((2, 2), np.uint8)))


def stamp(
    img: U8, color: tuple[int, int, int] = (40, 40, 220), center: tuple[float, float] = (0.6, 0.25)
) -> U8:
    """Semi-transparent seal (BGR) drawn over text; default red."""
    h, w = img.shape[:2]
    overlay = img.copy()
    c = (int(center[0] * w), int(center[1] * h))
    r = int(0.14 * min(w, h))
    cv2.circle(overlay, c, r, color, 6)
    cv2.putText(overlay, "SEAL CO", (c[0] - r // 2 - 10, c[1] + 8), cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 3)
    return u8(cv2.addWeighted(overlay, 0.75, img, 0.25, 0))


def watermark(img: U8, text: str = "SAMPLE") -> U8:
    h, w = img.shape[:2]
    layer = np.zeros_like(img)
    cv2.putText(layer, text, (w // 8, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 5.0, (90, 90, 90), 14)
    return np.clip(img.astype(np.int16) - (layer.astype(np.int16) * 0.45).astype(np.int16), 0, 255).astype(
        np.uint8
    )


def bleed_through(img: U8, back: U8) -> U8:
    mirrored = back[:, ::-1]
    return np.minimum(img, (255 - (255 - mirrored) * 0.25).astype(np.uint8))


def tiny_text(img: U8, factor: float = 0.35) -> U8:
    h, w = img.shape[:2]
    return u8(cv2.resize(img, (int(w * factor), int(h * factor)), interpolation=cv2.INTER_AREA))


def grid_table(w: int = 700, h: int = 400, rows: int = 5, cols: int = 4) -> U8:
    img = np.full((h, w, 3), 255, np.uint8)
    for r in range(rows + 1):
        y = 20 + r * (h - 40) // rows
        cv2.line(img, (20, y), (w - 20, y), (0, 0, 0), 2)
    for c in range(cols + 1):
        x = 20 + c * (w - 40) // cols
        cv2.line(img, (x, 20), (x, h - 20), (0, 0, 0), 2)
    for r in range(rows):
        for c in range(cols):
            cv2.putText(
                img,
                f"{r}{c}.5",
                (35 + c * (w - 40) // cols, 20 + (r + 1) * (h - 40) // rows - 25),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 0, 0),
                2,
            )
    return img


def moire(img: U8, period: float = 3.2) -> U8:
    h, w = img.shape[:2]
    xs = np.arange(w, dtype=np.float32)
    pattern = (14 * np.sin(2 * np.pi * xs / period))[None, :, None]
    return u8(np.clip(img.astype(np.float32) + pattern, 0, 255).astype(np.uint8))


def occlude(img: U8, box: tuple[float, float, float, float] = (0.3, 0.3, 0.6, 0.45)) -> U8:
    h, w = img.shape[:2]
    out = img.copy()
    cv2.rectangle(
        out, (int(box[0] * w), int(box[1] * h)), (int(box[2] * w), int(box[3] * h)), (30, 30, 30), -1
    )
    return out


def strike(img: U8, boxes: list[tuple[int, int, int, int]]) -> U8:
    out = img.copy()
    for x0, y0, x1, y1 in boxes:
        y = (y0 + y1) // 2
        cv2.line(out, (x0, y), (x1, y), (0, 0, 0), 2)
    return out


def handwriting(img: U8, seed: int = 0, color: tuple[int, int, int] = (160, 60, 20)) -> U8:
    rng = np.random.default_rng(seed)
    out = img.copy()
    h, w = img.shape[:2]
    pts = np.cumsum(rng.normal(0, 9, (40, 2)), axis=0) + [w * 0.55, h * 0.6]
    cv2.polylines(out, [pts.astype(np.int32)], False, color, 3, cv2.LINE_AA)
    return out


def checkboxes(states: list[bool | None], w: int = 500) -> tuple[U8, list[tuple[int, int, int, int]]]:
    h = 60 * len(states) + 40
    img = np.full((h, w, 3), 255, np.uint8)
    boxes = []
    for i, st in enumerate(states):
        x, y = 30, 30 + 60 * i
        cv2.rectangle(img, (x, y), (x + 30, y + 30), (0, 0, 0), 2)
        if st is True:
            cv2.line(img, (x + 8, y + 16), (x + 14, y + 22), (0, 0, 0), 3)
            cv2.line(img, (x + 14, y + 22), (x + 23, y + 9), (0, 0, 0), 3)
        elif st is None:
            cv2.rectangle(img, (x + 8, y + 12), (x + 22, y + 18), (0, 0, 0), -1)
        cv2.putText(img, f"option {i}", (x + 50, y + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 0), 2)
        boxes.append((x, y, x + 31, y + 31))
    return img, boxes
