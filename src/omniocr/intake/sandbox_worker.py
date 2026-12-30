"""Untrusted-input parser, executed only as a resource-limited child process (ADR-0007).

Usage (argv only):
  python -m omniocr.intake.sandbox_worker inspect <path> <media> [max_frame_pixels [max_pages]]
  python -m omniocr.intake.sandbox_worker render <path> <media> <page> <dpi> <max_px> <out>
  python -m omniocr.intake.sandbox_worker roi <path> <page> <base_dpi> <roi_dpi> \
      <x0> <y0> <x1> <y1> <max_px> <out>
  python -m omniocr.intake.sandbox_worker crop <png> <x0> <y0> <x1> <y1> <variant|none> <max_px> <out>
  python -m omniocr.intake.sandbox_worker acroform <pdf>
Writes one JSON object to stdout. Exit 0 on success, 3 on a classified input error.

Coordinate contract (FR-02.3/FR-14.2): ``page_to_px`` maps PDF user space (points, origin bottom-left of
the MediaBox coordinate system) to rendered pixels (origin top-left, CropBox, /Rotate applied).
"""

from __future__ import annotations

import json
import math
import re
import sys
from typing import Any

SIGNATURE_MARKERS = (b"/ByteRange", b"/Type /Sig", b"/Type/Sig")
# Reported, never acted on: this pdfium build has no JS engine and attachments are never extracted.
# Markers inside compressed object streams are not visible to this scan.
ACTIVE_MARKERS = (
    b"/JavaScript",
    b"/JS",
    b"/Launch",
    b"/EmbeddedFile",
    b"/RichMedia",
    b"/XFA",
    b"/OpenAction",
)


CONTENT_SIDE = 1200  # content classification runs on a thumbnail to stay inside RLIMIT_AS
INK_SIDE = 2400
MAX_INK_BOXES = 5000
MAX_CONTROLS = 500
MAX_TEXT_RUNS = 20000
MAX_LINE_CHARS = 2000


def _content(bgr: Any) -> tuple[str, dict[str, Any]]:
    import cv2

    from omniocr.cv.structure import PageContent, thumbnail_levels

    h, w = bgr.shape[:2]
    f = min(1.0, CONTENT_SIDE / max(h, w))
    if f < 1.0:
        bgr = cv2.resize(bgr, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)
    from omniocr.cv.base import luma

    gray = luma(bgr)
    lo, median, hi = thumbnail_levels(gray)
    cls, metrics = PageContent().classify_gray(gray, median)
    return cls, {
        **metrics,
        "scale": f,
        "contrast": round(float(hi - lo), 2),
        "edge_variance": round(float(cv2.Laplacian(gray, cv2.CV_32F).var()), 2),
    }


def _ink_regions(bgr: Any, out: str) -> dict[str, Any]:
    """Independent coverage source (FR-36.3): ink word boxes in full-resolution pixels, computed on a
    bounded downscale and written next to the render. Boxes are evidence of ink, not of text."""
    import cv2

    from omniocr.cv.base import binary_ink, luma
    from omniocr.cv.structure import FormControls, layout_candidates

    h, w = bgr.shape[:2]
    f = min(1.0, INK_SIDE / max(h, w))
    small = (
        bgr
        if f >= 1.0
        else cv2.resize(bgr, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)
    )
    # All three layout passes use the same foreground evidence.
    mask = binary_ink(luma(small))
    del small
    boxes, contour_mask = layout_candidates(mask)
    truncated = len(boxes) > MAX_INK_BOXES

    def up(b: Any) -> list[int]:
        return [round(b[0] / f), round(b[1] / f), round(b[2] / f), round(b[3] / f)]

    full = [up(b) for b in boxes[:MAX_INK_BOXES]]
    path = out + ".ink.json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"source": "cv_ink_words", "scale": f, "boxes": full}, fh)
    import statistics

    heights = [b[3] - b[1] for b in full if b[3] - b[1] > 2]
    res: dict[str, Any] = {
        "ink_path": path,
        "ink_truncated": truncated,
        "ink_count": len(boxes),
        "median_ink_height": statistics.median(heights) if heights and not truncated else None,
    }
    # CV42 (diagnostic, pixels unchanged): checkbox boxes, in-box fill and the nearest label ink on the right.
    controls = FormControls().controls_from_mask(mask, boxes, contour_mask=contour_mask)[:MAX_CONTROLS]
    if controls:
        cpath = out + ".controls.json"
        body = [
            {**c, "box": up(c["box"]), "label_box": up(c["label_box"]) if c["label_box"] else None}
            for c in controls
        ]
        with open(cpath, "w", encoding="utf-8") as fh:
            json.dump({"source": "cv42_form_controls", "scale": f, "controls": body}, fh)
        res["controls_path"] = cpath
    return res | _ruled_tables(mask, f, out)


def _ruled_tables(mask: Any, f: float, out: str) -> dict[str, Any]:
    from omniocr.layout.ruled_tables import ruled_tables_from_mask

    tables = [t.scaled(f).to_json() for t in ruled_tables_from_mask(mask)]
    path = out + ".tables.json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"source": "cv_ruled_tables", "scale": f, "tables": tables}, fh)
    return {"tables_path": path, "grid_count": len(tables)}


