"""Inspection must validate frame payloads and match the render's decode record."""

import io
import json
import subprocess
import sys

import pytest
from PIL import Image, ImageCms

from omniocr.cv import decode
from omniocr.intake import sandbox_worker


@pytest.mark.parametrize(
    "mode,fmt",
    [
        ("1", "PNG"),
        ("L", "BMP"),
        ("LA", "PNG"),
        ("P", "PNG"),
        ("RGB", "JPEG"),
        ("CMYK", "JPEG"),
        ("RGBA", "PNG"),
        ("RGBA", "WEBP"),
        ("I;16", "PNG"),
        ("I", "TIFF"),
        ("RGB", "TIFF"),
        ("RGBA", "TIFF"),
    ],
)
def test_inspection_matches_render_without_a_working_view(tmp_path, monkeypatch, capsys, mode, fmt):
    image = Image.new(mode, (60, 37))
    image.paste(255 if mode != "I" else -90, (0, 0, 12, 10))
    opts = {}
    if "A" in mode:
        image.putalpha(0)
        image.paste((12, 37) if mode == "LA" else (12, 25, 78, 37), (1, 3, 13, 8))
    if mode == "P":
        image.putpalette([n for n in range(256) for _ in range(3)])
        opts["transparency"] = 0
    if fmt == "JPEG":
        exif = Image.Exif()
        exif[274] = 6
        opts["exif"] = exif
    if mode == "RGBA" and fmt == "PNG":
        opts["icc_profile"] = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    if fmt == "TIFF":
        opts.update(save_all=True, append_images=[Image.new(mode, (40, 20))])
    path = tmp_path / "original"
    image.save(path, fmt, **opts)
    frames = decode.decode_frames(path.read_bytes())
    monkeypatch.setattr(decode, "_working_view", lambda *_: pytest.fail("unexpected working view"))
    assert sandbox_worker.inspect(str(path), "image/" + fmt.lower()) == 0
    pages = json.loads(capsys.readouterr().out)["pages"]
    for page, frame in zip(pages, frames, strict=True):
        assert page["decode"] == frame.record
        assert (page["height_px"], page["width_px"]) == frame.view.shape[:2]


def test_inspection_reads_pixels_even_when_headers_are_valid(tmp_path, capsys):
    stream = io.BytesIO()
    Image.effect_noise((320, 240), 50).save(stream, "PNG")
    path = tmp_path / "broken.png"
    path.write_bytes(stream.getvalue()[: len(stream.getvalue()) // 2])
    with Image.open(path) as header:
        assert header.size == (320, 240)
    assert sandbox_worker.inspect(str(path), "image/png") == 3
    assert json.loads(capsys.readouterr().out)["code"] == "IMAGE_CORRUPT"


def test_rgb_inspection_skips_numpy_and_opencv(tmp_path):
    path = tmp_path / "input.png"
    Image.new("RGB", (60, 37)).save(path)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; from omniocr.intake.sandbox_worker import main; "
            "rc=main(sys.argv[1:]); assert not {'numpy','cv2'}.intersection(sys.modules); sys.exit(rc)",
            "inspect",
            str(path),
            "image/png",
        ],
        capture_output=True,
        timeout=60,
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L"])
def test_simple_raster_never_clones_full_pillow_frame(monkeypatch, mode):
    stream = io.BytesIO()
    Image.new(mode, (73, 52)).save(stream, "PNG")
    original = Image.Image.copy

    def check(image):
        if image.size == (73, 52) and image.format == "PNG":
            pytest.fail("redundant full-size copy")
        return original(image)

    monkeypatch.setattr(Image.Image, "copy", check)
    frame = decode.decode_frame(stream.getvalue(), 0)
    assert frame.view.shape == (52, 73, 3)
    assert int(frame.view.max()) == (255 if mode == "RGBA" else 0)


@pytest.mark.parametrize("fmt", ["PNG", "WEBP"])
def test_animated_frame_inspection_keeps_per_frame_alpha_and_full_pixels(tmp_path, capsys, fmt):
    path = tmp_path / "animation"
    frames = [Image.new("RGBA", (29, 21), (40, 80, 120, a)) for a in (0, 17, 255)]
    frames[0].save(path, fmt, save_all=True, append_images=frames[1:], lossless=True)
    assert sandbox_worker.inspect(str(path), "image/" + fmt.lower()) == 0
    pages = json.loads(capsys.readouterr().out)["pages"]
    rendered = decode.decode_frames(path.read_bytes())
    assert len(rendered) == 3
    for page, frame in zip(pages, rendered, strict=True):
        assert page["decode"] == frame.record
        assert frame.view.shape == (21, 29, 3)
    assert [page["decode"].get("alpha_valid_fraction", 1) for page in pages] == [0, 1, 1]
