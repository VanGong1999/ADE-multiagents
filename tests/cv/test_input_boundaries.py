"""FR-36.1 / CV33 / CV34: decode records, equivalent glyphs across encodings, EXIF once, alpha/ICC."""

from __future__ import annotations

import hashlib
import io

import cv2
import numpy as np
import pytest
from PIL import Image, ImageCms, ImageOps

from omniocr.cv import fixtures as fx
from omniocr.cv.base import ink_mask, luma
from omniocr.cv.decode import DecodeError, decode_frames


@pytest.fixture(scope="module")
def glyphs() -> np.ndarray:
    return luma(fx.text_page(400, 300, lines=5, seed=2).image)


def _bytes(im: Image.Image, fmt: str, **kw: object) -> bytes:
    b = io.BytesIO()
    im.save(b, format=fmt, **kw)
    return b.getvalue()


def _ink_iou(a: np.ndarray, b: np.ndarray) -> float:
    ma, mb = ink_mask(luma(a)), ink_mask(luma(b))
    return float((ma & mb).sum() / max(1, (ma | mb).sum()))


def test_cv33_equivalent_glyphs_across_bit_depths(glyphs: np.ndarray) -> None:
    ref = Image.fromarray(glyphs)
    bw = ref.point(lambda v: 255 if v > 128 else 0).convert("1")
    pal = ref.convert("P", palette=Image.Palette.ADAPTIVE, colors=8)
    g16 = Image.fromarray(glyphs.astype(np.uint16) * 257)
    variants = {
        "png8": _bytes(ref, "PNG"),
        "png1": _bytes(bw, "PNG"),
        "tiff1_group4": _bytes(bw, "TIFF", compression="group4"),
        "palette": _bytes(pal, "PNG"),
        "png16": _bytes(g16, "PNG"),
    }
    base = decode_frames(variants["png8"])[0]
    for name, data in variants.items():
        f = decode_frames(data)[0]
        assert f.view.dtype == np.uint8 and f.view.shape == base.view.shape, name
        assert _ink_iou(f.view, base.view) > 0.9, name
    assert decode_frames(variants["png16"])[0].record["bits"] == 16
    assert decode_frames(variants["palette"])[0].record["palette"] is True
    assert decode_frames(variants["tiff1_group4"])[0].record["photometric"] in (0, 1)


def test_cv33_sixteen_bit_uses_real_range_not_clipping(glyphs: np.ndarray) -> None:
    narrow = (1000 + glyphs.astype(np.uint16) * 8).astype(np.uint16)  # 1000..3040 of 65535
    f = decode_frames(_bytes(Image.fromarray(narrow), "PNG"))[0]
    assert f.record["range"] == [1000.0, 3040.0] and f.record["clipped"] is False
    assert _ink_iou(f.view, np.repeat(glyphs[:, :, None], 3, 2)) > 0.95
    explicit = decode_frames(_bytes(Image.fromarray(narrow), "PNG"), black=0, white=65535)[0]
    assert int(explicit.view.max()) <= 13  # honoured black/white points, no silent stretch


def test_cv33_tiff_min_is_white_not_inverted(glyphs: np.ndarray) -> None:
    bw = Image.fromarray(glyphs).point(lambda v: 255 if v > 128 else 0).convert("1")
    data = _bytes(bw, "TIFF", compression="group4")
    f = decode_frames(data)[0]
    assert _ink_iou(f.view, np.repeat(glyphs[:, :, None], 3, 2)) > 0.9
    assert float(f.view.mean()) > 200  # paper stays white


def test_cv34_alpha_composited_over_white_and_kept(glyphs: np.ndarray) -> None:
    rgba = np.zeros((*glyphs.shape, 4), np.uint8)
    rgba[:, :, :3] = 0
    rgba[:, :, 3] = 255 - glyphs  # ink opaque, paper transparent
    stamp = rgba.copy()
    stamp[200:260, 300:380, :3] = (200, 30, 30)
    stamp[200:260, 300:380, 3] = 40  # low-opacity mark
    f = decode_frames(_bytes(Image.fromarray(stamp, "RGBA"), "PNG"))[0]
    assert f.alpha is not None and np.array_equal(f.alpha, stamp[:, :, 3])
    assert f.record["composited_over"] == "white" and 0 < f.record["alpha_valid_fraction"] < 1
    assert _ink_iou(f.view, np.repeat(glyphs[:, :, None], 3, 2)) > 0.9
    roi = f.view[205:255, 305:375]
    assert roi.min() > 180  # faint mark: no dark halo, no fake glyph


