"""Development-only tile experiment. Never modifies a document revision or trusts ground truth at OCR time."""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from omniocr.cv.geometry_ops import plan_tiles
from omniocr.cv.structure import LinedTable
from omniocr.domain.table_grid import TableGrid
from omniocr.engines.base import EngineError, PageInput, RawObservation
from omniocr.engines.tesseract import TesseractCliProvider
from omniocr.layout.ruled_tables import detect_ruled_tables

Box = tuple[int, int, int, int]
TILE = 1536
OVERLAP = 0.15
MAX_CALLS = 12


@dataclass(frozen=True)
class Line:
    box: Box
    text: str
    tile: int
    clipped: bool = False


def _shared(a: Box, b: Box) -> float:
    width = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    height = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = min((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in (a, b))
    return width * height / area if area else 0.0


def merge(lines: list[Line]) -> tuple[list[Line], list[Line], list[Line]]:
    """Full readings beat boundary fragments. Never deduplicate identical text at different locations."""
    selected: list[Line] = []
    duplicates: list[Line] = []
    uncertain: list[Line] = []
    if len(lines) > 2500:
        raise ValueError("line limit exceeded")
    for item in sorted(lines, key=lambda v: (v.clipped, -len(v.text), v.tile)):
        other = next((x for x in selected if x.tile != item.tile and _shared(x.box, item.box) >= 0.7), None)
        if not other:
            selected.append(item)
            if item.clipped:
                uncertain.append(item)
        elif other.text == item.text or (item.clipped and item.text in other.text):
            duplicates.append(item)
        else:
            uncertain.append(item)
    return sorted(selected, key=lambda v: (v.box[1], v.box[0])), duplicates, uncertain


def project(obs: RawObservation, box: Box, page: tuple[int, int], tile: int) -> Line | None:
    if obs.granularity != "line" or not obs.polygon:
        return None
    x, y, r, b = box
    xs, ys = zip(*obs.polygon, strict=True)
    left, top, right, bottom = round(min(xs)) + x, round(min(ys)) + y, round(max(xs)) + x, round(max(ys)) + y
    if not (x <= left < right <= r and y <= top < bottom <= b):
        raise ValueError("out-of-domain tile box")
    clipped = (
        (x > 0 and left <= x + 3)
        or (y > 0 and top <= y + 3)
        or (r < page[0] and right >= r - 3)
        or (b < page[1] and bottom >= b - 3)
    )
    return Line((left, top, right, bottom), obs.text, tile, clipped)


def _table_cells(grid: TableGrid, observations: list[RawObservation], box: Box) -> tuple[list[str], int]:
    """Only assign a word when exactly one measured cell contains its centroid."""
    values: list[list[str]] = [[] for _ in grid.cells]
    unresolved = 0
    for o in observations:
        if o.granularity != "word" or not o.polygon:
            continue
        xs, ys = zip(*o.polygon, strict=True)
        x, y = (min(xs) + max(xs)) / 2 + box[0], (min(ys) + max(ys)) / 2 + box[1]
        owners = [
            i for i, c in enumerate(grid.cells) if c.box[0] <= x < c.box[2] and c.box[1] <= y < c.box[3]
        ]
        if len(owners) != 1:
            unresolved += 1
            continue
        values[owners[0]].append(o.text)
    return ["".join(v) for v in values], unresolved


def experiment(base: Path, high: Path, mixed: bool) -> dict[str, Any]:
    """Replay the paired 200/300 DPI synthetic images. Inputs must already have verified digests."""
    low = cv2.imread(str(base), cv2.IMREAD_GRAYSCALE)
    image = cv2.imread(str(high), cv2.IMREAD_COLOR)
    if low is None or image is None:
        raise ValueError("missing paired raster")
    h, w = image.shape[:2]
    if max(abs(w - low.shape[1] * 1.5), abs(h - low.shape[0] * 1.5)) > 1 or h * w > 25_000_000:
        raise ValueError("unpaired page")
    grids = [g.scaled(2 / 3) for g in detect_ruled_tables(low.astype(np.uint8, copy=False))]
    digest = hashlib.sha256(high.read_bytes()).hexdigest()
    pieces = plan_tiles(w, h, TILE, OVERLAP)
    if len(pieces) + len(grids) > MAX_CALLS:
        raise ValueError("page call budget")
    lines = []
    receipts = []
    # Mask whole grids on a working copy and recognise each as one unit across tile boundaries.
    body = image.copy()
    tables = []
    for g in grids:
        x, y, r, b = g.box
        body[max(0, y - 6) : b + 6, max(0, x - 6) : r + 6] = 255
        tables.append((max(0, x - 10), max(0, y - 10), min(w, r + 10), min(h, b + 10)))
    with tempfile.TemporaryDirectory() as tmp:
        for i, box in enumerate(pieces + tables):
            x, y, r, b = box
            grid = grids[i - len(pieces)] if i >= len(pieces) else None
            part = (image if grid else body)[y:b, x:r].copy()
            record: dict[str, Any] = {"box": box, "mode": "table" if grid else "tile", "status": "skipped"}
            receipts.append(record)
            if not grid and np.min(part) > 245:
                continue
            if grid:
                layer = LinedTable().apply(part)
                if layer.image is not None:
                    part = layer.layers["text_without_rules"]
                    record["rules_removed"] = True
            tile = Path(tmp) / f"tile{i}.png"
            if not cv2.imwrite(str(tile), part):
                raise OSError("tile encoding")
            provider = TesseractCliProvider(psm=6 if grid else 4)
            pin = PageInput(
                tile,
                r - x,
                b - y,
                300,
                0,
                digest,
                "chi_sim",
                roi=box,
                page_size=(w, h),
                mixed_contract_spacing=mixed,
            )
            try:
                result = provider.recognize(pin, 20)
            except EngineError as exc:
                record.update(status="failed", code=exc.code.value)
                continue
            record.update(status="ok", input_sha256=hashlib.sha256(tile.read_bytes()).hexdigest())
            if grid:
                cells, unowned = _table_cells(grid, result.observations, box)
                record.update(cells=len(cells), unowned=unowned, unread=cells.count(""))
                lines.append(Line(grid.box, "\n".join(cells), i))
            else:
                lines.extend(v for o in result.observations if (v := project(o, box, (w, h), i)))
    selected, duplicates, uncertain = merge(lines)
    return {
        "text": "\n".join(v.text for v in selected),
        "regions": receipts,
        "candidates": [vars(v) for v in lines],
        "duplicates": len(duplicates),
        "uncertain": len(uncertain),
        "calls": sum(r["status"] != "skipped" for r in receipts),
        "failed": sum(r["status"] == "failed" for r in receipts),
    }