def _text_layer(page: Any, matrix: list[list[float]], out: str) -> dict[str, Any]:
    """FR-02.2: the PDF text layer as lines in render pixels. pdfium yields one rectangle per font run;
    runs sharing a baseline band and close horizontally are joined into one line, in pdfium order."""
    tp = page.get_textpage()
    runs: list[tuple[float, float, float, float, str]] = []
    tokens: list[str] = []
    currency_ends: set[int] = set()
    ruled: set[int] = set()
    try:
        n = tp.count_rects()
        truncated = n > MAX_TEXT_RUNS
        for i in range(min(n, MAX_TEXT_RUNS)):
            left, bottom, right, top = tp.get_rect(i)
            literal = tp.get_text_bounded(left, bottom, right, top).strip()
            if literal:
                truncated |= len(literal) > MAX_LINE_CHARS
                tokens.append(literal[:MAX_LINE_CHARS])
                # A printed blank is often a separate short rectangle just
                # below the baseline. Store flags, never whole runs.
                if literal.endswith(("人民币", "（大写）", "(大写)")):
                    currency_ends.add(len(runs))
                if len(literal) <= 12 and not literal.strip("_＿"):
                    ruled.add(len(runs))
                # Keep only the two boundary characters for the numeric punctuation test.
                runs.append(
                    (left, bottom, right, top, literal if len(literal) == 1 else literal[0] + literal[-1])
                )
        lines: list[list[Any]] = []
        for i, (left, bottom, right, top, edge) in enumerate(runs):
            cur = lines[-1] if lines else None
            if cur is not None:
                _, l0, b0, r0, t0 = cur
                h = max(t0 - b0, top - bottom, 1e-6)
                overlap = min(t0, top) - max(b0, bottom)
                # A full-width comma can have its own short font rectangle at
                # the baseline. Require adjacent digits on aligned runs before
                # including it. PDFium still supplies the entire literal below.
                numeric_mark = False
                if 0 < i < len(runs) - 1 and edge in {",", "，", ".", "．"}:
                    pl, pb, pr, pt, prev = runs[i - 1]
                    nl, nb, _, nt, nxt = runs[i + 1]
                    height = max(pt - pb, nt - nb)
                    numeric_mark = (
                        prev[-1].isdecimal()
                        and nxt[0].isdecimal()
                        and height > 0
                        and min(pt, nt) - max(pb, nb) >= 0.7 * height
                        and min(pt, nt) >= top
                        and min(pb, nb) - 0.25 * height <= bottom <= min(pb, nb) + 0.4 * height
                        and 0 < right - left <= 0.6 * height
                        and 0 < top - bottom <= 0.55 * height
                        and 0 <= left - pr <= 0.8 * height
                        and 0 <= nl - right <= 0.8 * height
                        and pr == r0
                    )
                    # A currency group may end at the margin. Attach only the printed
                    # mark to the preceding run. Never merge the next physical row.
                    if not numeric_mark and prev[-1].isdecimal() and nxt[0].isdecimal():
                        dh = pt - pb
                        currency = prev[0] in "￥¥"
                        if i >= 2 and runs[i - 2][4][-1] in "￥¥":
                            ml, mb, mr, mt, _ = runs[i - 2]
                            currency = currency or (
                                ml >= l0 and 0 <= pl - mr <= dh and min(mt, pt) - max(mb, pb) >= 0.5 * dh
                            )
                        numeric_mark = (
                            currency
                            and dh > 0
                            and pr == r0
                            and 0 < right - left <= 0.6 * dh
                            and 0 < top - bottom <= 0.55 * dh
                            and pb - 0.25 * dh <= bottom <= pb + 0.1 * dh
                            and top <= pt
                            and 0 <= left - pr <= 0.8 * dh
                            and 0.65 * dh <= nt - nb <= 1.5 * dh
                            and 0 < pb - nt <= 2 * dh
                            and abs(nl - l0) <= 2 * dh
                            and nl < pr
                        )
                # Join a ruled CNY form field only between an explicit lead
                # and aligned financial words. Read the original merged band
                # again below. Never invent a space, amount, or missing glyph.
                currency_rule = False
                if i in ruled and i - 1 in currency_ends and i + 1 < len(runs):
                    _, pb, pr, pt, _ = runs[i - 1]
                    nl, nb, _, nt, nxt = runs[i + 1]
                    height = max(pt - pb, nt - nb)
                    currency_rule = (
                        nxt[0] in "零壹贰叁肆伍陆柒捌玖"
                        and pr == r0
                        and height > 0
                        and min(pt, nt) - max(pb, nb) >= 0.7 * height
                        and 0 <= left - pr <= 0.45 * height
                        and -0.05 * height <= nl - right <= 0.45 * height
                        and 0 < right - left <= 8 * height
                        and 0 < top - bottom <= 0.2 * height
                        and min(pb, nb) - 0.35 * height <= bottom <= min(pb, nb) + 0.15 * height
                    )
                # A dash or colon can be far shorter than half a
                # line. Only absorb isolated punctuation inside its vertical band
                # with a small forward gap. Keep the original PDFium text.
                gap = left - r0
                inline_mark = (
                    edge in {":", "：", "-", "－"}
                    and 0 <= gap <= (1.0 if edge in {":", "："} else 0.5) * h
                    and b0 <= bottom < top <= t0
                )
                if (
                    inline_mark
                    or numeric_mark
                    or currency_rule
                    or (overlap >= 0.5 * h and -0.5 * h <= gap <= 1.5 * h)
                ):
                    cur[0] = None  # Only merged rectangles need another PDFium lookup.
                    cur[1:] = [min(l0, left), min(b0, bottom), max(r0, right), max(t0, top)]
                    continue
            lines.append([tokens[i], left, bottom, right, top])
        # pdfium reads the merged band with its own generated spaces between runs.
        for ln in lines:
            if ln[0] is None:
                text = tp.get_text_bounded(ln[1], ln[2], ln[3], ln[4]).strip()
                truncated |= len(text) > MAX_LINE_CHARS
                ln[0] = text[:MAX_LINE_CHARS]
    finally:
        tp.close()
    lines = [ln for ln in lines if ln[0]]

    def px(x: float, y: float) -> list[float]:
        return [
            round(matrix[0][0] * x + matrix[0][1] * y + matrix[0][2], 2),
            round(matrix[1][0] * x + matrix[1][1] * y + matrix[1][2], 2),
        ]

    out_lines = [
        {"text": t, "polygon": [px(lft, tp_), px(rgt, tp_), px(rgt, bot), px(lft, bot)]}
        for t, lft, bot, rgt, tp_ in lines
    ]
    path = out + ".text.json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(
            {"source": "native_text_layer", "lines": out_lines, "truncated": truncated},
            fh,
            ensure_ascii=False,
        )
    return {"text_path": path}


def _fail(code: str, detail: str = "") -> int:
    sys.stdout.write(json.dumps({"ok": False, "code": code, "detail": detail[:200]}))
    return 3


def _page_to_px(crop: tuple[float, float, float, float], rotation: int, s: float) -> list[list[float]]:
    left, bottom, right, top = crop
    w, h = right - left, top - bottom
    # unrotated top-down page coords: u = x - left, v = top - y
    base = [[1.0, 0.0, -left], [0.0, -1.0, top], [0.0, 0.0, 1.0]]
    rot = {
        0: [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
        90: [[0, -1, h], [1, 0, 0], [0, 0, 1]],
        180: [[-1, 0, w], [0, -1, h], [0, 0, 1]],
        270: [[0, 1, 0], [-1, 0, w], [0, 0, 1]],
    }[rotation % 360]

    def mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
        return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]

    sc = [[s, 0, 0], [0, s, 0], [0, 0, 1]]
    return mul(sc, mul(rot, base))  # type: ignore[arg-type]


def _text_paints(obj: Any, raw: Any) -> bool | None:
    """Check active PDF paint channels. None means the paint state is unavailable."""
    import ctypes

    mode = raw.FPDFTextObj_GetTextRenderMode(obj)
    if mode in (raw.FPDF_TEXTRENDERMODE_INVISIBLE, raw.FPDF_TEXTRENDERMODE_CLIP):
        return False
    # Modes 4–6 also clip, but still paint like 0–2 respectively.
    getters = []
    if mode in (0, 2, 4, 6):
        getters.append(raw.FPDFPageObj_GetFillColor)
    if mode in (1, 2, 5, 6):
        getters.append(raw.FPDFPageObj_GetStrokeColor)
    rgba = [ctypes.c_uint() for _ in range(4)]
    unknown = not getters
    for get_color in getters:
        if not get_color(obj, *rgba):
            unknown = True
        elif rgba[3].value:
            return True
    return None if unknown else False


def _pdf_features(page: Any, raw: Any) -> dict[str, Any]:
    from omniocr.intake.pdf_classify import garbled_ratio

    w, h = page.get_size()
    area = max(w * h, 1.0)
    vis = invis = paths = unknown = 0
    img_area = 0.0
    for obj in page.get_objects(max_depth=2):
        if obj.type == raw.FPDF_PAGEOBJ_TEXT:
            paint = _text_paints(obj.raw, raw)
            if paint is None:
                unknown += 1
            elif not paint:
                invis += 1
            else:
                vis += 1
        elif obj.type == raw.FPDF_PAGEOBJ_IMAGE:
            left, bottom, right, top = obj.get_pos()
            img_area += max(0.0, right - left) * max(0.0, top - bottom)
        elif obj.type == raw.FPDF_PAGEOBJ_PATH:
            paths += 1
    tp = page.get_textpage()
    try:
        text = tp.get_text_range()
        chars = tp.count_chars()
    finally:
        tp.close()
    return {
        "chars": int(chars),
        "visible_text_objects": vis,
        "invisible_text_objects": invis,
        "unknown_paint_objects": unknown,
        "image_coverage": min(1.0, img_area / area),
        "garbled_ratio": garbled_ratio(text),
        "vector_paths": paths,
    }


PDF_SCAN_BLOCK = 256 * 1024


def _pdf_markers(path: str, markers: tuple[bytes, ...]) -> set[bytes]:
    """Search literal markers across block boundaries without retaining the PDF."""
    remaining = set(markers)
    found: set[bytes] = set()
    overlap = max(map(len, markers)) - 1
    tail = b""
    with open(path, "rb") as stream:
        pattern = re.compile(b"|".join(map(re.escape, sorted(remaining))))
        while block := stream.read(PDF_SCAN_BLOCK):
            data = tail + block
            # Drop each hit from future searches. Repeated tags cannot grow the
            # result or force one Python iteration per occurrence.
            while match := pattern.search(data):
                marker = match.group()
                found.add(marker)
                remaining.remove(marker)
                if not remaining:
                    return found
                pattern = re.compile(b"|".join(map(re.escape, sorted(remaining))))
            tail = data[-overlap:]
    return found


