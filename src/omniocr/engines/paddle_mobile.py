"""Pinned PP-OCRv5 mobile, isolated per page. No network during recognition."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from omniocr.engines.base import EngineResult, HealthReport, PageInput, ProviderCapabilities

FILES = {
    "det.onnx": "a431985659dc921974177a95adcfbb90fd9e51989a5e04d70d0b75f597b6e61d",
    "det.yml": "98069072e1b6b37d727fd9d9f11725faa46d6ea0de012f2ed26caea011c37699",
    "rec.onnx": "da72dc72ca4dc220df0dfde68c1dedc31c58d3e76a25871122e5056227d50092",
    "rec.yml": "5dfeb2777f6d0db8177d8128a8acfcf6e6276dc4ac73ea3bf0dc06d6a5e85d8e",
}


def verified(root: Path, name: str) -> bytes:
    with (root / name).open("rb") as stream:
        data = stream.read(17_000_000)
    if hashlib.sha256(data).hexdigest() != FILES[name]:
        raise ValueError(f"Invalid PP-OCRv5 file: {name}")
    return data


# SHA-256 of compact UTF-8 JSON from SafeLoader's ordered character_dict.
# The fast path is specific to this export. Never guess indices for other formats.
_INDEX_SHA256 = "02c0a0121c577dfa211f11de21084e3abd23478a77ea4fbdf71ee7a3e990a717"


def _alphabet(root: Path) -> list[str]:
    """Keep the exact pinned CTC indices, including duplicates, blank and final space."""
    data = verified(root, "rec.yml")
    _, marker, block = data.partition(b"\n  character_dict:\n")
    if marker:
        # Preserve ideographic spaces and flags. YAML escapes a quote by doubling it.
        symbols = [
            token[1:-1].replace("''", "'") if token.startswith("'") else token
            for line in block.decode("utf-8").split("\n")
            if line.startswith("  - ")
            for token in (line[4:],)
        ]
        index_bytes = json.dumps(symbols, ensure_ascii=False, separators=(",", ":")).encode()
        if hashlib.sha256(index_bytes).hexdigest() == _INDEX_SHA256:
            return ["", *symbols, " "]

    import yaml

    if hasattr(yaml, "CSafeLoader"):
        config = yaml.load(data, Loader=yaml.CSafeLoader)  # noqa: S506
    else:
        config = yaml.safe_load(data)
    return ["", *config["PostProcess"]["character_dict"], " "]


def decode(ids: list[int], alphabet: list[str]) -> str:
    return "".join(alphabet[i] for j, i in enumerate(ids) if i and (not j or ids[j - 1] != i)).strip()


_MAC_HEADROOM = 1 << 30
_MAC_RSS_LIMIT = 1536 << 20


def _mac_output(command: list[str], env: dict[str, str], timeout_s: float) -> bytes:
    """Supervise only the isolated page process. Keep draining stdout during sampling."""
    import psutil

    from omniocr.engines.base import EngineError, EngineErrorCode

    deadline = time.monotonic() + timeout_s
    if psutil.virtual_memory().available < _MAC_HEADROOM:
        raise EngineError(EngineErrorCode.MEMORY_LIMIT, "low available memory")
    with subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            child = None
            while (remaining := deadline - time.monotonic()) > 0:
                try:
                    if child is None:
                        child = psutil.Process(proc.pid)
                    if child.memory_info().rss > _MAC_RSS_LIMIT:
                        raise EngineError(EngineErrorCode.MEMORY_LIMIT, "page worker RSS limit")
                except psutil.NoSuchProcess:
                    # Fast exit can precede our first sample. Still check the exit code.
                    pass
                except psutil.Error as exc:
                    raise EngineError(EngineErrorCode.UNAVAILABLE, "cannot monitor OCR worker") from exc
                try:
                    raw, _ = proc.communicate(timeout=min(remaining, 0.05))
                except subprocess.TimeoutExpired:
                    continue
                if proc.returncode:
                    raise EngineError(EngineErrorCode.UNAVAILABLE, "PP-OCRv5 worker failed")
                return raw
            raise EngineError(EngineErrorCode.TIMEOUT)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


class PaddleMobile:
    engine_id = "E04"

    def __init__(self, root: Path):
        if importlib.util.find_spec("onnxruntime") is None:
            raise ValueError("Install omniocr[paddle] for PP-OCRv5")
        self.root = root.resolve()
        for name in FILES:
            verified(self.root, name)

    def version(self) -> str:
        return "PP-OCRv5_mobile/e6f4fa85+ed152b8b/local-12"

    def capabilities(self) -> ProviderCapabilities:
        from omniocr.engines.base import Capability, ProviderCapabilities

        return ProviderCapabilities(
            self.engine_id,
            frozenset({Capability.RECOGNIZE_PAGE, Capability.RECOGNIZE_REGIONS}),
            frozenset({"line"}),
            "render_px",
            frozenset(),
            languages=frozenset({"chi_sim", "eng"}),
            max_pixels=25_000_000,
            contract="local ONNX CPU · DB + CTC · line polygons",
        )

    def health(self) -> HealthReport:
        from omniocr.engines.base import HealthReport, HealthState

        return HealthReport(
            self.engine_id,
            HealthState.READY if all((self.root / n).is_file() for n in FILES) else HealthState.OPEN,
        )

    def recognize(self, page: PageInput, timeout_s: float) -> EngineResult:
        from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, RawObservation

        if page.layout == "cny_words" or page.width_px * page.height_px > 25_000_000:
            raise EngineError(EngineErrorCode.UNSUPPORTED)
        try:
            command = [
                sys.executable,
                "-I",
                "-m",
                "omniocr.engines.paddle_mobile",
                str(self.root),
                str(page.image_path),
                str(page.width_px),
                str(page.height_px),
            ]
            env = {"PATH": "/usr/bin:/bin", "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
            if sys.platform == "darwin":
                raw = _mac_output(command, env, timeout_s)
            else:
                raw = subprocess.run(
                    command, env=env, timeout=timeout_s, check=True, capture_output=True
                ).stdout
        except subprocess.TimeoutExpired as exc:
            raise EngineError(EngineErrorCode.TIMEOUT) from exc
        except (OSError, subprocess.CalledProcessError) as exc:
            raise EngineError(EngineErrorCode.UNAVAILABLE, "PP-OCRv5 worker failed") from exc
        rows = json.loads(raw)["rows"]
        observations = [
            RawObservation("line", text, [(float(x), float(y)) for x, y in poly]) for text, poly in rows
        ]
        return EngineResult(
            self.engine_id,
            self.version(),
            observations,
            raw,
            "application/json",
            "offline_real",
            model="PP-OCRv5_mobile",
            backend="onnxruntime-cpu",
            lineage="ppocrv5",
            input_variant=page.input_variant,
        )


Reading = tuple[str, list[list[float]]]


def row_order(rows: list[Reading]) -> list[Reading]:
    """Sort horizontal fragments on a shared baseline before text offsets are frozen.

    Anchor each band to its first center. Pairwise chaining can absorb the next row.
    Never concatenate cells or change their polygons.
    """
    positioned = []
    for text, polygon in rows:
        ys = [point[1] for point in polygon]
        center = sum(ys) / len(ys)
        height = max(ys) - min(ys)
        positioned.append((center, min(point[0] for point in polygon), height, (text, polygon)))
    ordered: list[Reading] = []
    band: list[tuple[float, Reading]] = []
    anchor = anchor_height = 0.0
    for center, left, height, reading in sorted(positioned, key=lambda entry: entry[:2]):
        if band and center - anchor > 0.4 * min(anchor_height, height):
            ordered.extend(item for _, item in sorted(band, key=lambda pair: pair[0]))
            band.clear()
        if not band:
            anchor, anchor_height = center, height
        band.append((left, reading))
    ordered.extend(item for _, item in sorted(band, key=lambda pair: pair[0]))
    return ordered


def restores_letters(original: str, alternate: str) -> bool:
    """Only recover missing Han glyphs, preserving order, Arabic digits and currency terms."""
    if not 1 <= len(alternate) - len(original) <= 3:
        return False
    # The 一 in 统一 is part of a fixed label. Permit restoring it only
    # before a colon and an unchanged 18-character code.
    code_label = bool(
        original.startswith("统")
        and re.fullmatch(r"统一社会信用代码[:：][A-Z0-9]{18}", alternate)
        and original.endswith(alternate[-19:])
    )
    address = original.startswith(("地址：", "地址:", "商户地址：", "商户地址:"))
    i = 0
    for char in alternate:
        if i < len(original) and original[i] == char:
            i += 1
        elif (
            not "\u4e00" <= char <= "\u9fff"
            or char in "万亿壹贰叁肆伍陆柒捌玖拾佰仟元角分负"
            or (char in "零一二三四五六七八九十百千" and not address and not code_label)
        ):
            return False
    return i == len(original)


_FINANCIAL = "零壹贰叁肆伍陆柒捌玖拾佰仟万亿"
_PRINTED = re.compile(r"大写[:：]([一-鿿]{3,30}?[元圆][整正])(?=元?[；;，,。)）\s]|元?$)")


_SERVICE_PRICE = re.compile(
    r"(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3})?本?合同价格为人民币（大写）"
    rf"(?P<words>[{_FINANCIAL}任]{{2,30}}元整)(?:（[￥¥][0-9]{{1,3}})?"
)
_UNIT_THRESHOLDS = (100, 130, 165, 195, 215)


_CROP_SCALES = (0.7, 0.85, 1.0, 1.15)
_PAIRED_WORDS = re.compile(
    rf"人民币(?P<words>[{_FINANCIAL}任]{{2,30}}[元圆](?:整|正|[零壹贰叁肆伍陆柒捌玖角分]{{2,4}}))"
    r"(?=[（(][￥¥][0-9０-９])"
)
AmountCrop = tuple[int, int, int, int]


def _emission_centers(ids: list[int], width: int) -> list[int]:
    return [int((i + 0.5) * width / len(ids)) for i, v in enumerate(ids) if v and (not i or ids[i - 1] != v)]


def amount_crop(text: str, ids: list[int], width: int) -> AmountCrop | None:
    """CTC emission midpoints in the rectified 48px strip, never source glyph boxes."""
    if not 320 <= width <= 2048 or text.count("人民币") != 1 or "任" not in text:
        return None
    match = _PAIRED_WORDS.search(text)
    if (
        not match
        or match["words"].count("任") != 1
        or not re.search("[壹贰叁肆伍陆柒捌玖]任", match["words"])
    ):
        return None
    from omniocr.extraction.cny import financial_amount

    if financial_amount(match["words"].replace("任", "仟")) is None:
        return None
    # Reject stripped spaces and multi-codepoint dictionary entries. The
    # decoded positions must correspond one-to-one with the line.
    centers = _emission_centers(ids, width)
    if len(centers) != len(text):
        return None
    start, end = match.span("words")
    left = (centers[start - 1] + centers[start]) // 2
    right = (centers[end - 1] + centers[end]) // 2
    if not 18 * (end - start) <= right - left <= min(1024, 72 * (end - start)):
        return None
    return start, end, left, right


def select_amount_crop(text: str, region: AmountCrop, alternatives: list[str]) -> str | None:
    """Require the entire written amount from multiple views, with no other edits."""
    start, end, _, _ = region
    original = text[start:end]
    if len(alternatives) != len(_CROP_SCALES) or original.count("任") != 1:
        return None
    changed = [alt for alt in alternatives if alt != original]
    if len(changed) < 3 or len(set(changed)) != 1 or changed[0] != original.replace("任", "仟"):
        return None
    return text[:start] + changed[0] + text[end:]


_CURRENCY_TAIL = re.compile(
    rf"(?<!人民)(?<!人)(?<!民)(?:民)?币(?P<tail>[{_FINANCIAL}]{{1,30}}[元圆](?:整|正|[零壹贰叁肆伍陆柒捌玖角分]{{2,4}})"
    r"[（(][￥¥][0-9０-９][0-9０-９.．,，]{0,20}元?[）)])"
)


# Restore only omissions in fixed labels. Keep the amount and all qualifiers verbatim.
_LUMP_LABEL = re.compile(
    r"(?P<role>本?(?:协议|合同))费用?总额为包干?价人?民?币"
    r"(?P<amount>[_＿ ]?[0-9]{1,12}(?:[.．][0-9]{2})?元[（(]含税[）)][，,]?[（(])"
    r"大?写(?P<words>[_＿:： ]?[零壹贰叁肆伍陆柒捌玖拾佰仟万亿任]{1,36}(?:元整[）)]。?)?)"
)


def _complete_label(text: str) -> str | None:
    match = _LUMP_LABEL.fullmatch(text)
    if not match:
        return None
    expected = match["role"] + "费用总额为包干价人民币" + match["amount"] + "大写" + match["words"]
    return expected if expected != text else None


def select_lump_label(original: str, alternatives: list[str]) -> str | None:
    """Require both views to read the entire line. Never emit a reconstructed label."""
    if len(alternatives) != 2:
        return None
    expected = _complete_label(original)
    if not expected or expected not in alternatives:
        return None
    i = alternatives.index(expected)
    # The other view may drop a form underline right after a label. The selected
    # observation must preserve every mark, including both original underlines.
    other = alternatives[1 - i]
    without_currency_pad = re.sub(r"人民币[_＿]", "人民币", expected)
    if other not in (expected, without_currency_pad) and other not in (
        re.sub(r"大写[_＿]", "大写", expected),
        re.sub(r"大写[_＿]", "大写", without_currency_pad),
    ):
        return None
    return alternatives[i]


def wrapped_strip(text: str, ids: list[int], width: int) -> AmountCrop | None:
    """Locate the end of a tax-inclusive price line. Keep 大写 as visual context."""
    if (
        not 320 <= width <= 2048
        or "费用总额" not in text
        or "含税" not in text
        or text.count("任") != 1
        or text.count("大写") != 1
        or not re.search("[壹贰叁肆伍陆柒捌玖]任", text)
    ):
        return None
    start = text.index("大写")
    if not start or not 4 <= len(text) - start <= 20 or text.index("任") <= start:
        return None
    centers = _emission_centers(ids, width)
    if len(centers) != len(text):
        return None
    left = (centers[start - 1] + centers[start]) // 2
    if not 18 * (len(text) - start) <= width - left <= min(1024, 72 * (len(text) - start)):
        return None
    return start, len(text), left, width


def wrapped_reading(first: Reading, second: Reading, alternatives: list[str]) -> str | None:
    """One unit glyph only. Never use the adjacent Arabic amount as an answer key."""
    text, polygon = first
    tail, following = second
    if (
        not polygon
        or not following
        or text.count("大写") != 1
        or text.count("任") != 1
        or not re.search("[壹贰叁肆伍陆柒捌玖]任", text)
        or len(alternatives) != len(_CROP_SCALES)
        or len(set(alternatives)) != 1
    ):
        return None
    start = text.index("大写")
    if text.index("任") <= start or alternatives[0] != text[start:].replace("任", "仟"):
        return None
    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import lump_sum
    from omniocr.extraction.grounding import aligned_boxes, fold_brackets

    def bounds(points: list[list[float]]) -> tuple[float, float, float, float]:
        xs, ys = zip(*points, strict=True)
        return min(xs), min(ys), max(xs), max(ys)

    if not aligned_boxes(bounds(polygon), bounds(following)):
        return None
    candidate = text[:start] + alternatives[0]
    spans = lump_sum(fold_brackets(candidate), fold_brackets(tail))
    if not spans or not spans[2] <= text.index("任") < spans[3]:
        return None
    words = candidate[spans[2] : spans[3]] + tail[: spans[4]]
    return candidate if financial_amount(words) is not None else None


def select_currency_line(original: str, alternatives: list[str]) -> str | None:
    """Select an observed line only for missing prefix letters. Keep the entire amount literal."""
    if len(alternatives) != 2 or alternatives[0] != alternatives[1]:
        return None
    observed = alternatives[0]
    match = _CURRENCY_TAIL.search(original)
    if not match or original.count("币") != 1:
        return None
    # Permit only bracket width differences inside the paired amount.
    tail = match["tail"]
    suffix = original[match.end() :]
    boundary = len(observed) - len(suffix) - len(tail)
    if boundary < 0 or not observed.endswith(suffix):
        return None
    candidate_tail = observed[boundary : boundary + len(tail)]
    fold = str.maketrans("()", "（）")
    if candidate_tail.translate(fold) != tail.translate(fold):
        return None
    if not restores_letters(original, observed[:boundary] + tail + suffix):
        return None
    lead = original[: match.start()]
    if lead and not lead.endswith(
        ("服务费", "服务费用", "金额", "额为", "总价", "价款", "即", "为", "：", ":")
    ):
        return None
    allowed = {lead}
    if lead.endswith("服务费"):
        allowed.add(lead + "用")
    if lead.endswith("不含税额为"):
        allowed.add(lead[:-2] + "金额为")
    if re.fullmatch("付(?:原)?合同价款[，,]即", lead):
        allowed.add("支" + lead)
    return observed if observed[:boundary] in {prefix + "人民币" for prefix in allowed} else None


def _ambiguous_service_price(text: str) -> bool:
    match = _SERVICE_PRICE.fullmatch(text)
    return bool(match and text.count("任") == 1 and re.search("[壹贰叁肆伍陆柒捌玖]任", match["words"]))


def service_price_reading(original: str, alternatives: list[str]) -> str | None:
    """Only choose an observed full line. Never use a numeric total to repair written words."""
    if not _ambiguous_service_price(original) or len(alternatives) != len(_UNIT_THRESHOLDS):
        return None
    index = original.index("任")
    selected = None
    for text in alternatives:
        if text == original:
            continue
        if (
            len(text) == len(original)
            and text[index] == "仟"
            and text[:index] == original[:index]
            and text[index + 1 :] == original[index + 1 :]
        ):
            selected = text
        elif re.search(rf"[{_FINANCIAL}]{{2,30}}[元圆][整正]", text):
            return None
    if selected and alternatives.count(selected) >= 3:
        from omniocr.extraction.cny import financial_amount

        match = _SERVICE_PRICE.fullmatch(selected)
        if match and financial_amount(match["words"]) is not None:
            return selected
    return None


def repeated_unit(
    row: Reading, alternatives: list[str], original_rows: list[Reading]
) -> tuple[str, list[list[float]]] | None:
    """Require two visual rereads and another, vertically separate printed copy. Never parse digits."""
    text, polygon = row
    match = _PRINTED.search(text)
    if not match or text.count("大写") != 1 or len(alternatives) < 2:
        return None
    start, end = match.span(1)
    unknown = [i for i in range(start, end - 2) if text[i] not in _FINANCIAL]
    if len(unknown) != 1:
        return None
    idx = unknown[0]
    # Restrict monetary rereads to a visually validated confusable pair. Unknowns stay unknown.
    if text[idx] != "任" or idx == start or text[idx - 1] not in "壹贰叁肆伍陆柒捌玖":
        return None
    candidates = {
        alt
        for alt in alternatives
        if len(alt) == len(text)
        and alt[:idx] == text[:idx]
        and alt[idx + 1 :] == text[idx + 1 :]
        and alt[idx] in "拾佰仟万亿"
    }
    if len(candidates) != 1:
        return None
    candidate = next(iter(candidates))
    if candidate[idx] != "仟" or alternatives.count(candidate) < 2:
        return None
    if any(
        m[1] != candidate[start:end] and all(c in _FINANCIAL for c in m[1][:-2])
        for alt in alternatives
        for m in _PRINTED.finditer(alt)
    ):
        return None
    top, bottom = min(y for _, y in polygon), max(y for _, y in polygon)
    other: list[Reading] = []
    for line, box in original_rows:
        if max(y for _, y in box) >= top and min(y for _, y in box) <= bottom:
            continue
        other.extend((m[1], box) for m in _PRINTED.finditer(line))
    if not other or any(words != candidate[start:end] for words, _ in other):
        return None
    return candidate, other[0][1]


_NOTICE = re.compile(r"(?:发文文号|文号)[:：][一-鿿]{1,12}[\[〔][0-9]{4}[\]〕][0-9]{1,8}号")


def select_notice_reading(candidate: str | None, alternatives: list[str]) -> str | None:
    return candidate if candidate and alternatives == [candidate, candidate] else None


def notice_bracket_candidate(original: str, gray: NDArray[np.uint8]) -> str | None:
    """Gate rereads on one document number and two opposing sloped caps in its source pixels."""
    if not _NOTICE.fullmatch(original) or not ("[" in original or "]" in original):
        return None
    import cv2
    import numpy as np

    _, labels, stats, _ = cv2.connectedComponentsWithStats((gray < 150).astype(np.uint8))
    openings: list[tuple[int, int, int]] = []
    closings: list[tuple[int, int, int]] = []
    for i, (x, y, w, h, _) in enumerate(stats[1:].tolist(), 1):
        if h < 25 or not 0.22 * h <= w <= 0.46 * h:
            continue
        mask = labels[y : y + h, x : x + w] == i
        stem = mask[h // 4 : 3 * h // 4]
        if not stem.any(axis=1).all():
            continue
        left = not stem[:, w // 2 :].any()
        if not left:
            if stem[:, : w // 2].any():
                continue
            mask = mask[:, ::-1]
        # The tips extend beyond the stem both above and below. Flat caps fail.
        for cap in (mask, mask[::-1]):
            edge = cap[: h // 4]
            # Ignore one column of antialiasing on the outside of either tip.
            if not edge[:, -1].any():
                edge = edge[:, :-1]
            if not edge.any(axis=0).all():
                break
            top = edge.argmax(axis=0)
            if not 2 <= np.median(top[: w // 3]) - np.median(top[-(w // 3) :]) <= 0.22 * h:
                break
        else:
            (openings if left else closings).append((x, y, h))
    if len(openings) != 1 or len(closings) != 1:
        return None
    x, y, h = openings[0]
    u, v, k = closings[0]
    if abs(y - v) > 0.12 * h or abs(h - k) > 0.12 * h or not 2 * h <= u - x <= 4 * h:
        return None
    return original.replace("[", "〔").replace("]", "〕")


def _detector_input(pixels: NDArray[np.uint8], w: int, h: int) -> NDArray[np.float32]:
    """Normalize in the contiguous planar layout required by ONNX, preserving BGR order."""
    import cv2
    import numpy as np

    data = np.empty((1, 3, h, w), np.float32)
    data[0] = cv2.resize(pixels, (w, h)).transpose(2, 0, 1)
    data /= 255
    data -= np.array([0.485, 0.456, 0.406], np.float32)[:, None, None]
    data /= np.array([0.229, 0.224, 0.225], np.float32)[:, None, None]
    return data


def _line_input(crop: NDArray[np.uint8]) -> NDArray[np.float32]:
    import numpy as np

    width = crop.shape[1]
    data = np.zeros((1, 3, 48, max(320, width)), np.float32)
    # Padding is zero in normalized space. Only transform the actual pixels.
    view = data[0, :, :, :width]
    view[:] = crop.transpose(2, 0, 1)
    view /= 127.5
    view -= 1
    return data


def _detector_boxes(prob: NDArray[np.float32], width: int, height: int) -> list[NDArray[np.float32]]:
    """Release contours, masks and temporary arrays before loading the recognizer."""
    import cv2
    import numpy as np

    h, w = prob.shape
    contours, _ = cv2.findContours((prob > 0.3).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    boxes = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:1000]:
        x, y, bw, bh = cv2.boundingRect(contour)
        if min(bw, bh) < 3:
            continue
        mask = np.zeros((bh, bw), np.uint8)
        cv2.fillPoly(mask, [contour - (x, y)], 1)
        if cv2.mean(prob[y : y + bh, x : x + bw], mask)[0] < 0.6:
            continue
        center, (a, b), angle = cv2.minAreaRect(contour)
        if min(a, b) < 2:
            continue
        pad = 1.5 * a * b / (a + b)
        corners = cv2.boxPoints((center, (a + pad, b + pad), angle))
        corners *= np.array([width / w, height / h], np.float32)
        corners = np.clip(corners, 0, np.array([width, height], np.float32))
        left, right = np.split(corners[corners[:, 0].argsort()], 2)
        tl, bl = left[left[:, 1].argsort()]
        tr, br = right[right[:, 1].argsort()]
        boxes.append(np.array([tl, tr, br, bl], np.float32))
    return boxes


def infer(
    root: Path,
    path: Path,
    width: int,
    height: int,
    limit: int = 1536,
    rereads: list[dict[str, object]] | None = None,
) -> list[tuple[str, list[list[float]]]]:
    import cv2
    import numpy as np
    import onnxruntime as ort

    from omniocr.cv.decode import rendered_bgr

    cv2.setNumThreads(1)
    pixels = rendered_bgr(path, width, height)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.log_severity_level = 3
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    det = ort.InferenceSession(verified(root, "det.onnx"), opts, providers=["CPUExecutionProvider"])
    scale = min(1.0, limit / max(width, height))
    w, h = (max(32, round(d * scale / 32) * 32) for d in (width, height))
    small = _detector_input(pixels, w, h)
    prob = det.run(None, {det.get_inputs()[0].name: small})[0][0, 0]
    del det, small
    boxes = _detector_boxes(prob, width, height)
    del prob
    if not boxes:
        return []
    rec = ort.InferenceSession(verified(root, "rec.onnx"), opts, providers=["CPUExecutionProvider"])
    alphabet = _alphabet(root)
    rows: list[Reading] = []
    originals: list[Reading] = []
    written: list[tuple[int, int]] = []
    wrapped: list[tuple[int, AmountCrop, np.ndarray]] = []
    attempts = 0
    notice_attempts = 0
    service_attempts = 0
    paired_attempts = 0
    currency_attempts = 0
    lump_attempts = 0

    def recognize_crop(crop: np.ndarray, emissions: list[int] | None = None) -> str:
        scores = rec.run(None, {rec.get_inputs()[0].name: _line_input(crop)})[0][0]
        ids = scores.argmax(axis=1).tolist()
        if emissions is not None:
            emissions.extend(ids)
        return decode(ids, alphabet)

    def bilevel(box: np.ndarray, n: int, thresholds: tuple[int, ...], label: str | None = None) -> list[str]:
        x, y, bw, bh = cv2.boundingRect(box)
        if not 0 < bw * bh <= 2_000_000:
            return []
        target = np.array([[0, 0], [n - 1, 0], [n - 1, 47], [0, 47]], np.float32)
        transform = cv2.getPerspectiveTransform(box - np.array([x, y], np.float32), target)
        region = pixels[y : y + bh, x : x + bw]
        readings = []
        for threshold in thresholds:
            binary = cv2.threshold(region, threshold, 255, cv2.THRESH_BINARY)[1]
            alt = recognize_crop(
                cv2.warpPerspective(binary, transform, (n, 48), borderMode=cv2.BORDER_REPLICATE)
            )
            readings.append(alt)
            if label is not None and not restores_letters(label, alt):
                break
        return readings

    for box in boxes:
        length = float(np.linalg.norm(box[1] - box[0]))
        depth = float(np.linalg.norm(box[3] - box[0]))
        if min(length, depth) < 2:
            continue
        n = max(8, min(2048, round(48 * length / depth)))
        target = np.array([[0, 0], [n - 1, 0], [n - 1, 47], [0, 47]], np.float32)
        crop = cv2.warpPerspective(
            pixels, cv2.getPerspectiveTransform(box, target), (n, 48), borderMode=cv2.BORDER_REPLICATE
        )
        emissions: list[int] = []
        text = recognize_crop(crop, emissions)
        if text:
            originals.append((text, box.tolist()))
        if (
            rereads is not None
            and notice_attempts < 2
            and 96 <= n <= 1024
            and ("[" in text or "]" in text)
            and (
                candidate := notice_bracket_candidate(
                    text, cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.uint8, copy=False)
                )
            )
        ):
            notice_attempts += 1
            alternatives = []
            for scale in (0.8, 1.0):
                # Remove two rows of margin on the normalized crop, preserving all source coordinates.
                width_out = round(n * scale) - 4
                dst = np.array([[-2, -2], [width_out + 1, -2], [width_out + 1, 49], [-2, 49]], np.float32)
                view = cv2.warpPerspective(
                    pixels,
                    cv2.getPerspectiveTransform(box, dst),
                    (width_out, 48),
                    flags=cv2.INTER_NEAREST,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                alternatives.append(recognize_crop(cv2.medianBlur(view, 3)))
            restored = select_notice_reading(candidate, alternatives)
            rereads.append(
                {
                    "method": "notice_bracket_shape",
                    "polygon": box.tolist(),
                    "original": text,
                    "alternatives": alternatives,
                    "selected": restored is not None,
                }
            )
            if restored:
                text = alternatives[0]
        if rereads is not None and lump_attempts < 8 and n <= 1400 and _complete_label(text):
            lump_attempts += 1
            thresholds_lump = (100, 170)
            views = bilevel(box, n, thresholds_lump)
            restored_label = select_lump_label(text, views)
            rereads.append(
                {
                    "method": "lump_label",
                    "polygon": box.tolist(),
                    "original": text,
                    "thresholds": thresholds_lump,
                    "alternatives": views,
                    "selected": restored_label is not None,
                }
            )
            if restored_label:
                text = restored_label
        currency_line = n <= 1280 and "币" in text and _CURRENCY_TAIL.search(text) is not None
        if rereads is not None and currency_attempts < 8 and currency_line:
            currency_attempts += 1
            thresholds_prefix = (140, 200)
            prefix_views = [
                recognize_crop(cv2.threshold(crop, t, 255, cv2.THRESH_BINARY)[1]) for t in thresholds_prefix
            ]
            recovered = select_currency_line(text, prefix_views)
            rereads.append(
                {
                    "method": "currency_prefix",
                    "polygon": box.tolist(),
                    "original": text,
                    "thresholds": thresholds_prefix,
                    "alternatives": prefix_views,
                    "selected": recovered is not None,
                }
            )
            if recovered:
                text = recovered
        paired = amount_crop(text, emissions, n) if rereads is not None and paired_attempts < 4 else None
        if paired and rereads is not None:
            paired_attempts += 1
            start, end, x0, x1 = paired
            strip = crop[:, x0:x1]
            variants = [
                recognize_crop(cv2.resize(strip, (round((x1 - x0) * scale), 48))) for scale in _CROP_SCALES
            ]
            selected_line = select_amount_crop(text, paired, variants)
            rereads.append(
                {
                    "method": "paired_written_strip",
                    "polygon": box.tolist(),
                    "original": text,
                    "word_span": [start, end],
                    "strip_width": n,
                    "strip_x": [x0, x1],
                    "scales": _CROP_SCALES,
                    "alternatives": variants,
                    "selected": selected_line is not None,
                }
            )
            if selected_line:
                text = selected_line
        if rereads is not None and service_attempts < 2 and _ambiguous_service_price(text):
            service_attempts += 1
            variants = bilevel(box, n, _UNIT_THRESHOLDS)
            chosen_line = service_price_reading(text, variants)
            rereads.append(
                {
                    "method": "service_written_unit",
                    "polygon": box.tolist(),
                    "original": text,
                    "thresholds": _UNIT_THRESHOLDS[: len(variants)],
                    "alternatives": variants,
                    "selected": chosen_line is not None,
                }
            )
            if chosen_line:
                text = chosen_line
        printed = _PRINTED.search(text)
        if (
            rereads is not None
            and printed
            and "任" in printed[1]
            and len(written) < 3
            and sum(c not in _FINANCIAL for c in printed[1][:-2]) == 1
        ):
            written.append((len(rows), n))
        # Re-read bounded label/value crops with two bilevel settings. All variants
        # share the same polygon and engine lineage. They are not independent votes.
        if (
            rereads is not None
            and not printed
            and not paired
            and not currency_line
            and not _NOTICE.fullmatch(text)
            and attempts < 24
            and n <= 1024
            and (":" in text or "：" in text)
            and any("\u4e00" <= c <= "\u9fff" for c in text)
        ):
            alternatives = bilevel(box, n, (150, 205), text)
            if alternatives:
                attempts += 1
                selected = len(alternatives) == 2 and alternatives[0] == alternatives[1]
                rereads.append(
                    {
                        "polygon": box.tolist(),
                        "original": text,
                        "thresholds": [150, 205][: len(alternatives)],
                        "alternatives": alternatives,
                        "selected": selected,
                    }
                )
                if selected:
                    text = alternatives[0]
        if text:
            if (
                rereads is not None
                and len(wrapped) < 2
                and text == originals[-1][0]
                and (region := wrapped_strip(text, emissions, n))
            ):
                wrapped.append((len(rows), region, crop[:, region[2] :].copy()))
            rows.append((text, box.tolist()))
    # Bounded second pass. Only original rows can corroborate a proposed reading.
    if rereads is not None:
        for index, n in written:
            text, poly = originals[index]
            box = np.array(poly, np.float32)
            thresholds = (100, 130, 195, 215)
            alternatives = bilevel(box, n, thresholds)
            if not alternatives:
                continue
            chosen = repeated_unit(originals[index], alternatives, originals)
            rereads.append(
                {
                    "method": "repeated_written_unit",
                    "polygon": poly,
                    "original": text,
                    "thresholds": thresholds,
                    "alternatives": alternatives,
                    "selected": chosen is not None,
                    "support_polygon": chosen[1] if chosen else None,
                }
            )
            if chosen:
                rows[index] = (chosen[0], poly)
    ordered = row_order(rows)
    if rereads is not None:
        for index, region, strip in wrapped:
            first = originals[index]
            if ordered.count(first) != 1:
                continue
            nxt = ordered.index(first) + 1
            if nxt == len(ordered) or ordered[nxt] not in originals:
                continue
            variants = [
                recognize_crop(cv2.resize(strip, (round(strip.shape[1] * scale), 48)))
                for scale in _CROP_SCALES
            ]
            chosen_line = wrapped_reading(first, ordered[nxt], variants)
            start, end, x0, x1 = region
            rereads.append(
                {
                    "method": "wrapped_written_strip",
                    "polygon": first[1],
                    "original": first[0],
                    "word_span": [start, end],
                    "strip_width": x1,
                    "strip_x": [x0, x1],
                    "scales": _CROP_SCALES,
                    "alternatives": variants,
                    "selected": chosen_line is not None,
                    "support_polygon": ordered[nxt][1],
                }
            )
            if chosen_line:
                ordered[nxt - 1] = (chosen_line, first[1])
    return ordered


if __name__ == "__main__":
    readings: list[dict[str, object]] = []
    result = infer(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), rereads=readings)
    print(json.dumps({"rows": result, "rereads": readings}))
