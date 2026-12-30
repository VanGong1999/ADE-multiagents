"""Exact response matching and local pixel geometry at the OCR boundary."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from omniocr.engines.base import EngineError, EngineResult, PageInput, ProviderCapabilities, RawObservation
from omniocr.observability.replay import RecordedProvider
from omniocr.pipeline.raster import RasterInput
from omniocr.pipeline.runner import Runner, StageFailure, _OcrCall


def test_replay_disambiguates_modes_and_refuses_changed_input(tmp_path: Path):
    image = tmp_path / "first.png"
    image.write_bytes(b"synthetic byte stream")
    page = PageInput(
        image, 118, 46, 250, 0, "0" * 64, "chi_sim", roi=(10, 20, 128, 66), page_size=(1200, 1400)
    )
    line = replace(page, layout="line")
    amount = replace(page, layout="amount")
    provider = RecordedProvider(
        "FIXTURE",
        "1",
        ProviderCapabilities("FIXTURE", frozenset(), frozenset({"line"}), "render_px", frozenset()),
    )
    legacy = EngineResult("FIXTURE", "1", [], b"legacy", "text/plain", "region")
    provider.recorded[(0, page.roi, "none")] = legacy
    assert provider.recognize(page, 1) == legacy
    for request in (line, amount):
        provider.exact[RasterInput.measure(request)] = EngineResult(
            "FIXTURE", "1", [], request.layout.encode(), "text/plain", "region"
        )
    for request in (amount, line):
        assert provider.recognize(request, 1).raw_payload == request.layout.encode()
    for change in (
        page,
        replace(line, dpi=200),
        replace(line, languages="eng"),
        replace(line, source_sha256="a" * 64),
        replace(line, mixed_contract_spacing=True),
        replace(line, roi=(1, 2, 119, 48)),
        replace(line, input_variant="CV22x1.5"),
        replace(line, page_index=2),
    ):
        with pytest.raises(EngineError):
            provider.recognize(change, 1)
    image.write_bytes(b"changed")
    with pytest.raises(EngineError):
        provider.recognize(line, 1)


def test_edited_input_cannot_cross_the_provider_boundary(tmp_path: Path):
    image = tmp_path / "page.png"
    image.write_bytes(b"original")
    page = PageInput(image, 100, 60, 200, 0, "a" * 64, "eng")
    provider = Mock()
    send = Mock()
    call = _OcrCall(
        "FIXTURE", {}, provider=provider, page_in=page, raster=RasterInput.measure(page), start_send=send
    )
    image.write_bytes(b"modified")
    with pytest.raises(StageFailure, match="changed before dispatch"):
        call.run(1)
    provider.recognize.assert_not_called()
    send.assert_not_called()


def test_rounded_resize_keeps_each_crop_edge_at_its_original_position():
    # A 101 x 31 crop requested at 1.5x rounds to 152 x 46.
    poly = [(0.0, 0.0), (152.0, 0.0), (152.0, 46.0), (0.0, 46.0)]
    response = EngineResult(
        "FIXTURE", "1", [RawObservation("line", "example", poly)], b"", "text/plain", "region"
    )
    out = Runner._roi_candidates(Mock(), Mock(), {"index": 0}, response, "raw", (152 / 101, 46 / 31), 5, 7)
    assert out["cands"][0]["data"]["polygon"] == [[5, 7], [106, 7], [106, 38], [5, 38]]


@pytest.mark.parametrize("glyph_first", [True, False])
def test_glyph_roi_version_never_pins_page_replay(tmp_path: Path, glyph_first: bool):
    page = PageInput(tmp_path / "page.png", 1200, 1400, 200, 0, "0" * 64, "chi_sim")
    glyph = replace(page, layout="cny_words", roi=(0, 0, 100, 100), page_size=(1200, 1400))
    provider = RecordedProvider("E09", None, Mock(spec=ProviderCapabilities))
    records = [("glyph-v1", glyph), ("tesseract-v5", page)]
    for version, request in records if glyph_first else reversed(records):
        provider.bind_version(version, RasterInput.describe(request, "1" * 64, 42))
    assert provider.version() == "tesseract-v5"
