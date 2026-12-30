"""Opt-in, isolated CPU provider for MinerU 4.4.6 Basic. No HTTP transport."""

from __future__ import annotations

import html
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from omniocr.engines.base import (
    Capability,
    EngineError,
    EngineErrorCode,
    EngineResult,
    HealthReport,
    HealthState,
    PageInput,
    ProviderCapabilities,
    RawObservation,
    VisualRegion,
)
from omniocr.engines.mineru import MAX_BYTES, _Table
from omniocr.engines.mineru4_weights import FILES, REPOSITORY, REVISION, verify_models

_SERIAL = threading.Lock()
_LIMIT = 6 * 1024**3
_VERSION = "4.4.6/basic-onnx/" + REVISION[:12] + "/regions-4"


_THUMBNAIL = re.compile(
    r'(<td(?: (?:rowspan|colspan)="[1-9][0-9]*"){0,2}>)([^<]*+)'
    r'<img src="data:image/jpeg;base64,[a-zA-Z0-9+/]++={0,2}"/>([^<]*+)(?=</td>)'
)


def _cell_text(match: re.Match[str]) -> str:
    """Discard an inline thumbnail without fetching it or joining text across it."""
    tag, before, after = match.groups()
    gap = ""
    if before.strip() and after.strip():
        # Keep split amounts and identifiers out of the numeric stream. For
        # labels retain the Unicode object replacement character at the image.
        if any(c.isnumeric() for c in html.unescape(before) + html.unescape(after)):
            raise ValueError("ambiguous number across inline image")
        gap = "\ufffc"
    return tag + before + gap + after


def _box(block: dict[str, Any], page: PageInput) -> list[tuple[float, float]]:
    coords = block["bbox"]
    if (
        not isinstance(coords, list)
        or len(coords) != 4
        or not all(type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1 for v in coords)
    ):
        raise ValueError("invalid normalized box")
    x, y, r, b = coords
    if x >= r or y >= b:
        raise ValueError("empty box")
    return [(a * page.width_px, c * page.height_px) for a, c in ((x, y), (r, y), (r, b), (x, b))]


def _seal_reading(block: dict[str, Any]) -> str | None:
    # The pinned Basic OCR worker disables image analysis. Only its dedicated
    # seal body at the same envelope can supply a region-level OCR candidate.
    parts = block.get("content")
    if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
        return None
    body = parts[0]
    if body.get("type") != "image_body" or body.get("bbox") != block["bbox"]:
        return None
    value = body.get("content")
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        return None
    if any(not c.isprintable() and c != "\n" for c in value) or re.search(
        r"[<>/\\]|(?:data|file|javascript):", value, re.I
    ):
        return None
    return value


def _visuals(block: dict[str, Any], page: PageInput, regions: list[VisualRegion]) -> None:
    # Never retain thumbnails, paths or generated image descriptions. Keep the
    # image envelope as the ground truth for the whole figure, not a data point.
    def box(item: dict[str, Any]) -> tuple[float, float, float, float]:
        points = _box(item, page)
        return (*points[0], *points[2])

    parent = len(regions)
    if parent >= 512:
        raise ValueError("too many visual regions")
    chart = block["type"] == "chart"
    if not chart and block.get("sub_type") == "seal":
        regions.append(VisualRegion(kind="stamp", box=box(block), seal_ocr=_seal_reading(block)))
        return
    regions.append(VisualRegion(kind="figure", box=box(block), is_chart=chart))
    children = block.get("content")
    if not isinstance(children, list):
        return
    caption_type = "chart_caption" if chart else "image_caption"
    for child in children:
        if not isinstance(child, dict) or child.get("type") != caption_type:
            continue
        spans = child.get("content")
        if not isinstance(spans, list) or not all(
            isinstance(s, dict) and s.get("type") == "text" and isinstance(s.get("content"), str)
            for s in spans
        ):
            continue
        value = "".join(s["content"] for s in spans)
        if value.strip() and len(value) <= 2048:
            if len(regions) >= 512:
                raise ValueError("too many visual regions")
            regions.append(VisualRegion(kind="caption", box=box(child), text=value, parent=parent))


