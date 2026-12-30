"""Local Tesseract CLI provider (E09, offline_real). argv only, bounded by a timeout."""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import tempfile
from itertools import pairwise

import cv2
import numpy as np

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
from omniocr.engines.ink_spacing import InkGaps, InkSpacing, latin_boundaries, latin_spacing

_LANGS = re.compile(r"[a-z_]{2,16}(\+[a-z_]{2,16}){0,3}")


class TesseractCliProvider:
    engine_id = "E09"

    def __init__(self, binary: str = "tesseract", psm: int = 4) -> None:
        self.binary = binary
        self.psm = psm
        self._version: str | None = None

    def version(self) -> str | None:
        if self._version is None and shutil.which(self.binary):
            proc = subprocess.run(
                [self.binary, "--version"], capture_output=True, text=True, timeout=10, check=False
            )
            first = (proc.stdout or proc.stderr).splitlines()
            self._version = first[0].strip() if first else None
        return self._version

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE, Capability.RECOGNIZE_REGIONS}),  # any crop is an image
            frozenset({"line", "word"}),
            "render_px",
            frozenset({"tesseract_conf_0_100"}),
            languages=frozenset({"chi_sim", "eng", "osd"}),
            contract="local argv tsv",
        )

    def health(self) -> HealthReport:
        if shutil.which(self.binary) is None:
            return HealthReport(self.engine_id, HealthState.OPEN, "binary not found", probe_cost="free")
        return HealthReport(self.engine_id, HealthState.READY, probe_cost="free")

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if page.layout == "cny_words":
            from omniocr.engines.cny_glyphs import recognize

            if page.roi is None or page.width_px * page.height_px > 2_000_000:
                raise EngineError(EngineErrorCode.UNSUPPORTED, "requires a bounded source crop")
            return recognize(page)
        if not _LANGS.fullmatch(page.languages):
            raise EngineError(EngineErrorCode.CONFIG, "invalid language spec")
        executable = shutil.which(self.binary)
        if executable is None:
            raise EngineError(EngineErrorCode.UNAVAILABLE, "tesseract not installed")
        # Leptonica may reject a symlinked temporary directory such as /tmp on macOS.
        try:
            raster = str(page.image_path.resolve())
        except (OSError, RuntimeError) as exc:
            raise EngineError(EngineErrorCode.UNAVAILABLE, "unreadable raster path") from exc
        argv = [
            os.path.abspath(executable),
            raster,
            "stdout",
            "-l",
            page.languages,
            "--psm",
            "7" if page.layout in ("line", "amount") else str(self.psm),
            *(["-c", "tessedit_char_whitelist=0123456789,.-+()"] if page.layout == "amount" else []),
            "tsv",
        ]
        env = {"OMP_THREAD_LIMIT": "1", "PATH": "/usr/bin:/bin"}
        if os.environ.get("OMNIOCR_PRIVATE_TMP") == "1":
            env["TMPDIR"] = tempfile.gettempdir()
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                timeout=timeout_s,
                check=False,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise EngineError(EngineErrorCode.TIMEOUT, f"{timeout_s}s") from exc
        if proc.returncode != 0:
            raise EngineError(EngineErrorCode.UNAVAILABLE, f"exit {proc.returncode}")
        raw = proc.stdout
        spacing = None
        if page.mixed_contract_spacing:
            gray = cv2.imread(raster, cv2.IMREAD_GRAYSCALE)
            if gray is not None and gray.shape == (page.height_px, page.width_px):
                spacing = InkSpacing(gray.astype(np.uint8, copy=False))
        return EngineResult(
            self.engine_id,
            self.version(),
            parse_tsv(
                raw.decode("utf-8", errors="replace"),
                mixed_spacing=page.mixed_contract_spacing,
                ink=spacing,
                latin=latin_spacing(self.engine_id, page.languages, page.layout),
            ),
            raw,
            "text/tab-separated-values",
            "offline_real",
            lineage="tesseract",
            input_variant=page.input_variant,
        )