def inspect(path: str, media_type: str, max_pixels: int | None = None, max_pages: int | None = None) -> int:
    if media_type == "application/pdf":
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw

        from omniocr.intake.pdf_classify import PageFeatures, classify

        try:
            doc = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as exc:
            msg = str(exc).lower()
            return _fail("PASSWORD_REQUIRED" if "password" in msg else "PDF_CORRUPT", "unreadable document")
        try:
            if max_pages is not None and len(doc) > max_pages:
                return _fail("TOO_MANY_PAGES", f"{len(doc)} > {max_pages}")
            markers = _pdf_markers(path, ACTIVE_MARKERS + SIGNATURE_MARKERS)
            active = {
                "javascript_actions": int(raw.FPDFDoc_GetJavaScriptActionCount(doc.raw)),
                "attachments": int(doc.count_attachments()),
                "markers": sorted(m.decode() for m in ACTIVE_MARKERS if m in markers),
            }
            pages: list[dict[str, Any]] = []
            any_text = False
            for i in range(len(doc)):
                try:
                    page = doc[i]
                except Exception as exc:  # noqa: BLE001 - damaged page: record and continue (FR-02.1)
                    pages.append(
                        {
                            "index": i,
                            "page_number": i + 1,
                            "failed": True,
                            "reason": f"PAGE_LOAD_FAILED:{type(exc).__name__}",
                        }
                    )
                    continue
                try:
                    w, h = page.get_size()
                    feats = _pdf_features(page, raw)
                    cls = classify(PageFeatures(**feats))
                    any_text = any_text or feats["chars"] > 0
                    try:
                        label = doc.get_page_label(i) or None
                    except Exception:  # noqa: BLE001
                        label = None
                    pages.append(
                        {
                            "index": i,
                            "page_number": i + 1,
                            "printed_label": label,
                            "width_pt": float(w),
                            "height_pt": float(h),
                            "rotation": int(page.get_rotation()),
                            "mediabox": [float(v) for v in page.get_mediabox()],
                            "cropbox": [float(v) for v in page.get_cropbox()],
                            "page_class": cls.page_class,
                            "text_layer_trust": cls.text_layer_trust,
                            "class_reasons": cls.reasons,
                            "features": feats,
                        }
                    )
                except Exception as exc:  # noqa: BLE001
                    pages.append(
                        {
                            "index": i,
                            "page_number": i + 1,
                            "failed": True,
                            "reason": f"PAGE_PARSE_FAILED:{type(exc).__name__}",
                        }
                    )
                finally:
                    page.close()
        finally:
            doc.close()
        sys.stdout.write(
            json.dumps(
                {
                    "ok": True,
                    "page_count": len(pages),
                    "pages": pages,
                    "has_text_layer": any_text,
                    "signed": any(m in markers for m in SIGNATURE_MARKERS),
                    "active_content": active,
                }
            )
        )
        return 0
    from omniocr.cv.decode import MAX_FRAME_PIXELS, MAX_FRAMES, DecodeError, inspect_frames

    try:
        with open(path, "rb") as fh:
            oversized: list[int] = []
            frames = inspect_frames(
                fh.read(),
                max_frame_pixels=MAX_FRAME_PIXELS if max_pixels is None else max_pixels,
                oversized_indices=oversized,
                max_frames=MAX_FRAMES if max_pages is None else min(MAX_FRAMES, max_pages),
            )
            pages = [
                {
                    "index": index,
                    "page_number": index + 1,
                    "printed_label": None,
                    "width_px": record["view_shape"][1],
                    "height_px": record["view_shape"][0],
                    "rotation": 0,
                    "page_class": "scanned",
                    "decode": record,
                }
                for index, record in frames
            ]
            if oversized:
                if not pages:
                    return _fail("IMAGE_TOO_LARGE", "PIXEL_LIMIT")
                pages.extend(
                    {"index": i, "page_number": i + 1, "failed": True, "reason": "IMAGE_TOO_LARGE"}
                    for i in oversized
                )
                pages.sort(key=lambda page: page["index"])
    except DecodeError as exc:
        code = {"LIMIT_EXCEEDED": "TOO_MANY_PAGES", "PIXEL_LIMIT": "IMAGE_TOO_LARGE"}.get(
            exc.code, "IMAGE_CORRUPT"
        )
        return _fail(code, exc.code)
    except (OSError, SyntaxError, ValueError) as exc:
        return _fail("IMAGE_CORRUPT", type(exc).__name__)
    sys.stdout.write(
        json.dumps(
            {"ok": True, "page_count": len(pages), "pages": pages, "has_text_layer": False, "signed": False}
        )
    )
    return 0


