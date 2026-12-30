"""Run the live CPU engine and, on the known alternate build, exercise legacy faults too."""

import platform
import sys
from dataclasses import replace

import pytest

from omniocr.engines.tesseract import TesseractCliProvider, parse_tsv


def _mac_tess():
    return (
        sys.platform == "darwin"
        and platform.machine() == "arm64"
        and TesseractCliProvider().version() == "tesseract 5.5.5"
    )


def _legacy_fault(raw: bytes) -> bytes:
    """Synthetic page-only TSV. Keep the measured boxes, never invent confidence."""
    from itertools import groupby

    header, *rows = raw.decode().splitlines()
    out = [header]
    for _, group in groupby((row.split("\t") for row in rows), key=lambda row: row[1:5]):
        block = list(group)
        words = [row for row in block if row[0] == "5"]
        text = "".join(row[-1] for row in words)
        if text in ("乙方:远大运输有限公司", "号码:97273095"):
            line = next(row for row in block if row[0] == "4")
            token = "OA" if text.startswith("乙方") else "要号码97273095"
            block = [line, ["5", *line[1:5], "1", *line[6:10], "-1", token]]
        elif text in ("金额:半L07,340.19", "金额:闻L118,169.14"):
            for word in words:
                if word[-1] in ("L07,340.19", "闻"):
                    word[-2:] = ["-1", {"L07,340.19": "L107,340.19", "闻": "站"}[word[-1]]]
        out.extend("\t".join(row) for row in block)
    return ("\n".join(out) + "\n").encode()


@pytest.fixture(params=["native", "legacy-fault"] if _mac_tess() else ["native"])
def mac_first_pass(request, monkeypatch):
    """True for unmodified macOS 5.5.5. Other platforms keep their original expectations."""
    if request.param == "native":
        yield _mac_tess()
        return
    recognize = TesseractCliProvider.recognize
    hits = []

    def inject(self, page, timeout_s):
        result = recognize(self, page, timeout_s)
        if page.roi is not None:
            return result
        texts = {o.text for o in result.observations if o.granularity == "line"}
        if not texts.intersection(
            {"金额:半L07,340.19", "金额:闻L118,169.14", "乙方:远大运输有限公司", "号码:97273095"}
        ):
            return result
        raw = _legacy_fault(result.raw_payload)
        assert raw != result.raw_payload
        hits.append(page.page_index)
        return replace(result, observations=parse_tsv(raw.decode()), raw_payload=raw, scope="mock")

    monkeypatch.setattr(TesseractCliProvider, "recognize", inject)
    yield False
    assert hits == [0]


def _linux_tess():
    return (
        sys.platform == "linux"
        and platform.machine() == "x86_64"
        and TesseractCliProvider().version() == "tesseract 5.3.4"
    )


@pytest.fixture
def ubuntu_reader():
    return _linux_tess()


def _line_fault(payload: bytes, source: str, replacement: str) -> bytes:
    """Inject a synthetic first-pass line only, retaining the observed line box and no score."""
    from itertools import groupby

    header, *rows = payload.decode().splitlines()
    out = [header]
    changed = 0
    for _, group in groupby((row.split("\t") for row in rows), key=lambda row: row[1:5]):
        block = list(group)
        text = "".join(row[-1] for row in block if row[0] == "5")
        if text == source:
            if replacement == "OA":
                line = next(row for row in block if row[0] == "4")
                block = [line, ["5", *line[1:5], "1", *line[6:10], "-1", replacement]]
            else:
                # Simulate the extra glyph inside an observed word. A single
                # line-sized token would destroy the original amount crop.
                index = next(i for i, (x, y) in enumerate(zip(source, replacement, strict=False)) if x != y)
                extra = replacement[index : index + len(replacement) - len(source)]
                assert source[:index] + extra + source[index:] == replacement
                for word in (r for r in block if r[0] == "5"):
                    if index < len(word[-1]):
                        word[-2:] = ["-1", word[-1][:index] + extra + word[-1][index:]]
                        break
                    index -= len(word[-1])
                else:
                    raise AssertionError("unmatched word offset")
            changed += 1
        out.extend("\t".join(row) for row in block)
    assert changed == 1
    return ("\n".join(out) + "\n").encode()


@pytest.fixture(params=["observed", "synthetic-fault"] if _linux_tess() else ["observed"])
def ubuntu_first_pass(request, monkeypatch):
    if request.param == "observed":
        yield _linux_tess()
        return
    recognize = TesseractCliProvider.recognize
    hits = []

    def inject(self, page, timeout_s):
        result = recognize(self, page, timeout_s)
        if page.roi is not None or page.page_index != 0:
            return result
        texts = {o.text for o in result.observations if o.granularity == "line"}
        faults = {
            "金额:107,340.19": "金额:半L107,340.19",
            "金额:站L18,169.14": "金额:站L118,169.14",
            "乙方:远大运输有限公司": "OA",
            "合同总金额:站19,567.29": "合同总金额:站L19,567.29",
        }
        if "甲方:华洋电气有限公司" in texts:
            faults["合同总金额:半18,600.00"] = "合同总金额:半1L8,600.00"
        matches = texts.intersection(faults)
        if not matches:
            return result
        (source,) = matches
        raw = _line_fault(result.raw_payload, source, faults[source])
        hits.append(source)
        return replace(result, observations=parse_tsv(raw.decode()), raw_payload=raw, scope="mock")

    monkeypatch.setattr(TesseractCliProvider, "recognize", inject)
    yield False
    assert hits and len(set(hits)) == len(hits)
