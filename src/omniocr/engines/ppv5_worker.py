"""Pinned PP-OCRv5 Mobile CPU inference in a short-lived, isolated interpreter."""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

# RapidAI/RapidOCR v3.10.0, Chinese mobile ONNX exports with embedded vocabulary.
DIGESTS = {
    "det": "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    "rec": "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5",
}
RUNTIME = "1.32.0"
MAX_LINES = 512
MAX_PIXELS = 25_000_000
MAX_WIDTH = 2048


def model_bytes(root: Path, task: str) -> bytes:
    path = root / f"ch_PP-OCRv5_{task}_mobile.onnx"
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing model")
    with path.open("rb") as f:
        data = f.read(20 * 1024**2)
    if hashlib.sha256(data).hexdigest() != DIGESTS[task]:
        raise ValueError("unexpected model digest")
    return data


def detect(image: np.ndarray, model: Any, *, band: bool = False) -> list[np.ndarray]:
    """DB text map to quadrilaterals in original render pixels."""
    h, w = image.shape[:2]
    scale = min((3072 if band else 1536) / max(h, w), 1.0)
    dw, dh = (max(32, round(d * scale / 32) * 32) for d in (w, h))
    small = cv2.resize(image, (dw, dh), interpolation=cv2.INTER_LINEAR)
    pixels = small.astype(np.float32) / 255.0
    pixels -= np.array([0.485, 0.456, 0.406], np.float32)
    pixels /= np.array([0.229, 0.224, 0.225], np.float32)
    prob = model.run(None, {"x": pixels.transpose(2, 0, 1)[None]})[0]
    if prob.shape != (1, 1, dh, dw) or not np.isfinite(prob).all():
        raise ValueError("unexpected detection map")
    bitmap = prob[0, 0]
    contours, _ = cv2.findContours((bitmap > 0.3).astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) > 4096:
        raise OverflowError("too many contours")
    boxes = []
    for contour in contours:
        (cx, cy), (a, b), angle = cv2.minAreaRect(contour)
        if min(a, b) < 3:
            continue
        x, y, tw, th = cv2.boundingRect(contour)
        mask = np.zeros((th, tw), np.uint8)
        cv2.drawContours(mask, [contour], 0, 1, -1, offset=(-x, -y))
        if cv2.mean(bitmap[y : y + th, x : x + tw], mask)[0] < 0.55:
            continue
        margin = 1.5 * a * b / (2 * (a + b))
        points = cv2.boxPoints(((cx, cy), (a + 2 * margin, b + 2 * margin), angle))
        points[:, 0] = np.clip(points[:, 0] * (w / dw), 0, w - 1)
        points[:, 1] = np.clip(points[:, 1] * (h / dh), 0, h - 1)
        # Order the two left vertices and two right vertices independently.
        left, right = np.split(points[np.argsort(points[:, 0])], 2)
        tl, bl = left[np.argsort(left[:, 1])]
        tr, br = right[np.argsort(right[:, 1])]
        box = np.array([tl, tr, br, bl], dtype=np.float32)
        if not cv2.isContourConvex(box) or cv2.contourArea(box) < 20:
            continue
        boxes.append(box)
        if len(boxes) > MAX_LINES:
            raise OverflowError("too many lines")
    return sorted(boxes, key=lambda box: (float(box[:, 1].min()), float(box[:, 0].min())))


def rectify(image: np.ndarray, box: np.ndarray) -> np.ndarray:
    width, height = (max(1, float(np.linalg.norm(box[i] - box[0]))) for i in (1, 3))
    if height > width * 1.5:
        box = box[[1, 2, 3, 0]]
        width, height = height, width
    length = min(MAX_WIDTH, max(2, math.ceil(48 * width / height)))
    dst = np.array([[0, 0], [length - 1, 0], [length - 1, 47], [0, 47]], np.float32)
    matrix = cv2.getPerspectiveTransform(box, dst)
    return cv2.warpPerspective(
        image, matrix, (length, 48), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
    )


def decode(row: np.ndarray, vocab: list[str]) -> tuple[str, float] | None:
    """Greedy CTC. Keep the native mean of retained token maxima uncalibrated."""
    if row.ndim != 2 or not row.size or row.shape[1] != len(vocab) or not np.isfinite(row).all():
        raise ValueError("unexpected recognizer output")
    ids = row.argmax(axis=1)
    keep = (ids != 0) & (ids != np.roll(ids, 1))
    keep[0] = ids[0] != 0
    if not keep.any():
        return None
    text = "".join(vocab[i] for i in ids[keep]).strip()
    if not text:
        return None
    score = float(np.mean(row[keep, ids[keep]], dtype=np.float64))
    if not 0 <= score <= 1:
        raise ValueError("invalid token score")
    return text, score


def recognize(image: np.ndarray, boxes: list[np.ndarray], model: Any) -> list[dict[str, Any]]:
    vocab = ["", *model.get_modelmeta().custom_metadata_map["character"].splitlines(), " "]
    if len(vocab) != 18385:
        raise ValueError("missing recognition vocabulary")
    lines = []
    crops = [rectify(image, box) for box in boxes]
    order = sorted(range(len(crops)), key=lambda i: crops[i].shape[1])
    for start in range(0, len(order), 4):
        batch = order[start : start + 4]
        width = max(320, crops[batch[-1]].shape[1])
        tensor = np.zeros((len(batch), 3, 48, width), np.float32)
        for i, k in enumerate(batch):
            crop = crops[k]
            tensor[i, :, :, : crop.shape[1]] = crop.transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
        rows = model.run(None, {"x": tensor})[0]
        for k, row in zip(batch, rows, strict=True):
            if pair := decode(row, vocab):
                lines.append((k, {"text": pair[0], "score": pair[1], "polygon": boxes[k].tolist()}))
    return [line for _, line in sorted(lines, key=lambda entry: entry[0])]


def main() -> None:
    from importlib import import_module

    ort = import_module("onnxruntime")

    root = Path(sys.argv[1])
    cv2.setNumThreads(1)
    cv2.ocl.setUseOpenCL(False)
    w, h = map(int, sys.argv[3:5])
    if ort.__version__ != RUNTIME or min(w, h) < 1 or w * h > MAX_PIXELS:
        raise ValueError("invalid runtime or raster")
    image = cv2.imread(sys.argv[2], cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
    if image is None or image.shape != (h, w, 3):
        raise ValueError("image dimensions differ")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False

    def session(task: str) -> Any:
        return ort.InferenceSession(model_bytes(root, task), options, providers=["CPUExecutionProvider"])

    band = sys.argv[5] == "band"
    if band and w * h > 4_500_000:
        raise ValueError("oversize region")
    boxes = detect(image, session("det"), band=band)
    lines = recognize(image, boxes, session("rec"))
    print(
        json.dumps(
            {"models": DIGESTS, "runtime": RUNTIME, "lines": lines}, ensure_ascii=False, allow_nan=False
        )
    )


if __name__ == "__main__":
    try:
        main()
    except OverflowError:
        sys.exit(4)
