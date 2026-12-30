"""Opt-in local PP-OCRv5 Mobile. No endpoint, model download or accelerator fallback."""

import json
import math
import os
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

from omniocr.engines import ppv5_worker as worker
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
from omniocr.engines.contract import check_result

VERSION = f"ppv5-mobile-1/ort-{worker.RUNTIME}"
SCALE = "ctc_token_max_mean_0_1"


def observations(payload: bytes) -> list[RawObservation]:
    """Reject incomplete or unbound responses before persistence."""
    if len(payload) > 4 * 1024 * 1024:
        raise EngineError(EngineErrorCode.TRUNCATED)
    try:
        data = json.loads(payload)
        if data["models"] != worker.DIGESTS or data["runtime"] != worker.RUNTIME:
            raise EngineError(EngineErrorCode.DRIFT)
        lines = data["lines"]
        if not isinstance(lines, list) or len(lines) > worker.MAX_LINES:
            raise ValueError
        result = []
        for row in lines:
            text, score, points = row["text"], row["score"], row["polygon"]
            if (
                not isinstance(text, str)
                or not text.strip()
                or len(text) > 2048
                or type(score) not in (float, int)
                or not 0 <= score <= 1
                or not isinstance(points, list)
                or len(points) != 4
                or not all(
                    isinstance(pt, list)
                    and len(pt) == 2
                    and all(type(n) in (int, float) and math.isfinite(n) for n in pt)
                    for pt in points
                )
            ):
                raise ValueError
            result.append(
                RawObservation(
                    "line", text, [(x, y) for x, y in points], [("ctc_token_max_mean", score, SCALE)]
                )
            )
        return result
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise EngineError(EngineErrorCode.MALFORMED) from None


class MobileSetupError(ValueError):
    """The opted-in runtime or model bundle is unavailable."""


class MobileCPU:
    engine_id = "E10"

    def __init__(self, folder: Path):
        try:
            self.root = folder.resolve(strict=True)
            self.stop = self.root / "disabled"
            if metadata.version("onnxruntime") != worker.RUNTIME or self.stop.exists():
                raise ValueError("runtime unavailable")
            for task in worker.DIGESTS:
                worker.model_bytes(self.root, task)
        except (metadata.PackageNotFoundError, OSError, ValueError):
            raise MobileSetupError(
                "PP-OCRv5 Mobile requires the pinned CPU runtime and both checked models"
            ) from None

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE}),
            frozenset({"line"}),
            "render_px",
            frozenset({SCALE}),
            languages=frozenset({"chi_sim", "eng"}),
            max_pixels=worker.MAX_PIXELS,
            contract="local PP-OCRv5 Mobile DB + CTC v1",
        )

    def version(self) -> str:
        return VERSION

    def health(self) -> HealthReport:
        return HealthReport(self.engine_id, HealthState.DISABLED if self.stop.exists() else HealthState.READY)

    def permits_input(self, index: int, source: str, raster: str) -> bool:
        return not self.stop.exists()

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        if page.roi is not None:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        return self._infer(page, timeout_s)

    def recognize_band(self, page: PageInput, timeout_s: float) -> EngineResult:
        from omniocr.repair.mobile_band import valid_roi

        if (
            not page.roi
            or not page.page_size
            or page.dpi != 400
            or page.input_variant != "PDF400x2.00"
            or not valid_roi(list(page.roi))
            or page.roi[2] != page.page_size[0]
            or page.roi[3] > page.page_size[1]
            or page.roi[3] - page.roi[1] >= page.page_size[1]
            or abs(page.width_px - 2 * page.roi[2]) > 1
            or abs(page.height_px - 2 * (page.roi[3] - page.roi[1])) > 1
            or page.width_px * page.height_px > 4_500_000
        ):
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        return self._infer(page, timeout_s)

    def _infer(self, page: PageInput, timeout_s: float) -> EngineResult:
        if self.stop.exists():
            raise EngineError(EngineErrorCode.DISABLED)
        if (
            page.layout != "page"
            or min(page.width_px, page.height_px) < 1
            or page.width_px * page.height_px > worker.MAX_PIXELS
            or page.languages not in {"chi_sim", "eng", "chi_sim+eng", "eng+chi_sim"}
        ):
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise EngineError(EngineErrorCode.TIMEOUT)
        argv = [
            sys.executable,
            "-I",
            "-B",
            worker.__file__,
            str(self.root),
            str(page.image_path.resolve()),
            str(page.width_px),
            str(page.height_px),
            "band" if page.roi else "page",
        ]
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                timeout=min(timeout_s, 90),
                check=False,
                env={
                    "PATH": os.defpath,
                    "LC_ALL": "C.UTF-8",
                    "TMPDIR": tempfile.gettempdir(),
                    "OPENBLAS_NUM_THREADS": "1",
                    "OMP_NUM_THREADS": "1",
                    "CUDA_VISIBLE_DEVICES": "",
                    "OPENCV_IO_MAX_IMAGE_PIXELS": str(worker.MAX_PIXELS),
                },
            )
        except subprocess.TimeoutExpired:
            raise EngineError(EngineErrorCode.TIMEOUT) from None
        except OSError:
            raise EngineError(EngineErrorCode.UNAVAILABLE) from None
        if self.stop.exists():
            raise EngineError(EngineErrorCode.DISABLED)
        if proc.returncode:
            raise EngineError(
                EngineErrorCode.TRUNCATED if proc.returncode == 4 else EngineErrorCode.UNAVAILABLE
            )
        result = EngineResult(
            self.engine_id,
            self.version(),
            observations(proc.stdout),
            proc.stdout,
            "application/json",
            "offline_real",
            model="PP-OCRv5_mobile",
            backend="onnxruntime-cpu",
            lineage="ppocrv5-mobile",
            input_variant=page.input_variant,
        )
        check_result(result, page, self.capabilities())
        return result
