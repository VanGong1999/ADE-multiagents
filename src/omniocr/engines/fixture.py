"""Deterministic provider backed by synthetic ground truth (mock scope), with fault injection."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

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


@dataclass
class FixtureFaults:
    drop_bbox: bool = False
    drop_score: bool = False
    timeout: bool = False
    malformed: bool = False
    truncate_lines: int | None = None
    fail_pages: set[int] = field(default_factory=set)


class SyntheticFixtureProvider:
    engine_id = "FIXTURE"

    def version(self) -> str:
        return "fixture-1"

    def __init__(self, fixture_dir: Path, faults: FixtureFaults | None = None) -> None:
        self.fixture_dir = fixture_dir
        self.faults = faults or FixtureFaults()

    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE, Capability.RECOGNIZE_REGIONS}),
            frozenset({"line"}),
            "render_px",
            frozenset({"fixture_identity_0_1"}),
            contract="synthetic ground truth",
        )

    def health(self) -> HealthReport:
        return HealthReport(self.engine_id, HealthState.READY, probe_cost="free")

    def _gt(self, sha: str) -> dict[str, object]:
        path = self.fixture_dir / f"{sha}.json"
        if not path.exists():
            raise EngineError(EngineErrorCode.UNAVAILABLE, "no fixture for this source")
        data: dict[str, object] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        f = self.faults
        if f.timeout:
            raise EngineError(EngineErrorCode.TIMEOUT, f"fixture timeout after {timeout_s}s")
        if page.page_index in f.fail_pages:
            raise EngineError(EngineErrorCode.UNAVAILABLE, "injected page failure")
        if f.malformed:
            raise EngineError(EngineErrorCode.MALFORMED, "injected malformed payload")
        gt = self._gt(page.source_sha256)
        pages = gt["pages"]
        assert isinstance(pages, list)
        gpage = next((p for p in pages if p["page_index"] == page.page_index), None)
        if gpage is None:
            return EngineResult(
                self.engine_id, self.version(), [], b"[]", "application/json", "mock", lineage="fixture"
            )
        full_w, full_h = page.page_size or (page.width_px, page.height_px)
        sx = full_w / float(gpage["width_pt"])
        sy = full_h / float(gpage["height_pt"])
        obs: list[RawObservation] = []
        lines = gpage["lines"]
        ox, oy, kx, ky = 0.0, 0.0, 1.0, 1.0
        if page.roi is not None:
            ox, oy = float(page.roi[0]), float(page.roi[1])
            rx0, ry0, rx1, ry1 = page.roi
            kx, ky = page.width_px / max(1, rx1 - rx0), page.height_px / max(1, ry1 - ry0)
            slack = 4.0  # an engine that only sees the crop cannot return a line it saw only part of
            lines = [
                ln
                for ln in lines
                if ln["bbox_pt"][0] * sx >= rx0 - slack
                and ln["bbox_pt"][2] * sx <= rx1 + slack
                and ln["bbox_pt"][1] * sy >= ry0 - slack
                and ln["bbox_pt"][3] * sy <= ry1 + slack
            ]
        elif f.truncate_lines is not None:  # simulates a page-level detector miss
            lines = lines[: f.truncate_lines]
        for ln in lines:
            x0, y0, x1, y1 = ln["bbox_pt"]
            px0, px1 = (x0 * sx - ox) * kx, (x1 * sx - ox) * kx
            py0, py1 = (y0 * sy - oy) * ky, (y1 * sy - oy) * ky
            if page.roi is not None:
                px0, py0 = max(0.0, px0), max(0.0, py0)
                px1, py1 = min(float(page.width_px), px1), min(float(page.height_px), py1)
            poly = None if f.drop_bbox else [(px0, py0), (px1, py0), (px1, py1), (px0, py1)]
            scores = [] if f.drop_score else [("fixture_conf", 1.0, "fixture_identity_0_1")]
            obs.append(RawObservation("line", ln["text"], poly, scores))
        payload = json.dumps(
            [{"text": o.text, "polygon": o.polygon, "scores": o.native_scores} for o in obs],
            ensure_ascii=False,
        ).encode()
        return EngineResult(
            self.engine_id, self.version(), obs, payload, "application/json", "mock", lineage="fixture"
        )
