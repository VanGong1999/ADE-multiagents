"""Early limits and bounded literal marker scanning in the isolated inspection path."""

import io
import json

import pytest
from PIL import Image

from omniocr.cv import decode
from omniocr.data_factory.synth import generate
from omniocr.intake import sandbox_worker as worker

MARKERS = worker.ACTIVE_MARKERS + worker.SIGNATURE_MARKERS


@pytest.mark.parametrize("marker", MARKERS)
def test_markers_survive_every_block_split(tmp_path, monkeypatch, marker):
    path = tmp_path / "split.pdf"
    monkeypatch.setattr(worker, "PDF_SCAN_BLOCK", 29)
    for split in range(1, len(marker)):
        path.write_bytes(b"x" * (29 - split) + marker + b"/JS" * 32 + b"/ByteRange")
        assert worker._pdf_markers(str(path), MARKERS) == {marker, b"/JS", b"/ByteRange"}
        assert worker._pdf_markers(str(path), worker.SIGNATURE_MARKERS) == {
            m for m in worker.SIGNATURE_MARKERS if m in path.read_bytes()
        }


def test_scan_uses_bounded_reads_and_matches_whole_file(monkeypatch):
    class Bounded(io.BytesIO):
        def read(self, size=-1):
            assert 0 < size <= worker.PDF_SCAN_BLOCK
            return super().read(size)

    for data in (b"", b"/Ty", b"//Type /S /Typ /ByteRang", b" ".join(MARKERS), b"/JS" * 100000):
        monkeypatch.setattr(worker, "open", lambda *_: Bounded(data), raising=False)
        assert worker._pdf_markers("unused", MARKERS) == {m for m in MARKERS if m in data}


def test_pdf_over_limit_stops_before_marker_or_page_work(tmp_path, monkeypatch, capsys):
    path = tmp_path / "many.pdf"
    path.write_bytes(generate(16, pages=2).pdf)

    def unexpected(*_):
        pytest.fail("over-budget inspection")

    monkeypatch.setattr(worker, "_pdf_markers", unexpected)
    monkeypatch.setattr(worker, "_pdf_features", unexpected)
    assert worker.inspect(str(path), "application/pdf", max_pages=1) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "TOO_MANY_PAGES"


def test_tiff_over_limit_stops_before_decoding_frames(tmp_path, monkeypatch, capsys):
    path = tmp_path / "many.tif"
    img = Image.new("RGB", (40, 40), "white")
    img.save(path, save_all=True, append_images=[img])
    monkeypatch.setattr(decode, "_working_view", lambda *_: pytest.fail("unexpected decode"))
    assert worker.inspect(str(path), "image/tiff", max_pages=1) == 3
    assert json.loads(capsys.readouterr().out)["code"] == "TOO_MANY_PAGES"