def test_cv34_premultiplied_alpha_recorded() -> None:
    im = Image.new("RGBa", (40, 40), (100, 100, 100, 128))
    f = decode_frames(_bytes(im.convert("RGBA"), "PNG"))[0]
    assert f.record["premultiplied"] is False
    assert f.alpha is not None


def test_cv34_icc_and_cmyk_conversions_recorded(glyphs: np.ndarray) -> None:
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    rgb = Image.fromarray(np.repeat(glyphs[:, :, None], 3, 2))
    with_icc = decode_frames(_bytes(rgb, "PNG", icc_profile=srgb))[0]
    assert with_icc.record["icc"] is True and with_icc.record["color_conversion"] == "icc_to_srgb"
    assert _ink_iou(with_icc.view, decode_frames(_bytes(rgb, "PNG"))[0].view) > 0.98
    cmyk = decode_frames(_bytes(rgb.convert("CMYK"), "JPEG", quality=95))[0]
    assert cmyk.record["mode"] == "CMYK" and cmyk.record["color_conversion"]
    assert _ink_iou(cmyk.view, rgb_to_bgr(rgb)) > 0.8


def rgb_to_bgr(im: Image.Image) -> np.ndarray:
    return np.ascontiguousarray(np.asarray(im)[:, :, ::-1])


@pytest.mark.parametrize("orientation", range(1, 9))
def test_exif_orientation_applied_exactly_once(orientation: int) -> None:
    page, _ = fx.anchor_page(200, 300)
    page[40:60, 40:120] = 0  # asymmetric bar so mirror/rotation are distinguishable
    im = Image.fromarray(page[:, :, ::-1])
    exif = Image.Exif()
    exif[0x0112] = orientation
    data = _bytes(im, "JPEG", exif=exif, quality=98)
    f = decode_frames(data)[0]
    expected = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    assert np.abs(f.view.astype(int) - rgb_to_bgr(expected).astype(int)).max() <= 2
    assert f.record["exif_applied"] is (orientation != 1)
    # re-decoding the working view (EXIF already applied, none carried) never transforms again
    again = decode_frames(cv2.imencode(".png", f.view)[1].tobytes())[0]
    assert again.record["exif_applied"] is False and np.array_equal(again.view, f.view)


def test_unknown_encoding_fails_explicitly() -> None:
    with pytest.raises(DecodeError) as exc:
        decode_frames(b"\x00\x01garbage" * 10)
    assert exc.value.code == "UNSUPPORTED_ENCODING"


def test_source_bytes_hash_unchanged_and_recorded(glyphs: np.ndarray) -> None:
    data = _bytes(Image.fromarray(glyphs), "PNG")
    before = hashlib.sha256(data).hexdigest()
    f = decode_frames(data)[0]
    assert f.record["source_sha256"] == before == hashlib.sha256(data).hexdigest()
    for k in (
        "mode",
        "bits",
        "palette",
        "photometric",
        "icc",
        "premultiplied",
        "exif_orientation",
        "exif_applied",
        "view_dtype",
        "view_shape",
    ):
        assert k in f.record


def test_selected_tiff_decodes_only_requested_pixels(monkeypatch):
    from omniocr.cv import decode

    pages = [Image.new("L", (20 + i, 12), 15 * i) for i in range(5)]
    blob = _bytes(pages[0], "TIFF", save_all=True, append_images=pages[1:])
    copied = []
    original = Image.Image.copy

    def record(image):
        copied.append(image.width)
        return original(image)

    monkeypatch.setattr(Image.Image, "copy", record)
    frame = decode.decode_frame(blob, 3, max_frame_pixels=23 * 12)
    assert copied == [23]
    assert frame.index == 3 and frame.view.shape == (12, 23, 3) and np.all(frame.view == 45)
    for bad_index in (-1, 5):
        with pytest.raises(DecodeError, match="FRAME_OUT_OF_RANGE"):
            decode.decode_frame(blob, bad_index)
    with pytest.raises(DecodeError, match="PIXEL_LIMIT"):
        decode.decode_frame(blob, 3, max_frame_pixels=23 * 12 - 1)
    assert copied == [23]