def observations(
    raw: bytes, page: PageInput, *, regions: list[VisualRegion] | None = None
) -> list[RawObservation]:
    if len(raw) > MAX_BYTES:
        raise EngineError(EngineErrorCode.TRUNCATED)
    items: list[RawObservation] = []
    detected: list[VisualRegion] = []

    def visit(block: dict[str, Any], depth: int = 0) -> None:
        if depth > 8 or len(items) > 10000:
            raise ValueError("too many blocks")
        kind = block["type"]
        content = block.get("content")
        if kind in ("table", "list", "index"):
            if not isinstance(content, list):
                raise ValueError("invalid group")
            for child in content:
                visit(child, depth + 1)
        elif kind in ("image", "chart"):
            _visuals(block, page, detected)
        elif kind == "table_body":
            if not isinstance(content, str):
                raise ValueError("invalid table")
            if len(content) > 256000:
                raise ValueError("table size")
            cells = _Table().grid(_THUMBNAIL.sub(_cell_text, content))
            parent = len(items)
            items.append(RawObservation("block", "\n".join(c["text"] for c in cells), _box(block, page)))
            for c in cells:
                items.append(
                    RawObservation(
                        "cell",
                        c["text"],
                        None,
                        parent_index=parent,
                        cell_position=(c["row"], c["col"], c["row_span"], c["col_span"]),
                    )
                )
        elif kind in (
            "text",
            "doc_title",
            "paragraph_title",
            "ref_text",
            "table_caption",
            "table_footnote",
            "header",
            "footer",
            "page_number",
        ):
            if not isinstance(content, list) or any(s["type"] != "text" for s in content):
                return
            text = "".join(s["content"] for s in content)
            if text.strip():
                items.append(RawObservation("block", text, _box(block, page)))
        elif kind == "equation" and isinstance(content, str) and content.strip():
            items.append(RawObservation("block", content, _box(block, page)))

    try:
        data = json.loads(raw)
        if type(data["page_idx"]) is not int or data["page_idx"] != 0 or not isinstance(data["blocks"], list):
            raise ValueError("wrong page")
        for block in data["blocks"]:
            visit(block)
        if data["blocks"] and not items and (regions is None or not detected):
            raise EngineError(EngineErrorCode.UNSUPPORTED)
    except (KeyError, ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise EngineError(EngineErrorCode.MALFORMED, "invalid MinerU blocks") from exc
    if regions is not None:
        regions.extend(detected)
    return items


class MinerU4:
    engine_id = "E01"

    def __init__(self, root: Path, python: Path):
        import psutil

        self._ps = psutil
        self.root = root.resolve()
        self.python = python.absolute()  # Keep venv launcher symlinks intact.
        if not self.python.is_file() or not os.access(self.python, os.X_OK):
            raise ValueError("Missing MinerU environment")
        self._verified = self._snapshot()
        verify_models(self.root)
        self._require_unchanged()
        self._check_version()

    def _snapshot(self) -> tuple[tuple[int, ...], ...]:
        # Local trusted model store. Detect remounts, replacements and writes,
        # including same-size changes, without rereading 858 MB on every page.
        records = []
        for name in FILES:
            info = (self.root / REPOSITORY / name).stat()
            records.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        return tuple(records)

    def _require_unchanged(self) -> None:
        if self._snapshot() != self._verified:
            raise ValueError("MinerU assets changed; restart for full verification")

    def _check_version(self) -> None:
        try:
            out = subprocess.run(
                [
                    str(self.python),
                    "-I",
                    "-c",
                    "from importlib.metadata import version;print(version('mineru'))",
                ],
                timeout=10,
                env={"PATH": "/usr/bin:/bin"},
                check=True,
                capture_output=True,
            )
        except (subprocess.SubprocessError, OSError) as exc:
            raise ValueError("Bad MinerU environment") from exc
        if out.stdout.strip() != b"4.4.6":
            raise ValueError("Unexpected MinerU version")

    def version(self) -> str:
        return _VERSION

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE}),
            frozenset({"block", "cell"}),
            "render_px",
            frozenset(),
            max_pixels=12_000_000,
            contract="MinerU 4.4.6 Basic · ONNX CPU · normalized blocks",
            unlocated=frozenset({"cell"}),
            structured_tables=True,
        )

    def health(self) -> HealthReport:
        ok = self.python.is_file() and all((self.root / REPOSITORY / name).is_file() for name in FILES)
        return HealthReport(self.engine_id, HealthState.READY if ok else HealthState.OPEN)

    def memory_ready(self) -> bool:
        """Advisory at upload time. Recheck for every page immediately before inference."""
        return bool(self._ps.virtual_memory().available >= _LIMIT)

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if page.roi or page.layout != "page" or page.width_px * page.height_px > 12_000_000:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        if not _SERIAL.acquire(blocking=False):
            raise EngineError(EngineErrorCode.RATE_LIMITED)
        try:
            if not self.memory_ready():
                raise EngineError(EngineErrorCode.RATE_LIMITED, "insufficient memory")
            deadline = time.monotonic() + min(120, timeout_s)
            self._require_unchanged()
            with tempfile.TemporaryDirectory() as tmp:
                raw = self._run(page, Path(tmp), deadline)
            self._require_unchanged()
            regions: list[VisualRegion] = []
            items = observations(raw, page, regions=regions)
            return EngineResult(
                self.engine_id,
                self.version(),
                items,
                raw,
                "application/json",
                "offline_real",
                model="MinerU-4_models_onnx",
                visual_regions=tuple(regions),
                backend="onnxruntime-cpu",
                lineage="ppocrv6",
                input_variant=page.input_variant,
            )
        except (OSError, ValueError) as exc:
            raise EngineError(EngineErrorCode.UNAVAILABLE, "MinerU local assets unavailable") from exc
        finally:
            _SERIAL.release()

    def _run(self, page: PageInput, tmp: Path, deadline: float) -> bytes:
        cfg = tmp / "config.yaml"
        cfg.write_text(
            json.dumps(
                {
                    "model": {
                        "base_dir": str(self.root),
                        "small_backend": "onnx",
                        "source": "local",
                        "onnx_device": "cpu",
                    }
                }
            )
        )
        dest = tmp / "page.json"
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp),
            "MINERU_HOME": str(tmp),
            "MINERU_CONFIG": str(cfg),
            "HF_HUB_OFFLINE": "1",
            "OMP_NUM_THREADS": "2",
            "OPENBLAS_NUM_THREADS": "1",
        }
        worker = Path(__file__).with_name("mineru4_worker.py")
        with subprocess.Popen(
            [self.python, "-I", worker, page.image_path.resolve(), dest],
            cwd=tmp,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        ) as proc:
            try:
                ps = self._ps.Process(proc.pid)
                while proc.poll() is None:
                    if time.monotonic() >= deadline:
                        raise EngineError(EngineErrorCode.TIMEOUT)
                    if ps.memory_info().rss > _LIMIT:
                        raise EngineError(EngineErrorCode.RATE_LIMITED, "memory limit")
                    time.sleep(0.05)
            except self._ps.NoSuchProcess:
                proc.poll()
            finally:
                if proc.poll() is None:
                    proc.kill()
            if proc.wait() != 0:
                raise EngineError(EngineErrorCode.UNAVAILABLE, "MinerU worker failed")
        if dest.stat().st_size > MAX_BYTES:
            raise EngineError(EngineErrorCode.TRUNCATED)
        return dest.read_bytes()