def _turn_frame(frame: Any, turn: int) -> Any:
    """Apply only exact quarter turns to the decoded view and its corresponding alpha."""
    if not turn:
        return frame
    from dataclasses import replace

    import numpy as np

    return replace(
        frame,
        view=np.ascontiguousarray(np.rot90(frame.view, -turn // 90)),
        alpha=None if frame.alpha is None else np.ascontiguousarray(np.rot90(frame.alpha, -turn // 90)),
    )


def _turn_pdf(page: Any, turn: int) -> None:
    if turn:
        # In memory only. Use identical display geometry for text, pixels, ROI and derived PDF.
        page.set_rotation((page.get_rotation() + turn) % 360)


def _clockwise(img: Any, turn: int) -> Any:
    from PIL import Image

    return img.transpose(
        {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}[
            turn
        ]
    )


def _turn_matrix(matrix: list[list[float]], w: int, h: int, turn: int) -> list[list[float]]:
    # Rotate about pixel boundaries, including the renderer's fractional last pixel.
    for _ in range(turn // 90):
        x, y, last = matrix
        matrix = [[-y[0], -y[1], h - y[2]], x, last]
        w, h = h, w
    return matrix


def _ocr_view(
    bgr: Any,
    out: str,
    meta: dict[str, Any],
    scan_recovery: bool,
    compound: str | None = None,
    prepared: Any = None,
) -> None:
    _deskew_grid(bgr, out, meta)
    if not scan_recovery:
        return
    import cv2

    from omniocr.cv.scan_recovery import recover
    from omniocr.domain.scan_recovery import LEGACY, RecoveryProbe

    report = meta["deskew"]
    if report.get("grids") or report["reason"] in ("alpha", "text_layer"):
        decision = RecoveryProbe(reason="excluded", method=compound or LEGACY)
    else:
        if compound:
            decision = RecoveryProbe.model_validate(report["recovery"])
            view = prepared
            if decision.applied != (view is not None):
                raise ValueError("scan variant missing")
        else:
            view, decision = recover(bgr)
        if view is not None:
            path = out + ".recovered.png"
            if not cv2.imwrite(path, view):
                raise OSError("cannot write scan variant")
            meta["recovered_path"] = path
    report["recovery"] = decision.model_dump(mode="json")


def _deskew_grid(bgr: Any, out: str, meta: dict[str, Any]) -> None:
    if not (meta.get("deskew") or {}).get("angle_ccw"):
        return
    import cv2

    from omniocr.cv.deskew import grid_view

    view = grid_view(bgr)
    if view:
        path = out + ".ocr.png"
        if cv2.imwrite(path, view[0]):
            meta["grid_path"] = path
            meta["deskew"]["grids"] = view[1]


def _fit_pdf_dpi(width: float, height: float, dpi: int, budget: int) -> int | None:
    """Maximize detail within the pixel cap, matching PDFium's per-axis rounding."""
    if not all(math.isfinite(v) and v > 0 for v in (width, height)):
        return None

    def fits(candidate: int) -> bool:
        scale = candidate / 72
        return math.ceil(width * scale) * math.ceil(height * scale) <= budget

    if not 36 <= dpi <= 600:
        return None
    if fits(dpi):
        return dpi
    if not fits(36):
        return None
    low, high = 36, dpi
    while high - low > 1:
        mid = (low + high) // 2
        if fits(mid):
            low = mid
        else:
            high = mid
    return low


def render(
    path: str,
    media_type: str,
    page_index: int,
    dpi: int,
    max_pixels: int,
    out: str,
    turn: int = 0,
    auto_orient: bool = False,
    probe_script: bool = False,
    deskew: bool = False,
    scan_recovery: bool = False,
    compound: str | None = None,
    allow_hidden_scan: bool = False,
) -> int:
    prepared = None
    if turn not in (0, 90, 180, 270) or (auto_orient and turn):
        return _fail("BAD_INVOCATION", "turn")
    orientation: dict[str, Any] = {}
    if media_type == "application/pdf":
        import pypdfium2 as pdfium

        try:
            doc = pdfium.PdfDocument(path)
            page = doc[page_index]
        except (pdfium.PdfiumError, IndexError) as exc:
            return _fail("PAGE_RENDER_FAILED", type(exc).__name__)
        _turn_pdf(page, turn)
        crop = tuple(float(v) for v in page.get_cropbox())
        media = [float(v) for v in page.get_mediabox()]
        w_pt, h_pt = page.get_size()  # pdfium reports the displayed (rotated, cropped) size
        rotation = int(page.get_rotation())
        try:
            eff = _fit_pdf_dpi(w_pt, h_pt, dpi, max_pixels)
            if eff is None:
                return _fail("PIXEL_BUDGET_EXCEEDED", "page")
            to_px = _page_to_px(crop, rotation, eff / 72)  # type: ignore[arg-type]
            bitmap = page.render(scale=eff / 72)
            import cv2
            import numpy as np

            from omniocr.cv.base import u8

            # Keep the bitmap alive until analysis finishes. PDFium's default
            # BGR view already has the channel order OpenCV expects.
            img = bitmap.to_pil()
            if img.mode != "RGB":
                img = img.convert("RGB")
            bgr = u8(
                bitmap.to_numpy()
                if bitmap.mode == "BGR"
                else cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
            )
            bgr.setflags(write=False)
            if auto_orient:
                from omniocr.cv.number_orientation import diagnose

                decision = diagnose(np.asarray(img.convert("L")))
                orientation["orientation"] = decision.model_dump(mode="json")
                if angle := decision.clockwise:
                    orientation["unturned_path"] = out + ".unturned.png"
                    img.save(orientation["unturned_path"], format="PNG")
                    to_px = _turn_matrix(to_px, img.width, img.height, angle)
                    img = _clockwise(img, angle)
                    bgr = u8(cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR))
                    rotation = (rotation + angle) % 360
                    if angle % 180:
                        w_pt, h_pt = h_pt, w_pt
            if deskew:
                from PIL import Image

                from omniocr.cv.deskew import correct
                from omniocr.domain.deskew import DeskewProbe

                tp = page.get_textpage()
                try:
                    has_text = tp.count_chars() != 0
                finally:
                    tp.close()
                if has_text and allow_hidden_scan:
                    import pypdfium2.raw as raw

                    from omniocr.intake.pdf_classify import PageFeatures, invisible_scan

                    has_text = not invisible_scan(PageFeatures(**_pdf_features(page, raw)))
                if has_text:
                    probe = DeskewProbe(width=img.width, height=img.height, reason="text_layer")
                else:
                    if compound:
                        from omniocr.cv.scan_recovery import prepare

                        corrected, probe, prepared = prepare(bgr, max_pixels, method=compound)
                    else:
                        corrected, probe = correct(bgr, max_pixels)
                    if probe.angle_ccw:
                        orientation["skew_path"] = out + ".skew.png"
                        img.save(orientation["skew_path"], format="PNG")
                        to_px = (np.asarray(probe.source_to_render) @ np.asarray(to_px)).tolist()
                        bgr = corrected
                        img = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                orientation["deskew"] = probe.model_dump(mode="json")
            text_layer = _text_layer(page, to_px, out)
        except pdfium.PdfiumError as exc:
            return _fail("PAGE_RENDER_FAILED", type(exc).__name__)
        finally:
            page.close()
            doc.close()
        import threading

        # PNG encoding and the OpenCV passes both release the GIL; the encoder overlaps the analysis.
        saved: list[BaseException] = []

        def save() -> None:
            try:
                img.save(out, format="PNG")
            except BaseException as exc:  # noqa: BLE001 - re-raised on the main thread below
                saved.append(exc)

        writer = threading.Thread(target=save)
        writer.start()
        try:
            _ocr_view(bgr, out, orientation, scan_recovery, compound, prepared)
            cls, metrics = _content(bgr)
            if probe_script:
                from omniocr.cv.print_script import diagnose as print_script

                orientation["script"] = print_script(bgr).model_dump(mode="json")
            ink = _ink_regions(bgr, out)
        finally:
            writer.join()
        if saved:
            raise saved[0]
        sys.stdout.write(
            json.dumps(
                {
                    "ok": True,
                    "content_class": cls,
                    "content_metrics": metrics,
                    "width_px": img.width,
                    "height_px": img.height,
                    "dpi": eff,
                    "requested_dpi": dpi,
                    "downsampled": eff != dpi,
                    "rotation": rotation,
                    "pdf_points": [w_pt, h_pt],
                    "cropbox": list(crop),
                    "mediabox": media,
                    "page_to_px": to_px,
                    "decode": None,
                    **ink,
                    **text_layer,
                    **orientation,
                }
            )
        )
        return 0
    import cv2

    from omniocr.cv.decode import DecodeError, decode_frame

    try:
        with open(path, "rb") as fh:
            f = _turn_frame(decode_frame(fh.read(), page_index, max_frame_pixels=max_pixels), turn)
    except DecodeError as exc:
        if exc.code == "PIXEL_LIMIT":
            return _fail("IMAGE_TOO_LARGE", exc.code)
        return _fail("PAGE_RENDER_FAILED", exc.code)
    except (OSError, SyntaxError, ValueError) as exc:
        return _fail("PAGE_RENDER_FAILED", type(exc).__name__)
    h, w = f.view.shape[:2]
    if auto_orient:
        from omniocr.cv.number_orientation import diagnose

        decision = diagnose(cv2.cvtColor(f.view, cv2.COLOR_BGR2GRAY))
        orientation["orientation"] = decision.model_dump(mode="json")
        if angle := decision.clockwise:
            orientation["unturned_path"] = out + ".unturned.png"
            if not cv2.imwrite(orientation["unturned_path"], f.view):
                return _fail("PAGE_RENDER_FAILED", "unturned image")
            f = _turn_frame(f, angle)
            h, w = f.view.shape[:2]
    if deskew:
        from dataclasses import replace

        from omniocr.cv.deskew import correct
        from omniocr.domain.deskew import DeskewProbe

        if f.alpha is not None:
            probe = DeskewProbe(width=w, height=h, reason="alpha")
        else:
            if compound:
                from omniocr.cv.scan_recovery import prepare

                corrected, probe, prepared = prepare(f.view, max_pixels, method=compound)
            else:
                corrected, probe = correct(f.view, max_pixels)
            if probe.angle_ccw:
                orientation["skew_path"] = out + ".skew.png"
                if not cv2.imwrite(orientation["skew_path"], f.view):
                    return _fail("PAGE_RENDER_FAILED", "original scan")
                f = replace(f, view=corrected)
                h, w = f.view.shape[:2]
        orientation["deskew"] = probe.model_dump(mode="json")
    ok, buf = cv2.imencode(".png", f.view)
    if not ok:
        return _fail("PAGE_RENDER_FAILED", "encode")
    with open(out, "wb") as dst:
        dst.write(buf.tobytes())
    alpha_path = None
    if f.alpha is not None:
        ok, abuf = cv2.imencode(".png", f.alpha)
        alpha_path = out + ".alpha.png"
        with open(alpha_path, "wb") as dst:
            dst.write(abuf.tobytes())
    _ocr_view(f.view, out, orientation, scan_recovery, compound, prepared)
    cls, metrics = _content(f.view)
    if probe_script:
        from omniocr.cv.print_script import diagnose as print_script

        orientation["script"] = print_script(f.view).model_dump(mode="json")
    ink = _ink_regions(f.view, out)
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "content_class": cls,
                "content_metrics": metrics,
                "width_px": w,
                "height_px": h,
                "dpi": None,
                "requested_dpi": dpi,
                "downsampled": False,
                "rotation": 0,
                "pdf_points": None,
                "cropbox": None,
                "mediabox": None,
                "page_to_px": None,
                "decode": f.record,
                "alpha_path": alpha_path,
                **orientation,
                **ink,
            }
        )
    )
    return 0


def raster_pdf(path: str, w: int, h: int, dpi: int, out: str) -> int:
    """Single rendered page only. Decode, validation and PDF encoding stay in the sandbox."""
    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    if min(w, h) <= 0 or w * h > 25_000_000 or not 36 <= dpi <= 600:
        return _fail("BAD_INVOCATION", "raster size")
    with Image.open(path, formats=("PNG",)) as img:
        if img.format != "PNG" or img.size != (w, h) or getattr(img, "n_frames", 1) != 1:
            return _fail("PAGE_RENDER_FAILED", "expected one PNG of the pinned dimensions")
        width, height = w * 72 / dpi, h * 72 / dpi
        pdf = canvas.Canvas(out, pagesize=(width, height), invariant=1)
        pdf.drawImage(ImageReader(img.convert("RGB")), 0, 0, width=width, height=height)
        pdf.showPage()
        pdf.save()
    sys.stdout.write(json.dumps({"ok": True}))
    return 0


def _deskew_roi(
    page: Any, turn: int, angle: float, box: list[float], base: float, high: float, max_pixels: int, out: str
) -> int:
    """Sample only the source rectangle covering the requested corrected region."""

    import cv2
    import numpy as np

    from omniocr.domain.deskew import MAX_ANGLE, MIN_ANGLE
    from omniocr.domain.geometry import rotate

    if not MIN_ANGLE <= abs(angle) <= MAX_ANGLE or not all(math.isfinite(x) and x.is_integer() for x in box):
        return _fail("BAD_INVOCATION", "invalid skew")
    w_pt, h_pt = page.get_size()
    w, h = math.ceil(w_pt * base), math.ceil(h_pt * base)
    hw, hh = math.ceil(w_pt * high), math.ceil(h_pt * high)
    cw, ch = (h, w) if turn % 180 else (w, h)
    t = rotate(angle, (cw, ch))
    x, y, r, b = box
    scale = high / base
    width, height = round((r - x) * scale), round((b - y) * scale)
    if r > t.dst_size[0] or b > t.dst_size[1] or width * height > max_pixels or min(width, height) <= 0:
        return _fail("PIXEL_BUDGET_EXCEEDED", "deskewed crop")
    quarter = _turn_matrix(np.eye(3).tolist(), w, h, turn)
    base_to_view = t.as_array() @ np.asarray(quarter)
    points = np.array([[x, y, 1], [r, y, 1], [r, b, 1], [x, b, 1]])
    raw = (points @ np.linalg.inv(base_to_view).T)[:, :2] * scale
    left, top = [max(0, math.floor(v) - 2) for v in raw.min(axis=0)]
    right = min(hw, math.ceil(raw[:, 0].max()) + 2)
    bottom = min(hh, math.ceil(raw[:, 1].max()) + 2)
    if right <= left or bottom <= top or (right - left) * (bottom - top) > max_pixels:
        return _fail("PIXEL_BUDGET_EXCEEDED", "source crop")
    # PDFium rounds each crop side up to whole pixels.
    crop = tuple(max(0.0, (p - 0.25) / high) for p in (left, hh - bottom, hw - right, top))
    tile = page.render(scale=high, crop=crop).to_pil().convert("RGB")
    if tile.size != (right - left, bottom - top):
        return _fail("PAGE_RENDER_FAILED", "source extent changed")
    shift = np.array([[scale, 0, -x * scale], [0, scale, -y * scale], [0, 0, 1]])
    local = np.array([[1 / scale, 0, left / scale], [0, 1 / scale, top / scale], [0, 0, 1]])
    m = (shift @ base_to_view @ local)[:2]
    m[:, 2] += m[:, :2] @ np.array([0.5, 0.5]) - 0.5
    patch = cv2.warpAffine(
        np.asarray(tile), m, (width, height), flags=cv2.INTER_LINEAR, borderValue=(255, 255, 255)
    )
    if not cv2.imwrite(out, cv2.cvtColor(patch, cv2.COLOR_RGB2BGR)):
        return _fail("PAGE_RENDER_FAILED", "crop")
    print(
        json.dumps(
            dict(
                ok=True,
                width_px=width,
                height_px=height,
                dpi=round(high * 72),
                roi_to_base=[[1 / scale, 0, x], [0, 1 / scale, y], [0, 0, 1]],
                source_window=[left, top, right, bottom],
                angle_ccw=angle,
            )
        )
    )
    return 0


def render_roi(
    path: str,
    page_index: int,
    base_dpi: int,
    roi_dpi: int,
    box: list[float],
    max_pixels: int,
    out: str,
    turn: int = 0,
    pixel_turn: bool = False,
    deskew_angle: float = 0,
) -> int:
    """High-DPI re-render of a region given in base-render pixels (CV22 / FR-02.3 small text)."""
    import pypdfium2 as pdfium

    if turn not in (0, 90, 180, 270):
        return _fail("BAD_INVOCATION", "turn")
    if not 72 <= base_dpi <= roi_dpi <= 600:
        return _fail("BAD_INVOCATION", "dpi")
    x0, y0, x1, y1 = box
    if not (x1 > x0 >= 0 and y1 > y0 >= 0):
        return _fail("BAD_INVOCATION", "box")
    try:
        doc = pdfium.PdfDocument(path)
        page = doc[page_index]
    except (pdfium.PdfiumError, IndexError) as exc:
        return _fail("PAGE_RENDER_FAILED", type(exc).__name__)
    try:
        if not pixel_turn:
            _turn_pdf(page, turn)
        w_pt, h_pt = page.get_size()
        sb, sr = base_dpi / 72, roi_dpi / 72
        if deskew_angle:
            return _deskew_roi(page, turn if pixel_turn else 0, deskew_angle, box, sb, sr, max_pixels, out)
        origin_x, origin_y = x0, y0
        if pixel_turn:
            # Invert the in-memory quarter turn before reading the original PDF.
            w, h = math.ceil(w_pt * sb), math.ceil(h_pt * sb)
            if turn % 180:
                w, h = h, w
            for _ in range(turn // 90):
                x0, y0, x1, y1 = y0, w - x1, y1, w - x0
                w, h = h, w
        content_domain = None
        if roi_dpi == 2 * base_dpi and all(float(v).is_integer() for v in box):
            # PDFium ceils *each* point margin separately. Computing the far
            # margin from point coordinates can lose two pixels on one axis.
            # Work on the actual raster grid, as in _deskew_roi above.
            from PIL import Image

            if not (0 <= x0 < x1 <= math.ceil(w_pt * sb) and 0 <= y0 < y1 <= math.ceil(h_pt * sb)):
                return _fail("BAD_INVOCATION", "crop outside page")
            hw, hh = math.ceil(w_pt * sr), math.ceil(h_pt * sr)
            x, y, r, b = (int(v) * 2 for v in (x0, y0, x1, y1))
            width, height = r - x, b - y
            if width * height > max_pixels:
                return _fail("PIXEL_BUDGET_EXCEEDED", "roi")
            right_px, bottom_px = min(r, hw), min(b, hh)
            margins = (x, hh - bottom_px, hw - right_px, y)
            crop = tuple(max(0.0, (px - 0.25) / sr) for px in margins)
            img = page.render(scale=sr, crop=crop).to_pil().convert("RGB")
            if img.size != (right_px - x, bottom_px - y):
                return _fail("PAGE_RENDER_FAILED", "crop extent changed")
            # A rounded-up 200 DPI page can extend one pixel past the 400
            # DPI page. Pad that edge before turning, without stretching ink.
            if img.size != (width, height):
                padded = Image.new("RGB", (width, height), "white")
                padded.paste(img, (0, 0))
                left_px, top_px, end_x, end_y = 0, 0, img.width, img.height
                for _ in range(turn // 90 if pixel_turn else 0):
                    left_px, top_px, end_x, end_y = height - end_y, left_px, height - top_px, end_x
                    width, height = height, width
                content_domain = [left_px, top_px, end_x, end_y]
                img = padded
        else:
            left, top = x0 / sb, y0 / sb
            right, bottom = max(0.0, w_pt - x1 / sb), max(0.0, h_pt - y1 / sb)
            width = math.ceil(w_pt * sr) - math.ceil(left * sr) - math.ceil(right * sr)
            height = math.ceil(h_pt * sr) - math.ceil(top * sr) - math.ceil(bottom * sr)
            if min(width, height) <= 0 or width * height > max_pixels:
                return _fail("PIXEL_BUDGET_EXCEEDED", "roi")
            img = page.render(scale=sr, crop=(left, bottom, right, top)).to_pil().convert("RGB")
        if turn and pixel_turn:
            img = _clockwise(img, turn)
    finally:
        page.close()
        doc.close()
    img.save(out, format="PNG")
    k = sb / sr
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "width_px": img.width,
                "height_px": img.height,
                "dpi": roi_dpi,
                **({"content_domain": content_domain} if content_domain else {}),
                "roi_to_base": [[k, 0, origin_x], [0, k, origin_y], [0, 0, 1]],
            }
        )
    )
    return 0


