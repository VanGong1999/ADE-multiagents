"""Build a document-local Unicode map for an invisible PDF text layer."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any


def _cmap(chars: list[str]) -> bytes:
    rows = [
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap",
        "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
        "/CMapName /OmniOCR-UCS def /CMapType 2 def",
        "1 begincodespacerange <0000> <FFFF> endcodespacerange",
    ]
    for start in range(0, len(chars), 100):
        group = chars[start : start + 100]
        rows.append(f"{len(group)} beginbfchar")
        rows.extend(
            f"<{cid:04X}> <{ch.encode('utf-16-be').hex().upper()}>" for cid, ch in enumerate(group, start + 1)
        )
        rows.append("endbfchar")
    rows.append("endcmap CMapName currentdict /CMap defineresource pop end end")
    return ("\n".join(rows) + "\n").encode("ascii")


class TextLayer:
    def __init__(self, document: Any, pages: list[dict[str, Any]], *, raw: Any) -> None:
        # Only the sandbox worker owns the PDFium binding.
        self._raw = raw
        chars = sorted({ch for p in pages for wd in p["words"] for ch in wd.get("text") or ""})
        if len(chars) > 65535:
            raise ValueError("too many unique characters")
        self.codes = {ch: i for i, ch in enumerate(chars, 1)}
        data = Path(__file__).with_name("ocr_metrics.ttf").read_bytes()
        mapping = b"\x00\x00" + b"\x00\x01" * len(chars)
        self.font = raw.FPDFText_LoadCidType2Font(
            document,
            (ctypes.c_ubyte * len(data)).from_buffer_copy(data),
            len(data),
            _cmap(chars),
            (ctypes.c_ubyte * len(mapping)).from_buffer_copy(mapping),
            len(mapping),
        )
        if not self.font:
            raise ValueError("could not create Unicode font")

    def object(self, document: Any, text: str) -> Any:
        raw = self._raw
        obj = raw.FPDFPageObj_CreateTextObj(document, self.font, ctypes.c_float(1.0))
        if not obj:
            raise ValueError("could not create text object")
        codes = (ctypes.c_uint * len(text))(*(self.codes[ch] for ch in text))
        if not raw.FPDFText_SetCharcodes(obj, codes, len(text)) or not raw.FPDFTextObj_SetTextRenderMode(
            obj, raw.FPDF_TEXTRENDERMODE_INVISIBLE
        ):
            raw.FPDFPageObj_Destroy(obj)
            raise ValueError("could not create invisible text")
        return obj

    def close(self) -> None:
        self._raw.FPDFFont_Close(self.font)
