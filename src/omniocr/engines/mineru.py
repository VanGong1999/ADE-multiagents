"""MinerU 2.6.4 pipeline, verified subset: one raster PDF, original render pixels, no ROI.

Transport and sample approval belong to the server-side caller. No service is contacted on import,
discovery or health checks. Discarded regions and structured tables are not body-line observations.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

from omniocr.config import active_approval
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
)
from omniocr.intake.sandbox import SandboxError, run_worker

VERSION = "2.6.4"
MAX_BYTES = 12 * 1024 * 1024


class _Table(HTMLParser):
    """Parse the observed rectangular grid. No HTML is rendered, fetched or executed."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cells: list[dict[str, Any]] = []
        self.stack: list[str] = []
        self.row = -1
        self.used: set[tuple[int, int]] = set()
        self.ended = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.ended or len(self.stack) >= 3 or tag != ("table", "tr", "td")[len(self.stack)]:
            raise ValueError("unsupported markup")
        self.stack.append(tag)
        if tag == "tr":
            self.row += 1
            if self.row >= 512:
                raise ValueError("table height")
        if tag == "td":
            spans = dict(attrs)
            if set(spans) - {"rowspan", "colspan"} or len(spans) != len(attrs):
                raise ValueError("attributes")
            height, width = (int(spans.get(k, "1") or "0") for k in ("rowspan", "colspan"))
            col = 0
            while (self.row, col) in self.used:
                col += 1
            if (
                min(height, width) < 1
                or self.row + height > 512
                or col + width > 128
                or len(self.used) + height * width > 8192
            ):
                raise ValueError("table bounds")
            for r in range(self.row, self.row + height):
                for c in range(col, col + width):
                    if (r, c) in self.used:
                        raise ValueError("overlap")
                    self.used.add((r, c))
            self.cells.append(dict(row=self.row, col=col, row_span=height, col_span=width, text=""))
        elif attrs:
            raise ValueError("attributes")

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("unexpected closing tag")
        if tag == "table":
            self.ended = True

    def handle_data(self, data: str) -> None:
        if self.stack and self.stack[-1] == "td":
            self.cells[-1]["text"] += data
        elif data.strip():
            raise ValueError("unexpected content")

    def grid(self, html: str) -> list[dict[str, Any]]:
        if len(html) > 256000:
            raise ValueError("table size")
        self.feed(html)
        self.close()
        if (
            not self.ended
            or not self.used
            or max(r for r, _ in self.used) != self.row
            or len(self.used) != (self.row + 1) * (1 + max(c for _, c in self.used))
        ):
            raise ValueError("incomplete grid")
        return self.cells


@dataclass(frozen=True)
class ParsedPage:
    result: EngineResult
    tables: list[list[dict[str, Any]]]
    discarded: int


# This is the internal PDF coordinate scale, never a claim about image metadata.
IMAGE_WRAPPER_DPI = 200
IMAGE_VARIANT = f"image-pdf-wrapper-{IMAGE_WRAPPER_DPI}"


def _wrapper_dpi(page: PageInput) -> int:
    dpi = IMAGE_WRAPPER_DPI if page.dpi is None else page.dpi
    if type(dpi) is not int or not 36 <= dpi <= 600:
        raise EngineError(EngineErrorCode.UNSUPPORTED)
    return dpi


def raster_pdf(png: bytes, page: PageInput) -> bytes:
    """Single-page raster only. No text layer, path or PDF metadata from a user file."""
    if page.roi or page.layout != "page" or page.width_px * page.height_px > 25_000_000:
        raise EngineError(EngineErrorCode.UNSUPPORTED)
    with tempfile.TemporaryDirectory(prefix="omniocr-page-") as tmp:
        source = Path(tmp) / "input.png"
        dest = Path(tmp) / "raster.pdf"
        source.write_bytes(png)
        try:
            run_worker(
                [
                    "raster_pdf",
                    str(source),
                    str(page.width_px),
                    str(page.height_px),
                    str(_wrapper_dpi(page)),
                    str(dest),
                ]
            )
        except SandboxError as err:
            raise EngineError(EngineErrorCode.MALFORMED, "invalid rendered page") from err
        return dest.read_bytes()