IMAGE_PT_PER_PX = 72.0 / 300.0  # raster sources have no physical size; recorded in the output


def _inv3(m: list[list[float]]) -> list[list[float]]:
    import numpy as np

    return np.linalg.inv(np.array(m, dtype=float)).tolist()  # type: ignore[no-any-return]


def _apply3(m: list[list[float]], x: float, y: float) -> tuple[float, float]:
    w = m[2][0] * x + m[2][1] * y + m[2][2]
    return (m[0][0] * x + m[0][1] * y + m[0][2]) / w, (m[1][0] * x + m[1][1] * y + m[1][2]) / w


def _existing_segments(page: Any, words: list[dict[str, Any]], to_pt: list[list[float]]) -> set[int]:
    """Compare against the original page only, before any hidden objects are inserted."""
    from contextlib import closing

    matches: set[int] = set()
    with closing(page.get_textpage()) as text_page:
        if not text_page.count_chars():
            return matches
        for index, word in enumerate(words):
            polygon = word.get("polygon")
            text = (word.get("text") or "").strip()
            if not polygon or not text:
                continue
            xs, ys = zip(*(_apply3(to_pt, x, y) for x, y in polygon), strict=True)
            existing = text_page.get_text_bounded(min(xs), min(ys), max(xs), max(ys))
            if existing.strip() == text:
                matches.add(index)
    return matches