def parse_tsv(
    tsv: str, *, mixed_spacing: bool = False, ink: InkSpacing | None = None, latin: bool = False
) -> list[RawObservation]:
    """Lines come from level-4 rows; their text is the join of level-5 words. Word confidences are the
    engine's native 0..100 values; lines carry no native score (Tesseract reports -1 for them)."""
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    required = {"level", "block_num", "par_num", "line_num", "left", "top", "width", "height", "conf", "text"}
    if reader.fieldnames is None or not required <= set(reader.fieldnames):
        raise EngineError(EngineErrorCode.MALFORMED, "unexpected TSV header")
    lines: dict[tuple[int, int, int], list[tuple[float, float]]] = {}
    order: list[tuple[int, int, int]] = []
    words: dict[tuple[int, int, int], list[RawObservation]] = {}
    for row in reader:
        try:
            level = int(row["level"])
            key = (int(row["block_num"]), int(row["par_num"]), int(row["line_num"]))
            left, t, w, h = (int(row[k]) for k in ("left", "top", "width", "height"))
            conf = float(row["conf"])
        except (TypeError, ValueError) as exc:
            raise EngineError(EngineErrorCode.MALFORMED, "bad TSV row") from exc
        poly = [
            (float(left), float(t)),
            (float(left + w), float(t)),
            (float(left + w), float(t + h)),
            (float(left), float(t + h)),
        ]
        if level == 4:
            lines[key] = poly
            order.append(key)
        elif level == 5:
            text = (row["text"] or "").strip()
            if not text:
                continue
            scores = [("tesseract_word_conf", conf, "tesseract_conf_0_100")] if conf >= 0 else []
            words.setdefault(key, []).append(RawObservation("word", text, poly, scores))
    out: list[RawObservation] = []
    for key in order:
        ws = words.get(key, [])
        if not ws:
            continue
        gaps = ink.line(ws, lines[key]) if mixed_spacing and ink is not None else None
        text = _join(ws, mixed_spacing, gaps, latin=latin)
        line_idx = len(out)
        out.append(RawObservation("line", text, lines[key], []))
        for w_obs in ws:
            out.append(
                RawObservation("word", w_obs.text, w_obs.polygon, w_obs.native_scores, parent_index=line_idx)
            )
    return out


def _join(
    words: list[RawObservation], mixed_spacing: bool, gaps: InkGaps | None = None, *, latin: bool = False
) -> str:
    parts = [words[0].text]
    separators = latin_boundaries(words) if latin else set()
    for i, (prev, word) in enumerate(pairwise(words), 1):
        left, right = prev.text[-1], word.text[0]
        if (
            i in separators
            or (_is_ascii_word(left) and _is_ascii_word(right))
            or (
                mixed_spacing
                and (_separated_mixed_words(prev, word) or (gaps and gaps.separates(prev, word)))
            )
        ):
            parts.append(" ")
        parts.append(word.text)
    return "".join(parts)


def _separated_mixed_words(prev: RawObservation, word: RawObservation) -> bool:
    """Use the TSV ink gap for horizontal Latin/Han boundaries on mixed-language lines."""
    left, right = prev.text[-1], word.text[0]
    left_han, right_han = 0x3400 <= ord(left) <= 0x9FFF, 0x3400 <= ord(right) <= 0x9FFF
    ordinal = prev.text.endswith(".") and prev.text[:-1].isascii() and prev.text[:-1].isdigit()
    if not ((left_han and _is_ascii_word(right)) or (right_han and (_is_ascii_word(left) or ordinal))):
        return False
    latin_token = word.text if left_han else prev.text
    # A lone Latin letter beside Han is ambiguous with common single-glyph OCR substitutions.
    if len(latin_token) == 1 and latin_token.isalpha():
        return False
    a, b = prev.polygon, word.polygon
    if not a or not b:
        return False
    height = min(a[2][1] - a[0][1], b[2][1] - b[0][1])
    overlap = min(a[2][1], b[2][1]) - max(a[0][1], b[0][1])
    gap = b[0][0] - a[1][0]
    # A gutter between columns does not establish an inter-word space.
    return height > 0 and overlap >= height / 2 and 0.4 * height <= gap <= height


def _is_ascii_word(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()