def test_stream_matches_eager_for_mixed_frames_and_releases_previous_view():
    import weakref

    from omniocr.cv import decode

    pages = [Image.new(mode, (35, 15), 50) for mode in ("L", "RGB", "RGBA")]
    blob = _bytes(pages[0], "TIFF", save_all=True, append_images=pages[1:])
    frames = decode.iter_frames(blob)
    ref = weakref.ref(next(frames).view)
    second = next(frames)
    assert ref() is None
    assert second.index == 1 and next(frames).index == 2
    for f in decode_frames(blob):
        selected = decode.decode_frame(blob, f.index)
        assert selected.record == f.record
        assert np.array_equal(selected.view, f.view)
        assert np.array_equal(selected.alpha, f.alpha)


def test_worker_decoder_rejects_formats_outside_upload_contract():
    with pytest.raises(DecodeError, match="UNSUPPORTED_ENCODING"):
        decode_frames(_bytes(Image.new("RGB", (30, 20)), "GIF"))


@pytest.mark.parametrize("mode", ["RGBA", "LA", "I;16", "I"])
def test_bounded_conversion_matches_whole_frame_math(mode, monkeypatch):
    from omniocr.cv import decode

    monkeypatch.setattr(decode, "CONVERSION_PIXELS", 23)
    original_channel = Image.Image.getchannel

    def bounded_channel(self, channel):
        assert self.width * self.height <= decode.CONVERSION_PIXELS
        return original_channel(self, channel)

    monkeypatch.setattr(Image.Image, "getchannel", bounded_channel)
    rng = np.random.default_rng(77)
    if mode in {"LA", "RGBA"}:
        data = rng.integers(0, 256, (18, 35, 2 if mode == "LA" else 4), dtype=np.uint8)
        im = Image.fromarray(data)
        assert im.mode == mode
        out = decode_frames(_bytes(im, "PNG"))[0]
        base = np.asarray(im.convert("RGB")).astype(np.float32)
        alpha = data[:, :, -1]
        af = alpha.astype(np.float32)[:, :, None] / 255.0
        expected = np.clip(base * af + 255.0 * (1 - af), 0, 255).round().astype(np.uint8)
        assert np.array_equal(out.alpha, alpha)
        assert out.record["alpha_valid_fraction"] == float((alpha > 0).mean())
    else:
        data = rng.integers(0, 65536, (18, 35), dtype=np.uint16)
        if mode == "I":
            data = data.astype(np.int32) - 250
        im = Image.fromarray(data)
        assert im.mode == mode
        out = decode_frames(_bytes(im, "TIFF"), black=512, white=31000)[0]
        expected = np.repeat(
            np.clip((data.astype(np.float64) - 512) * 255.0 / (31000 - 512), 0, 255)
            .round()
            .astype(np.uint8)[:, :, None],
            3,
            axis=2,
        )
        assert out.record["clipped"]
    assert np.array_equal(out.view, expected[:, :, ::-1])
    assert out.view.flags.c_contiguous


@pytest.mark.parametrize("mode", ["RGB", "RGBA", "L", "LA", "P", "1", "I;16"])
def test_bounded_internal_bgr_matches_full_conversion(mode, monkeypatch, tmp_path):
    from omniocr.cv import decode

    rng = np.random.default_rng(4096)
    data = rng.integers(0, 256, size=(17, 29, 4), dtype=np.uint8)
    image = Image.fromarray(data[:, :, :3] if mode == "P" else data).convert(mode)
    path = tmp_path / "internal.png"
    image.save(path)
    with Image.open(path) as original:
        expected = np.asarray(original.convert("RGB"))[:, :, ::-1].copy()
    monkeypatch.setattr(decode, "CONVERSION_PIXELS", 19)
    convert = Image.Image.convert

    def check_size(self, *args, **kwargs):
        assert self.width * self.height <= 19
        return convert(self, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "convert", check_size)
    result = decode.rendered_bgr(path, image.width, image.height)
    assert result.flags.c_contiguous and result.flags.writeable
    assert np.array_equal(result, expected)