def searchable(path: str, media_type: str, spec_path: str, out: str) -> int:
    """Searchable PDF (FR-02.5): keep the original visual layer, add invisible text aligned to word boxes.

    PDF sources: the original pages are imported unchanged (never re-rendered) into a new file — a signed
    source is never overwritten and the derived file carries a warning. Raster sources: the decoded image
    becomes the page. Words without a polygon are skipped (no pseudo-precise text layer)."""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    with open(spec_path, encoding="utf-8") as fh:
        spec = json.load(fh)
    warnings: list[str] = []
    placed = skipped = preserved = 0
    reused_pages: set[int] = set()
    dst = pdfium.PdfDocument.new()
    if media_type == "application/pdf":
        if _pdf_markers(path, SIGNATURE_MARKERS):
            warnings.append("derived_file_signature_not_preserved")
        try:
            src = pdfium.PdfDocument(path)
        except pdfium.PdfiumError:
            return _fail("PDF_CORRUPT", "unreadable document")
        dst.import_pages(src)
        src.close()
    else:
        from omniocr.cv.decode import iter_frames

        with open(path, "rb") as fh:
            frames = iter_frames(fh.read())
        from PIL import Image

        turns = {p["index"]: p.get("applied_turn", 0) for p in spec["pages"]}
        for frame in frames:
            f = _turn_frame(frame, turns.get(frame.index, 0))
            h, w = f.view.shape[:2]
            page = dst.new_page(w * IMAGE_PT_PER_PX, h * IMAGE_PT_PER_PX)
            img = pdfium.PdfImage.new(dst)
            img.set_bitmap(pdfium.PdfBitmap.from_pil(Image.fromarray(f.view[:, :, ::-1])))
            img.set_matrix(pdfium.PdfMatrix().scale(w * IMAGE_PT_PER_PX, h * IMAGE_PT_PER_PX))
            page.insert_obj(img)
            page.gen_content()
            page.close()
            del f, frame
        warnings.append(f"raster_page_size_assumes_{int(72 / IMAGE_PT_PER_PX)}dpi")
    from omniocr.intake.pdf_text import TextLayer

    layer = TextLayer(dst.raw, spec["pages"], raw=raw)
    missing = set(range(1, len(dst) + 1))
    for ps in spec["pages"]:
        if ps["index"] >= len(dst):
            continue
        page = dst[ps["index"]]
        if media_type == "application/pdf":
            _turn_pdf(page, ps.get("applied_turn", 0))
        if ps.get("page_to_px"):
            to_pt = _inv3(ps["page_to_px"])
        else:
            k = IMAGE_PT_PER_PX
            scan = ps.get("deskew") or {}
            h_pt = scan.get("height", ps["height_px"]) * k
            to_pt = [[k, 0.0, 0.0], [0.0, -k, h_pt], [0.0, 0.0, 1.0]]
            if scan.get("render_to_source"):
                import numpy as np

                to_pt = (np.asarray(to_pt) @ np.asarray(scan["render_to_source"])).tolist()
        matches = set[int]()
        if media_type == "application/pdf" and ps.get("page_to_px") and ps["words"]:
            matches = _existing_segments(page, ps["words"], to_pt)
            if matches:
                preserved += len(matches)
                reused_pages.add(ps["index"] + 1)
        before = placed
        for index, wd in enumerate(ps["words"]):
            if index in matches:
                continue
            poly = wd.get("polygon")
            text = wd.get("text") or ""
            if not poly or not text.strip():
                skipped += 1
                continue
            xs = [p[0] for p in poly]
            ys = [p[1] for p in poly]
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
            p0 = _apply3(to_pt, x0, y1)  # bottom-left in display space
            p1 = _apply3(to_pt, x1, y1)
            p2 = _apply3(to_pt, x0, y0)
            obj = layer.object(dst.raw, text)
            l_, b_, r_, t_ = ctypes.c_float(), ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
            raw.FPDFPageObj_GetBounds(obj, l_, b_, r_, t_)
            nat_w = max(r_.value - l_.value, 1e-3)
            ux, uy = (p1[0] - p0[0]) / nat_w, (p1[1] - p0[1]) / nat_w
            vx, vy = (p2[0] - p0[0]) / 0.9, (p2[1] - p0[1]) / 0.9
            raw.FPDFPageObj_Transform(obj, ux, uy, vx, vy, p0[0] - l_.value * ux, p0[1] - l_.value * uy)
            raw.FPDFPage_InsertObject(page.raw, obj)
            missing.discard(ps["index"] + 1)
            placed += 1
        if placed > before:
            page.gen_content()
        page.close()
    layer.close()
    uncovered = missing - reused_pages
    if uncovered:
        warnings.append("pages_without_added_text")
    dst.save(out)
    dst.close()
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "placed": placed,
                "skipped_without_bbox": skipped,
                "warnings": warnings,
                "pages_without_added_text": sorted(missing),
                "preserved": preserved,
                "pages_without_coverage": sorted(uncovered),
            }
        )
    )
    return 0


