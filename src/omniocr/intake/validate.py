"""Extension + magic-number media validation."""

from __future__ import annotations

from pathlib import PurePosixPath

MEDIA_BY_EXT = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}


class MediaRejected(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


def sniff(head: bytes) -> str | None:
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if (
        head[:2] == b"BM"
        and len(head) >= 18
        and int.from_bytes(head[14:18], "little") in (12, 40, 52, 56, 108, 124)
    ):
        return "image/bmp"
    return None


def safe_filename(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    cleaned = "".join(ch for ch in base if ch.isprintable() and ch not in '<>:"|?*').strip(" .")
    return cleaned[:200] or "upload"


def validate_media(filename: str, head: bytes) -> str:
    ext = PurePosixPath(filename.lower()).suffix
    from omniocr.intake.office import OFFICE, executable

    if ext in OFFICE:
        if not executable():
            raise MediaRejected("OFFICE_UNAVAILABLE", "Office conversion is not enabled")
        if not head.startswith(b"PK\x03\x04"):
            raise MediaRejected("MEDIA_MISMATCH", "expected an unencrypted Office package")
        return OFFICE[ext]
    declared = MEDIA_BY_EXT.get(ext)
    if declared is None:
        raise MediaRejected("UNSUPPORTED_MEDIA", f"extension {ext or '(none)'} not allowed")
    actual = sniff(head)
    if actual is None:
        raise MediaRejected("UNSUPPORTED_MEDIA", "content signature not recognised")
    if actual != declared:
        raise MediaRejected("MEDIA_MISMATCH", f"extension says {declared}, content is {actual}")
    return actual
