"""Local print-shape decoder for a single, fixed-pitch CNY row. No numeric input or spell correction."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from omniocr.engines.base import EngineResult, PageInput, RawObservation
from omniocr.intake.sandbox import SandboxError, run_worker

VERSION = "cny-glyph-v1"
# Include common visual confusers so they can win and invalidate the entire observation.
ALPHABET = (
    "合同金额总价款税计大写人民币：（）零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整正"
    "喜什参过抽抬人千百十壶贵贷余两三元未末果日叶千任仰伍一二四五六七八九"
)
CHARS = "".join(dict.fromkeys(ALPHABET))
LABEL = r"(?:(?:合同总金额|合同金额|合同总价|合同价款|金额|价税合计|人民币)?(?:（大写）|大写))"
ROW = re.compile(rf"({LABEL})：((?:人民币)?[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整正]{{3,30}})")
FONTS = (
    ("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
    ("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc", 2),
    ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/System/Library/Fonts/STHeiti Light.ttc", 0),
)
Vector = np.ndarray[tuple[int, ...], np.dtype[np.float32]]
Mask = np.ndarray[tuple[int, ...], np.dtype[np.uint8]]


def _vector(ink: Mask) -> Vector:
    x, y, w, h = cv2.boundingRect(ink)
    tile = cv2.resize(ink[y : y + h, x : x + w], (32, 32), interpolation=cv2.INTER_AREA)
    v = cv2.GaussianBlur(tile, (3, 3), 0).ravel().astype(np.float32)
    return v / max(1.0, float(np.linalg.norm(v)))


@lru_cache(maxsize=1)
def templates() -> tuple[tuple[str, Vector], ...]:
    size = len(CHARS) * 32 * 32 * 4
    try:
        with tempfile.TemporaryDirectory(prefix="omniocr-templates-") as tmp:
            path = Path(tmp) / "masks"
            args = ["cny_templates", str(path)]
            # The sandbox verifies the exact bytes of the reference font before parsing.
            ref = os.environ.get("OMNIOCR_SYNTH_FONT_DIR")
            if ref and not Path(FONTS[0][0]).is_file():
                args.append(str(Path(ref).absolute() / "droid/DroidSansFallbackFull.ttf"))
            info = run_worker(args)
            count = info.get("count")
            if type(count) is not int or not 1 <= count <= len(FONTS) or path.stat().st_size != count * size:
                return ()
            raw = path.read_bytes()
    except (OSError, SandboxError):
        return ()
    banks = []
    for offset in range(0, len(raw), size):
        block = raw[offset : offset + size]
        matrix = np.frombuffer(block, dtype=np.float32).reshape(len(CHARS), 1024)
        banks.append((hashlib.sha256(block).hexdigest(), matrix))
    return tuple(banks)


def fingerprint() -> str:
    return hashlib.sha256((VERSION + CHARS + "".join(d for d, _ in templates())).encode()).hexdigest()


def _tiles(ink: Mask, count: int) -> Vector | None:
    h, w = ink.shape
    pitch = w / count
    radius = max(1, round(pitch * 0.06))
    density = np.count_nonzero(ink, axis=0)
    left = 0
    vectors = []
    for pos in range(1, count + 1):
        right = w
        if pos < count:
            target = round(pitch * pos)
            right = min(
                range(target - radius, target + radius + 1),
                key=lambda i: (int(density[i - 1]) + int(density[i]), abs(i - target)),
            )
            if int(density[right - 1]) + int(density[right]) > 0.24 * h:
                return None
        tile = ink[:, left:right]
        x, y, width, height = cv2.boundingRect(tile)
        if height < 0.38 * h or width < 0.05 * pitch:
            return None
        vectors.append(_vector(tile))
        left = right
    return np.stack(vectors)


def read(gray: Mask) -> tuple[str, tuple[int, int, int, int], str, float, float] | None:
    if gray.ndim != 2 or gray.size > 2_000_000 or min(gray.shape) < 18:
        return None
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    x, y, w, h = cv2.boundingRect(binary)
    if (
        not 21 <= h <= 240
        or not 5 * h <= w <= 48 * h
        or min(x, y, gray.shape[1] - x - w, gray.shape[0] - y - h) < 1
    ):
        return None
    region = binary[y : y + h, x : x + w].astype(np.uint8, copy=False)
    readings: dict[str, tuple[str, float, float]] = {}
    for n in range(max(6, int(w / h * 0.76)), min(44, int(w / h * 1.06)) + 1):
        tiles = _tiles(region, n)
        if tiles is None:
            continue
        for digest, matrix in templates():
            scores = np.einsum("ik,jk->ij", tiles, matrix)
            best = scores.argmax(axis=1)
            line = "".join(CHARS[i] for i in best)
            if not ROW.fullmatch(line):
                continue
            ranked = np.sort(scores, axis=1)
            floor = float(np.min(ranked[:, -1]))
            margin = float(np.min(ranked[:, -1] - ranked[:, -2]))
            if floor < 0.82 or margin < 0.045:
                continue
            if line not in readings or floor > readings[line][1]:
                readings[line] = (digest, floor, margin)
    if len(readings) != 1:
        return None
    line, (digest, floor, margin) = next(iter(readings.items()))
    return line, (x, y, x + w, y + h), digest, floor, margin


def recognize(page: PageInput) -> EngineResult:
    gray = cv2.imread(str(page.image_path), cv2.IMREAD_GRAYSCALE)
    result = (
        read(gray.astype(np.uint8, copy=False))
        if gray is not None and gray.shape == (page.height_px, page.width_px)
        else None
    )
    observations = []
    raw: dict[str, object] = dict(method=VERSION, bank=fingerprint(), outcome="abstain")
    if result:
        line, (x, y, r, b), digest, floor, margin = result
        observations.append(RawObservation("line", line, [(x, y), (r, y), (r, b), (x, b)]))
        raw.update(
            outcome="observed", text=line, box=[x, y, r, b], template=digest, min_cosine=floor, min_gap=margin
        )
    return EngineResult(
        "E09",
        VERSION,
        observations,
        json.dumps(raw, sort_keys=True).encode(),
        "application/json",
        "offline_real",
        model=fingerprint(),
        backend=VERSION,
        lineage="local-print-shapes",
        input_variant=page.input_variant,
    )