CROP_VARIANTS = ("none", "CV22", "CV24", "VSTACK", "CONTRACT_LINE", "NAME_LINE")


def crop(path: str, box: list[int], variant: str, max_pixels: int, out: str) -> int:
    """Crop a rendered page (decoded only here) and optionally apply an allowlisted ROI operator."""
    import cv2
    import numpy as np

    if variant not in CROP_VARIANTS:
        return _fail("BAD_INVOCATION", "variant")
    x0, y0, x1, y1 = box
    if not (x1 > x0 >= 0 and y1 > y0 >= 0):
        return _fail("BAD_INVOCATION", "box")
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        return _fail("PAGE_RENDER_FAILED", "decode")
    h, w = img.shape[:2]
    if x1 > w or y1 > h:
        return _fail("BAD_INVOCATION", "box_outside_page")
    roi = np.ascontiguousarray(img[y0:y1, x0:x1])
    factor, skipped = 1.0, None
    slots: list[Any] | None = None
    if variant in ("CONTRACT_LINE", "NAME_LINE"):
        # Exact 4:5 or 3:5 pixel-edge mapping for a large-type, single-line reread.
        rh, rw = roi.shape[:2]
        if rh % 5 or rw % 5 or rh > 300 or rw * rh > 2_000_000 or min(rh, rw) < 30:
            skipped = "line_extent"
        else:
            n = 4 if variant == "CONTRACT_LINE" else 3
            roi = cv2.resize(roi, (rw * n // 5, rh * n // 5), interpolation=cv2.INTER_CUBIC)
            factor = n / 5
    elif variant == "CV22":
        from omniocr.cv.geometry_ops import SmallTextUpscale

        v = SmallTextUpscale().apply(roi)
        if v.image is None:
            skipped = v.skipped
        else:
            roi, factor = v.image, float(v.params.get("factor", 1.0))
    elif variant == "CV24":
        from omniocr.cv.structure import LinedTable

        v = LinedTable().apply(roi)
        if v.image is None:
            skipped = v.skipped
        else:
            roi = v.layers["text_without_rules"]
    elif variant == "VSTACK":
        from omniocr.cv.base import luma
        from omniocr.cv.vertical import restack

        r = restack(luma(roi))
        if isinstance(r, str):
            skipped = r
        else:
            roi, slots = r.strip, [list(sl) for sl in r.slots]
    if roi.shape[0] * roi.shape[1] > max_pixels:
        return _fail("PIXEL_BUDGET_EXCEEDED", "crop")
    ok, buf = cv2.imencode(".png", roi)
    if not ok:
        return _fail("PAGE_RENDER_FAILED", "encode")
    buf.tofile(out)
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "width_px": int(roi.shape[1]),
                "height_px": int(roi.shape[0]),
                "factor": factor,
                "variant_skipped": skipped,
                **({"slots": slots} if slots is not None else {}),
            }
        )
    )
    return 0


MAX_FORM_FIELDS = 300
_FORM_TYPES = {1: "button", 2: "checkbox", 3: "radio", 4: "combobox", 5: "listbox", 6: "text", 7: "signature"}


def acroform(path: str) -> int:
    """AcroForm field names and types for schema drafting (FR-16.5); field values are never read."""
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    try:
        doc = pdfium.PdfDocument(path)
    except pdfium.PdfiumError:
        return _fail("PDF_CORRUPT", "unreadable document")
    try:
        doc.init_forms()
        env = doc.formenv.raw if doc.formenv is not None else None
        if env is None:
            print(json.dumps({"ok": True, "fields": []}))
            return 0
        seen: dict[str, dict[str, Any]] = {}
        for i in range(min(len(doc), 200)):
            page = doc[i]
            for j in range(raw.FPDFPage_GetAnnotCount(page.raw)):
                annot = raw.FPDFPage_GetAnnot(page.raw, j)
                try:
                    if raw.FPDFAnnot_GetSubtype(annot) != raw.FPDF_ANNOT_WIDGET:
                        continue
                    n = raw.FPDFAnnot_GetFormFieldName(env, annot, None, 0)
                    if n <= 2 or n > 512:
                        continue
                    buf = ctypes.create_string_buffer(n)
                    raw.FPDFAnnot_GetFormFieldName(
                        env, annot, ctypes.cast(buf, ctypes.POINTER(ctypes.c_ushort)), n
                    )
                    name = buf.raw[: n - 2].decode("utf-16-le", "replace")
                    kind = _FORM_TYPES.get(raw.FPDFAnnot_GetFormFieldType(env, annot), "unknown")
                    if name not in seen and kind not in ("button", "unknown"):
                        seen[name] = {"name": name, "kind": kind, "page_index": i}
                    if len(seen) >= MAX_FORM_FIELDS:
                        break
                finally:
                    raw.FPDFPage_CloseAnnot(annot)
        print(json.dumps({"ok": True, "fields": list(seen.values())}, ensure_ascii=False))
        return 0
    finally:
        doc.close()


DENIED_EVENTS = frozenset(
    {
        "socket.__new__",
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.forkpty",
    }
)


def _deny_effects(event: str, _args: tuple[Any, ...]) -> None:
    # Interpreter-level only: native code inside pdfium/OpenCV raises no audit events, so the
    # container's network namespace and read-only root remain the deployment boundary.
    # The parser needs no Pillow expression evaluator (GHSA-rr9w-vmjp-9cg9).
    if event == "import" and _args and _args[0] in {"PIL.ImageMath", "PIL._imagingmath"}:
        raise PermissionError("sandbox: ImageMath denied")
    if event in DENIED_EVENTS:
        raise PermissionError(f"sandbox: {event} denied")


def _reference_droid(path: str) -> bytes | None:
    """Allow the same offline Droid font on machines without the Linux font installation."""
    import hashlib
    from pathlib import Path

    file = Path(path)
    if file.name != "DroidSansFallbackFull.ttf" or not file.is_absolute() or file.is_symlink():
        return None
    try:
        if not file.is_file() or file.stat().st_size != 4033420:
            return None
        with file.open("rb") as f:
            data = f.read(4033421)
    except OSError:
        return None
    digest = "acb6440a713d880a13a21b468ba7cd43f5a2b2934972e51be791c880730777b8"
    return data if hashlib.sha256(data).hexdigest() == digest else None


def cny_templates(out: str, reference: str | None = None) -> int:
    """Only the built-in font allowlist and alphabet. Never load fonts supplied by a document."""
    import io
    from pathlib import Path

    import numpy as np
    from PIL import ImageFont

    from omniocr.engines.cny_glyphs import CHARS, FONTS, _vector

    banks = []
    for name, index in FONTS:
        try:
            if Path(name).is_file():
                font = ImageFont.truetype(name, 56, index=index)
            elif name == FONTS[0][0] and reference and (data := _reference_droid(reference)):
                font = ImageFont.truetype(io.BytesIO(data), 56, index=index)
            else:
                continue
            vectors = []
            for char in CHARS:
                mask = font.getmask(char, mode="L")
                glyph = np.asarray(mask, dtype=np.uint8).reshape(mask.size[::-1])
                if not glyph.any():
                    break
                vectors.append(_vector(glyph))
            if len(vectors) == len(CHARS):
                matrix = np.stack(vectors)
                banks.append(matrix.tobytes())
        except (OSError, ValueError):
            continue
    Path(out).write_bytes(b"".join(banks))
    print(json.dumps({"ok": True, "count": len(banks)}))
    return 0


