"""Raster decode contract (CV33/CV34, FR-36.1). Runs only inside the sandbox worker process.

Produces an 8-bit working view plus a record of what the source really was (mode, bit depth, palette,
TIFF photometric, alpha / premultiplication, ICC, EXIF orientation applied once). The source bytes are
never modified; unknown encodings fail explicitly instead of being clipped or inverted silently.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Generator
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

CONVERSION_PIXELS = 262_144
EXIF_ORIENTATION = 0x0112
MAX_FRAME_PIXELS = 100_000_000
MAX_FRAMES = 500
SUPPORTED_MODES = {
    "1",
    "L",
    "P",
    "RGB",
    "RGBA",
    "RGBa",
    "LA",
    "La",
    "CMYK",
    "I;16",
    "I;16B",
    "I;16L",
    "I",
    "PA",
}


class DecodeError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass
class DecodedFrame:
    index: int
    view: NDArray[np.uint8]  # H×W×3 BGR, composited over white where alpha exists
    alpha: NDArray[np.uint8] | None
    record: dict[str, Any] = field(default_factory=dict)


def _to_u8(
    arr: NDArray[Any], black: float | None, white: float | None
) -> tuple[NDArray[np.uint8], dict[str, Any]]:
    import numpy as np

    lo = float(arr.min()) if black is None else black
    hi = float(arr.max()) if white is None else white
    if hi <= lo:
        return np.zeros(arr.shape, np.uint8) if hi == 0 else np.full(arr.shape, 255, np.uint8), {
            "range": [lo, hi],
            "degenerate_range": True,
        }
    out = np.empty(arr.size, dtype=np.uint8)
    flat = arr.reshape(-1)
    for start in range(0, arr.size, CONVERSION_PIXELS):
        part = flat[start : start + CONVERSION_PIXELS].astype(np.float64)
        out[start : start + len(part)] = np.clip((part - lo) * 255.0 / (hi - lo), 0, 255).round()
    return out.reshape(arr.shape), {"range": [lo, hi], "clipped": bool(arr.min() < lo or arr.max() > hi)}


def decode_frames(
    data: bytes,
    *,
    max_frames: int = MAX_FRAMES,
    max_frame_pixels: int = MAX_FRAME_PIXELS,
    black: float | None = None,
    white: float | None = None,
) -> list[DecodedFrame]:
    """Compatibility entry point for callers that explicitly need all pixel arrays."""
    return list(
        iter_frames(data, max_frames=max_frames, max_frame_pixels=max_frame_pixels, black=black, white=white)
    )


def decode_frame(data: bytes, index: int, *, max_frame_pixels: int = MAX_FRAME_PIXELS) -> DecodedFrame:
    """Seek directly to the requested frame. Never retain sibling working views."""
    with closing(iter_frames(data, index=index, max_frame_pixels=max_frame_pixels)) as frames:
        return next(frames)


def iter_frames(
    data: bytes,
    *,
    index: int | None = None,
    oversized_indices: list[int] | None = None,
    max_frames: int = MAX_FRAMES,
    max_frame_pixels: int = MAX_FRAME_PIXELS,
    black: float | None = None,
    white: float | None = None,
) -> Generator[DecodedFrame, None, None]:
    with closing(_opened_frames(data, index, oversized_indices, max_frames, max_frame_pixels)) as frames:
        for i, im, src_hash in frames:
            yield _working_view(im, i, src_hash, black, white)


def _opened_frames(
    data: bytes,
    index: int | None,
    oversized_indices: list[int] | None,
    max_frames: int,
    max_frame_pixels: int,
) -> Generator[tuple[int, Any, str], None, None]:
    """The borrowed Pillow image is only valid until the next seek."""
    from PIL import Image, UnidentifiedImageError

    src_hash = hashlib.sha256(data).hexdigest()
    try:
        with Image.open(io.BytesIO(data), formats=("BMP", "JPEG", "PNG", "TIFF", "WEBP")) as im:
            n = getattr(im, "n_frames", 1)
            if n > max_frames:
                raise DecodeError("LIMIT_EXCEEDED", f"frames={n}")
            if index is not None and not 0 <= index < n:
                raise DecodeError("FRAME_OUT_OF_RANGE")
            for i in range(n) if index is None else (index,):
                im.seek(i)
                if im.width * im.height > min(max_frame_pixels, MAX_FRAME_PIXELS):
                    # Only inspection can retain individual frame failures. Decoders
                    # requesting a working view must always get an explicit error.
                    if oversized_indices is not None and index is None:
                        oversized_indices.append(i)
                        continue
                    raise DecodeError("PIXEL_LIMIT", f"frame {i} {im.width}x{im.height}")
                yield i, im, src_hash
    except UnidentifiedImageError as exc:
        raise DecodeError("UNSUPPORTED_ENCODING") from exc
    except Image.DecompressionBombError as exc:
        raise DecodeError("PIXEL_LIMIT", "header exceeds the decoder bomb limit") from exc


def _bgr_pixels(image: Any, alpha: NDArray[np.uint8] | None = None) -> NDArray[np.uint8]:
    """Pack BGR in tiles. If provided, fill the alpha output and composite over white."""
    import numpy as np

    width, height = image.size
    result = np.empty((height, width, 3), dtype=np.uint8)
    step_x = min(width, CONVERSION_PIXELS)
    step_y = max(1, CONVERSION_PIXELS // step_x)
    for y in range(0, height, step_y):
        bottom = min(height, y + step_y)
        for x in range(0, width, step_x):
            right = min(width, x + step_x)
            tile = image if width * height <= CONVERSION_PIXELS else image.crop((x, y, right, bottom))
            if alpha is not None:
                alpha[y:bottom, x:right] = np.asarray(tile.getchannel("A"))
            if tile.mode != "RGB":
                tile = tile.convert("RGB")
            dst = result[y:bottom, x:right]
            pixels = np.frombuffer(tile.tobytes("raw", "BGR"), np.uint8).reshape(dst.shape)
            if alpha is None:
                dst[:] = pixels
            else:
                af = alpha[y:bottom, x:right, None].astype(np.float32) / 255.0
                dst[:] = np.clip(pixels.astype(np.float32) * af + 255.0 * (1 - af), 0, 255).round()
    return result


def _prepare(im: Any, src_hash: str) -> tuple[Any, dict[str, Any]]:
    """Decode and apply source-dependent transforms before either consumer."""
    from PIL import ImageOps

    # Full load is required even for metadata. TIFF copies retain the original
    # frame-local EXIF semantics instead of consulting the container's tags.
    if im.format != "TIFF":
        im.load()
        fr = im
    else:
        fr = im.copy()
    rec: dict[str, Any] = {
        "format": im.format,
        "mode": fr.mode,
        "size": list(fr.size),
        "source_sha256": src_hash,
        "bits": {"1": 1, "L": 8, "P": 8, "I;16": 16, "I;16B": 16, "I;16L": 16, "I": 32}.get(fr.mode, 8),
        "palette": fr.mode in ("P", "PA"),
        "photometric": None,
        "icc": "icc_profile" in fr.info,
        "premultiplied": fr.mode in ("RGBa", "La"),
        "exif_orientation": None,
        "exif_applied": False,
        "dtype_source": None,
    }
    if fr.mode not in SUPPORTED_MODES:
        raise DecodeError("UNSUPPORTED_MODE", fr.mode)
    tags = getattr(im, "tag_v2", None)
    if tags is not None and 262 in tags:
        rec["photometric"] = int(tags[262])
    orient = fr.getexif().get(EXIF_ORIENTATION)
    if orient and orient != 1:
        rec["exif_orientation"] = int(orient)
        fr = ImageOps.exif_transpose(fr)
        rec["exif_applied"] = True
    if rec["icc"]:
        from PIL import ImageCms

        try:
            prof = ImageCms.ImageCmsProfile(io.BytesIO(fr.info["icc_profile"]))
            srgb = ImageCms.createProfile("sRGB")
            target = "RGBA" if "A" in fr.mode else "RGB"
            if fr.mode == "CMYK":
                target = "RGB"
            conv = ImageCms.profileToProfile(fr, prof, srgb, outputMode=target)
            if conv is None:
                raise ValueError("icc conversion produced no image")
            fr = conv
            rec["color_conversion"] = "icc_to_srgb"
        except Exception as exc:  # noqa: BLE001 - corrupt profile → record and fall back explicitly
            rec["color_conversion"] = f"icc_failed:{type(exc).__name__}"
    if fr.mode in ("RGBa", "La"):
        fr = fr.convert("RGBA" if fr.mode == "RGBa" else "LA")
    if fr.mode in ("P", "PA"):
        fr = fr.convert("RGBA" if ("transparency" in fr.info or fr.mode == "PA") else "RGB")
    if fr.mode == "CMYK":
        rec["color_conversion"] = rec.get("color_conversion") or "naive_cmyk"
    rec["view_dtype"] = "uint8"
    rec["view_shape"] = [fr.height, fr.width, 3]
    return fr, rec


def inspect_frames(
    data: bytes, *, oversized_indices: list[int], max_frames: int, max_frame_pixels: int
) -> Generator[tuple[int, dict[str, Any]], None, None]:
    """Validate every permitted frame without building a throwaway OCR raster."""
    with closing(_opened_frames(data, None, oversized_indices, max_frames, max_frame_pixels)) as frames:
        for i, im, src_hash in frames:
            fr, rec = _prepare(im, src_hash)
            if fr.mode in ("RGBA", "LA"):
                # Pillow returns one concatenated histogram per band, alpha last.
                transparent = fr.histogram()[-256]
                pixels = fr.width * fr.height
                rec["composited_over"] = "white"
                rec["alpha_valid_fraction"] = (pixels - transparent) / pixels
            elif fr.mode in ("I;16", "I;16B", "I;16L", "I"):
                import numpy as np

                arr = np.asarray(fr)
                rec["dtype_source"] = str(arr.dtype)
                lo, hi = float(arr.min()), float(arr.max())
                rec["range"] = [lo, hi]
                if hi <= lo:
                    rec["degenerate_range"] = True
                else:
                    rec["clipped"] = False
                del arr
            del fr
            yield i, rec


def _working_view(im: Any, i: int, src_hash: str, black: float | None, white: float | None) -> DecodedFrame:
    import numpy as np

    fr, rec = _prepare(im, src_hash)
    alpha: NDArray[np.uint8] | None = None
    if fr.mode in ("I;16", "I;16B", "I;16L", "I"):
        arr = np.asarray(fr)
        rec["dtype_source"] = str(arr.dtype)
        g8, info = _to_u8(arr, black, white)
        rec.update(info)
        view = np.repeat(g8[:, :, None], 3, axis=2)
    elif fr.mode == "1":
        g8 = np.asarray(fr.convert("L"))
        view = np.repeat(g8[:, :, None], 3, axis=2)
    elif fr.mode == "L":
        g8 = np.asarray(fr)
        view = np.repeat(g8[:, :, None], 3, axis=2)
    elif fr.mode in ("RGBA", "LA"):
        # Keep float intermediates bounded even for large transparent scans.
        alpha = np.empty((fr.height, fr.width), dtype=np.uint8)
        view = _bgr_pixels(fr, alpha)
        rec["composited_over"] = "white"
        rec["alpha_valid_fraction"] = float(np.count_nonzero(alpha) / alpha.size)
    else:
        view = _bgr_pixels(fr)
    return DecodedFrame(i, view, alpha, rec)


def rendered_bgr(path: Path, width: int, height: int) -> NDArray[np.uint8]:
    """Read one internal PNG in the OCR worker, never an original upload."""
    from PIL import Image

    if min(width, height) < 1 or width * height > 25_000_000:
        raise DecodeError("PIXEL_LIMIT")
    with Image.open(path, formats=["PNG"]) as image:
        if image.size != (width, height) or getattr(image, "n_frames", 1) != 1:
            raise DecodeError("INVALID_RENDER")
        return _bgr_pixels(image)