def parse_pipeline(
    raw: bytes, page: PageInput, *, scope: Literal["mock", "authorized_live"] = "mock"
) -> ParsedPage:
    """The observed middle_json uses point rectangles. The content_list uses different units."""
    if len(raw) > MAX_BYTES:
        raise EngineError(EngineErrorCode.TRUNCATED)
    if page.roi or page.layout != "page":
        raise EngineError(EngineErrorCode.UNSUPPORTED)
    scale = _wrapper_dpi(page) / 72

    def observation(kind: str, text: str, bbox: list[float]) -> RawObservation:
        if len(bbox) != 4 or any(type(n) not in (int, float) or not math.isfinite(n) for n in bbox):
            raise ValueError("box")
        x, y, right, bottom = (n * scale for n in bbox)
        if not (0 <= x < right <= page.width_px and 0 <= y < bottom <= page.height_px):
            raise ValueError("outside page")
        return RawObservation(kind, text, [(x, y), (right, y), (right, bottom), (x, bottom)])

    try:
        envelope = json.loads(raw)
        if envelope["backend"] != "pipeline" or envelope["version"] != VERSION:
            raise EngineError(EngineErrorCode.DRIFT)
        if set(envelope["results"]) != {"sample"}:
            raise ValueError("one result expected")
        mid = json.loads(envelope["results"]["sample"]["middle_json"])
        if mid["_backend"] != "pipeline" or mid["_version_name"] != VERSION:
            raise EngineError(EngineErrorCode.DRIFT)
        (sheet,) = mid["pdf_info"]
        if (
            type(sheet["page_idx"]) is not int
            or sheet["page_idx"] != 0
            or any(
                type(v) is not int or abs(v - px / scale) >= 1
                for v, px in zip(sheet["page_size"], (page.width_px, page.height_px), strict=True)
            )
        ):
            raise ValueError("wrong page")
        items: list[RawObservation] = []
        tables = []
        for block in sheet["preproc_blocks"]:
            if block["type"] == "table":
                (body,) = block["blocks"]
                (line,) = body["lines"]
                (span,) = line["spans"]
                if body["type"] != "table_body" or span["type"] != "table":
                    raise ValueError("unknown table body")
                cells = _Table().grid(span["html"])
                tables.append(cells)
                parent = len(items)
                items.append(observation("block", "\n".join(c["text"] for c in cells), block["bbox"]))
                for cell in cells:
                    items.append(
                        RawObservation(
                            "cell",
                            cell["text"],
                            None,
                            parent_index=parent,
                            cell_position=(cell["row"], cell["col"], cell["row_span"], cell["col_span"]),
                        )
                    )
            elif block["type"] in ("text", "title"):
                for line in block["lines"]:
                    if any(s["type"] not in ("text", "inline_equation") for s in line["spans"]):
                        raise ValueError("unsupported span")
                    text = "".join(s["content"] for s in line["spans"])
                    if text.strip():
                        items.append(observation("line", text, line["bbox"]))
            else:
                raise EngineError(EngineErrorCode.UNSUPPORTED)
        discarded = sheet["discarded_blocks"]
        if not isinstance(discarded, list) or len(items) > 20000:
            raise ValueError("invalid page")
    except (
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        OverflowError,
        RecursionError,
        AssertionError,
    ) as exc:
        raise EngineError(EngineErrorCode.MALFORMED, "invalid single-page pipeline response") from exc
    return ParsedPage(
        EngineResult(
            "E01",
            VERSION,
            items,
            raw,
            "application/json",
            scope,
            input_variant=IMAGE_VARIANT
            if page.dpi is None and page.input_variant == "original"
            else page.input_variant,
            backend="pipeline",
            lineage="mineru-pipeline-2.6.4",
        ),
        tables,
        len(discarded),
    )


def approved(root: Path | None = None) -> bool:
    a = active_approval("A1", root) if root else active_approval("A1")
    return bool(
        a
        and a.id == "A1"
        and a.scope == "existing_local_ocr_synthetic_only"
        and "E01" in getattr(a, "engines", [])
        and a.kill_switch
        and a.budget.get("max_concurrency") == 1
        and a.budget.get("max_cost_cny") == 0
    )


class MinerUProvider:
    """Internal server injection only. The transport must recheck the window, budget and stop flag."""

    engine_id = "E01"
    remote = True

    def __init__(
        self,
        submit: Callable[[bytes, float], bytes],
        allowed: Mapping[str, str],
        active: Callable[[], bool],
        *,
        live: bool = False,
        approval_root: Path | None = None,
    ):
        self.submit = submit
        self.allowed = dict(allowed)
        self.live = live
        self.active: Callable[[], bool] = lambda: (not live or approved(approval_root)) and active()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE}),
            frozenset({"line", "block", "cell"}),
            "render_px",
            frozenset(),
            contract="pipeline-2.6.4/single-raster-pdf",
            unlocated=frozenset({"cell"}),
            structured_tables=True,
        )

    def version(self) -> str:
        return VERSION

    def health(self) -> HealthReport:
        return HealthReport(self.engine_id, HealthState.CONFIGURED if self.active() else HealthState.DISABLED)

    def permits_input(self, index: int, source: str, raster: str) -> bool:
        # Admission before ranking and cache lookup. Recheck the actual bytes at delivery.
        return index == 0 and self.allowed.get(source) == raster and self.active()

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if (
            not self.active()
            or timeout_s <= 0
            or page.page_index != 0
            or page.source_sha256 not in self.allowed
        ):
            raise EngineError(EngineErrorCode.DISABLED)
        png = page.image_path.read_bytes()
        if hashlib.sha256(png).hexdigest() != self.allowed[page.source_sha256]:
            raise EngineError(EngineErrorCode.DISABLED)
        pdf = raster_pdf(png, page)
        if not self.active():
            raise EngineError(EngineErrorCode.DISABLED)
        return parse_pipeline(
            self.submit(pdf, min(timeout_s, 90)), page, scope="authorized_live" if self.live else "mock"
        ).result