def _plain_pdf_region(argv: list[str]) -> bool:
    # The optional turn is exact. A further argument requests affine deskew.
    return len(argv) in (11, 12) and argv[0] in ("roi", "roi_pixel_turn")


def main(argv: list[str]) -> int:
    if sys.platform == "darwin":
        import os

        os.environ.pop("__CF_USER_TEXT_ENCODING", None)
    sys.addaudithook(_deny_effects)
    if not argv:
        return _fail("BAD_INVOCATION")
    # Neither PDFium inspection nor the Pillow/NumPy frame decoder uses OpenCV.
    if argv[0] == "inspect" and len(argv) in (3, 4, 5):
        return inspect(
            argv[1],
            argv[2],
            int(argv[3]) if len(argv) >= 4 else None,
            int(argv[4]) if len(argv) == 5 else None,
        )
    # A PDF text overlay and exact quarter turns need no OpenCV transforms.
    if (
        argv[0] in ("render", "crop", "cny_templates")
        or (argv[0] == "searchable" and argv[2:3] != ["application/pdf"])
        or (argv[0] in ("roi", "roi_pixel_turn") and not _plain_pdf_region(argv))
    ):
        import cv2

        cv2.setNumThreads(1)  # per-thread arenas would exhaust RLIMIT_AS
    cmd = argv[0]
    if cmd == "cny_templates" and len(argv) in (2, 3):
        return cny_templates(argv[1], argv[2] if len(argv) == 3 else None)
    if cmd == "office_check" and len(argv) == 3:
        from pathlib import Path

        from omniocr.intake.office import check_package

        try:
            check_package(Path(argv[1]), argv[2])
        except Exception:
            return _fail("OFFICE_UNSUPPORTED")
        sys.stdout.write(json.dumps({"ok": True}))
        return 0
    if (
        cmd == "render"
        and len(argv) in (7, 8, 9, 10)
        and argv[8:]
        in (
            [],
            ["print_script"],
            ["deskew"],
            ["print_script", "deskew"],
            ["recover"],
            ["print_script", "recover"],
            ["recover2"],
            ["print_script", "recover2"],
            ["recover3"],
            ["print_script", "recover3"],
            ["recover4"],
            ["print_script", "recover4"],
            ["recover5"],
            ["print_script", "recover5"],
            ["recover5_hidden_v1"],
            ["print_script", "recover5_hidden_v1"],
        )
    ):
        # A fresh process renders each page on macOS. Only recovery commands need
        # the version registry and its Pydantic models. Options are allowlisted above.
        allow_hidden_scan = "recover5_hidden_v1" in argv[8:]
        recover = any(opt.startswith("recover") for opt in argv[8:])
        compound = None
        if recover:
            from omniocr.domain.scan_recovery import LEGACY, WORKER_OPS

            ops = ["recover5"] if allow_hidden_scan else argv[8:]
            policy = next(k for k, v in WORKER_OPS.items() if v in ops)
            if policy != LEGACY:
                compound = policy
        return render(
            argv[1],
            argv[2],
            int(argv[3]),
            int(argv[4]),
            int(argv[5]),
            argv[6],
            int(argv[7]) if len(argv) >= 8 and argv[7] != "auto" else 0,
            len(argv) >= 8 and argv[7] == "auto",
            "print_script" in argv[8:],
            "deskew" in argv[8:] or recover,
            recover,
            compound,
            allow_hidden_scan,
        )
    if cmd == "raster_pdf" and len(argv) == 6:
        return raster_pdf(argv[1], int(argv[2]), int(argv[3]), int(argv[4]), argv[5])
    if cmd in ("roi", "roi_pixel_turn") and len(argv) in (11, 12, 13):
        return render_roi(
            argv[1],
            int(argv[2]),
            int(argv[3]),
            int(argv[4]),
            [float(v) for v in argv[5:9]],
            int(argv[9]),
            argv[10],
            int(argv[11]) if len(argv) >= 12 else 0,
            cmd == "roi_pixel_turn",
            float(argv[12]) if len(argv) == 13 else 0,
        )
    if cmd == "crop" and len(argv) == 9:
        return crop(argv[1], [int(v) for v in argv[2:6]], argv[6], int(argv[7]), argv[8])
    if cmd == "searchable" and len(argv) == 5:
        return searchable(argv[1], argv[2], argv[3], argv[4])
    if cmd == "acroform" and len(argv) == 2:
        return acroform(argv[1])
    if cmd == "selftest-alloc" and len(argv) == 2:
        _ = bytearray(int(argv[1]))
        return 0
    if cmd == "selftest-spin":
        while True:
            pass
    if cmd == "selftest-env":
        import os
        import resource

        def is_open(fd: int) -> bool:
            try:
                os.fstat(fd)
            except OSError:
                return False
            return True

        sys.stdout.write(
            json.dumps(
                {
                    "ok": True,
                    "env": sorted(os.environ),
                    "cwd": os.getcwd(),
                    "open_fds": [
                        fd for fd in range(resource.getrlimit(resource.RLIMIT_NOFILE)[0]) if is_open(fd)
                    ],
                    "sid_is_self": os.getsid(0) == os.getpid(),
                    "limits": {
                        "cpu": resource.getrlimit(resource.RLIMIT_CPU),
                        "file": resource.getrlimit(resource.RLIMIT_FSIZE),
                        "fds": resource.getrlimit(resource.RLIMIT_NOFILE),
                        "core": resource.getrlimit(resource.RLIMIT_CORE),
                    },
                    "rlimit_as": resource.getrlimit(resource.RLIMIT_AS)[0],
                    "pid": os.getpid(),
                }
            )
        )
        return 0
    if cmd in ("selftest-socket", "selftest-exec"):
        try:
            if cmd == "selftest-socket":
                import socket

                socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()
            else:
                import subprocess

                subprocess.run([sys.executable, "-c", "0"], check=False)
        except PermissionError as exc:
            return _fail("EFFECT_DENIED", str(exc))
        return 0
    return _fail("BAD_INVOCATION")


def _skip_bitmap_imports(event: str, args: tuple[Any, ...]) -> None:
    # PDFium probes optional bitmap converters even for metadata-only operations.
    if event == "import" and args and args[0] in ("PIL.Image", "numpy"):
        raise ImportError("bitmap converters disabled in PDF metadata worker")


def _skip_array_import(event: str, args: tuple[Any, ...]) -> None:
    # PDFium's to_pil converter works without its optional NumPy bridge.
    if event == "import" and args and args[0] == "numpy":
        raise ImportError("array conversion disabled in plain PDF region worker")


def _mac_limits(cpu: str, file_size: str, open_files: str) -> None:
    """Run in the isolated interpreter before any decoder import or access to the input."""
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for kind, raw in (
        (resource.RLIMIT_CPU, cpu),
        (resource.RLIMIT_FSIZE, file_size),
        (resource.RLIMIT_NOFILE, open_files),
    ):
        value = int(raw)
        if value <= 0 or value >= resource.RLIM_INFINITY:
            raise ValueError("finite positive resource limit required")
        resource.setrlimit(kind, (value, value))


if __name__ == "__main__":
    if sys.platform == "darwin" and sys.argv[1:2] == ["--mac-limits"]:
        _mac_limits(sys.argv[2], sys.argv[3], sys.argv[4])
        del sys.argv[1:5]
    # Keep this process-wide optimization confined to disposable CLI workers.
    if sys.argv[1:2] == ["acroform"] or (
        sys.argv[1:2] == ["inspect"] and sys.argv[3:4] == ["application/pdf"]
    ):
        sys.addaudithook(_skip_bitmap_imports)
    elif _plain_pdf_region(sys.argv[1:]):
        sys.addaudithook(_skip_array_import)
    sys.exit(main(sys.argv[1:]))
