"""High-resolution local rechecks. A second view of the same source never adds a vote."""

from __future__ import annotations

import hashlib
import json
import math
import re
from decimal import Decimal
from typing import Any

from omniocr.domain.regional import MAX_BAND_HEIGHT
from omniocr.extraction.contract_price import CAPITAL_END, GROSS_WITH_NOTE

PRICE = "mobile-price-pdf400-v1"
DATE = "mobile-date-pdf400-v1"
POLICIES = (PRICE, DATE)
# Coordinates are 200 DPI. Leave room for the one-pixel raster edge rounding at 400 DPI.
BASE_PIXELS = 1_100_000


def valid_roi(roi: list[int]) -> bool:
    if len(roi) != 4 or any(type(n) is not int for n in roi):
        return False
    left, top, right, bottom = roi
    return (
        left == 0
        and right > 0
        and 0 <= top < bottom <= top + MAX_BAND_HEIGHT
        and right * (bottom - top) <= BASE_PIXELS
    )


def digest(region: dict[str, Any], candidates: list[dict[str, Any]], *, signing: bool) -> str | None:
    """Pin the role, original page band and each line, including its mapped vertices and attempt."""
    roi = region["roi"]
    ids = region["candidate_ids"]
    if (
        region.get("engine") != "E10"
        or not region.get("invocation_id")
        or not valid_roi(roi)
        or not 1 <= len(ids) <= 32
        or len(set(ids)) != len(ids)
        or ids != [line.get("candidate_id") for line in candidates]
    ):
        return None
    first = candidates[0]
    if not first.get("raw_artifact_id") or not first.get("attempt_id"):
        return None
    values = []
    for line in candidates:
        points = line.get("polygon")
        if (
            line.get("engine_id") != "E10"
            or line.get("page_index") != region["page_index"]
            or line.get("granularity") != "line"
            or line.get("localization") != "native"
            or line.get("attempt_id") != first["attempt_id"]
            or line.get("raw_artifact_id") != first["raw_artifact_id"]
            or not isinstance(points, list)
            or len(points) != 4
            or not all(
                isinstance(p, (tuple, list))
                and len(p) == 2
                and all(type(n) in (int, float) and math.isfinite(n) for n in p)
                and roi[0] <= p[0] <= roi[2]
                and roi[1] <= p[1] <= roi[3]
                for p in points
            )
        ):
            return None
        values.append([line["text"], points, line.get("engine_version")])
    binding = [
        DATE if signing else PRICE,
        region["invocation_id"],
        region["page_index"],
        region["atom_id"],
        roi,
        ids,
        first["attempt_id"],
        first["raw_artifact_id"],
        values,
    ]
    return hashlib.sha256(json.dumps(binding, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


_Box = tuple[float, float, float, float]


def _bounds(polygons: list[Any]) -> list[_Box] | None:
    boxes = []
    for polygon in polygons:
        if (
            not isinstance(polygon, list)
            or len(polygon) != 4
            or not all(
                isinstance(p, (list, tuple))
                and len(p) == 2
                and all(type(n) in (int, float) and math.isfinite(n) for n in p)
                for p in polygon
            )
        ):
            return None
        xs, ys = zip(*polygon, strict=True)
        if min(xs) >= max(xs) or min(ys) >= max(ys):
            return None
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return boxes


def _same_column(top: _Box, bottom: _Box) -> bool:
    h = min(top[3] - top[1], bottom[3] - bottom[1])
    overlap = min(top[2], bottom[2]) - max(top[0], bottom[0])
    return -0.2 * h <= bottom[1] - top[3] <= 2 * h and overlap >= 0.5 * min(
        top[2] - top[0], bottom[2] - bottom[0]
    )


def _aligned_suffix(lines: list[str], boxes: list[_Box] | None, i: int) -> list[str] | None:
    """Read two contiguous fragments of the same row without reordering the signed candidates."""
    from omniocr.extraction.grounding import fold_brackets

    if not boxes or i + 2 >= len(lines):
        return None
    a, b = i + 1, i + 2
    if fold_brackets(lines[a].strip()).startswith("（含税）"):
        a, b = b, a
    if not fold_brackets(lines[b].strip()).startswith("（含税）") or not re.fullmatch(
        r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆整正角分]{0,32}（[￥¥][0-9.,，．]{4,18}元?）",
        fold_brackets(lines[a].strip()),
    ):
        return None
    x0, y0, x1, y1 = boxes[i]
    left, top, right, bottom = boxes[a]
    sx, sy, _, ey = boxes[b]
    h = min(y1 - y0, bottom - top, ey - sy)
    if not (
        _same_column(boxes[i], boxes[a])
        and max(y1 - y0, bottom - top, ey - sy) <= 1.7 * h
        and -0.2 * h <= min(top, sy) - y1 <= 2 * h
        and abs(x0 - left) <= max(2 * h, (x1 - x0) / 3)
        and abs(top + bottom - sy - ey) <= 0.7 * h
        and -0.15 * h <= sx - right <= 1.5 * h
    ):
        return None
    # A third box in this row or in the gap above it invalidates the association.
    for j, (x, y, r, t) in enumerate(boxes):
        if (
            j not in (i, a, b)
            and x < boxes[b][2]
            and r > left
            and y < max(bottom, ey) - 0.2 * h
            and t > y1 + 0.2 * h
        ):
            return None
    return [lines[i], lines[a].rstrip() + lines[b].lstrip()]


def _isolated_group(lines: list[str], index: int) -> bool:
    """A second currency marker must belong to an explicitly separated net spelling."""
    from omniocr.extraction.grounding import fold_brackets

    before = "".join(lines[:index])
    continuation = lines[index + 1]
    after = "".join(lines[index + 2 :])
    if re.search(r"[￥¥]", before) or re.search(
        r"保证金|尾款|分期|预付|每期|单价|另付|价外|美元|港币|日元|欧元|折扣|违约|[€$£]",
        "".join((before + continuation + after).split()),
    ):
        return False
    if not re.search(r"[￥¥]", continuation + after):
        return True
    # Require contiguous net wording before a single subsequent figure.
    # The comparison is scoped to the gross pair, never a calculated tax or net.
    if not after or re.search(r"[￥¥]", continuation) or len(re.findall(r"[￥¥]", after)) != 1:
        return False
    net = fold_brackets(continuation + lines[index + 2])
    return bool(
        re.search(
            r"（含税）[，,。]其中[，,]?不含税(?:价[格款]?|金额)[:：为]?人民币(?:（大写）)?[_＿]{0,12}"
            rf"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{{1,36}}{CAPITAL_END}"
            r"[_＿]{0,12}(?:（小写）)?（[￥¥][0-9]{1,3}(?:[,，][0-9]{3}){0,3}[.．][0-9]{2}元?）",
            net,
        )
    )


def _partial_tax(lines: list[str], boxes: list[_Box], i: int) -> tuple[dict[str, str], list[int]] | None:
    """Expose intact rows beside an open or detached tax label, never a completed clause."""
    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.grounding import fold_brackets

    if i + 1 >= len(lines) or not _isolated_group(lines, i) or any(len(t) > 512 for t in lines):
        return None
    head = re.fullmatch(
        rf"(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?\s*)?{GROSS_WITH_NOTE}"
        rf"为[:：]?人民币（大写）[:：]?(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{{1,36}}{CAPITAL_END})"
        r"（[￥¥](?P<start>[1-9][0-9]{0,5})",
        fold_brackets(lines[i].strip()),
    )
    if not head or not (value := financial_amount(head["words"])):
        return None
    j = i + 1
    tail = fold_brackets(lines[j].strip())
    tag = None
    if tail in {"（含税", "（含税）"}:
        tag = j
        j += 1
    elif j + 1 < len(lines) and fold_brackets(lines[j + 1].strip()) in {"（含税", "（含税）"}:
        tag = j + 1
    if j >= len(lines) or not _same_column(boxes[i], boxes[j]):
        return None
    tail = fold_brackets(lines[j].strip())
    end = re.fullmatch(r"([0-9]{2,11}(?:[.．][0-9]{2})?)元?）" + ("（含税" if tag is None else ""), tail)
    if not end or not 5 <= len(head["start"]) + len(re.split("[.．]", end[1])[0]) <= 12:
        return None
    positions = [i + 1, j + 1]
    if tag is not None:
        left, top, right, bottom = boxes[j]
        x, y, r, b = boxes[tag]
        h = min(bottom - top, b - y)
        # The two detected boxes may overlap at the parentheses. Their text is
        # kept separate and cannot corroborate another engine or a correction.
        if (
            max(bottom - top, b - y) > 1.6 * h
            or abs(top + bottom - y - b) > 0.5 * h
            or not left < x < r
            or r <= right
            or not -0.45 * h <= x - right <= h
        ):
            return None
        positions.append(tag + 1)
    return {
        "status": "region_only",
        "boundary": "detached" if tag is not None else "open",
        "words": head["words"],
        "computed": value,
        "digits": head["start"] + "\n" + end[1],
        "digit_layout": "wrapped",
    }, positions


def _agreement_reading(lines: list[str], polygons: list[Any] | None) -> dict[str, str]:
    """Only show an observed numeric line for held fees. Never authorize a correction from a crop."""
    from omniocr.extraction.contract_price import AGREEMENT_FEE, agreement_fee
    from omniocr.extraction.grounding import fold_brackets

    fallback = {"status": "region_only"}
    boxes = _bounds(polygons) if polygons and len(lines) == len(polygons) else None
    indexes = [i for i, text in enumerate(lines) if AGREEMENT_FEE in text]
    if not boxes or len(indexes) != 1:
        return fallback
    i = indexes[0]
    first = fold_brackets(lines[i])
    fee = agreement_fee(first)
    if not fee and i + 1 < len(lines) and _same_column(boxes[i], boxes[i + 1]):
        fee = agreement_fee(first, fold_brackets(lines[i + 1]))
    if not fee:
        return fallback
    digits = lines[i][slice(*fee.digits)].rstrip("元整").rstrip()
    if numeric_line(lines, digits) != i + 1:
        return fallback
    return {"status": "unpaired", "digits": digits}


def price_reading(
    lines: list[str], polygons: list[Any] | None = None, *, agreement: bool = False
) -> dict[str, str] | None:
    """Only accept a grouped break after rechecking role, syntax and the printed capital amount."""
    from omniocr.extraction.contract_price import ruled_gross
    from omniocr.extraction.grounding import fold_brackets
    from omniocr.extraction.grouped_price import damaged_group, split_comparison, wrapped_rows
    from omniocr.repair.price_band import explicit_total_cue, gross_reading, regional_reading

    if not 1 <= len(lines) <= 32 or sum(map(len, lines)) > 4096:
        return None
    if agreement:
        return _agreement_reading(lines, polygons)
    headings = [i for i, line in enumerate(lines) if explicit_total_cue(line)]
    if len(headings) > 1 or re.search(r"实际以|另计|暂定|另行支付|暂估|估算", "".join(lines)):
        return {"status": "region_only"} if headings else None
    found = regional_reading(lines)
    if headings:
        i = headings[0]
        boxes = _bounds(polygons) if polygons and len(polygons) == len(lines) else None
        if boxes and (partial := _partial_tax(lines, boxes, i)):
            return partial[0]
        aligned = _aligned_suffix(lines, boxes, i)
        if (
            polygons is not None
            and i + 1 < len(lines)
            and not aligned
            and (not boxes or not _same_column(boxes[i], boxes[i + 1]))
        ):
            # Never complete a broken clause with a separate table column.
            return _literal_amount([lines[i]]) or regional_reading([lines[i]]) or {"status": "region_only"}
        # A printed rule may touch the currency symbol. Reuse the exact
        # page grammar and column checks, never remove gaps within digits.
        if (
            (not found or found["status"] == "region_only")
            and i == 0
            and (len(lines) == 1 or (len(lines) == 2 and boxes and _same_column(boxes[0], boxes[1])))
            and (ruled := ruled_gross(fold_brackets("\n".join(lines))))
        ):
            clause, span = ruled
            check = gross_reading(clause.string.split("\n"))
            if check and check["digits"] == clause.string[slice(*span)]:
                return check
        if found and found.get("tax_status"):
            return found
        if (
            boxes
            and i + 1 < len(lines)
            and _same_column(boxes[i], boxes[i + 1])
            and _isolated_group(lines, i)
            and not re.search(r"[￥¥]", "".join(lines[i + 1 :]))
            and (wrapped := wrapped_rows(lines[i], lines[i + 1]))
        ):
            return wrapped
        if i + 1 < len(lines) and (parts := damaged_group(lines[i], lines[i + 1])):
            return {
                "status": "ambiguous",
                "words": parts["words"],
                "computed": parts["computed"],
                "digits": parts["head"][1:] + "\n" + parts["tail"],
                "digit_layout": "wrapped",
            }
        if literal := _literal_amount(aligned or lines[i : i + 2]):
            if aligned:
                literal["aligned"] = "tax_suffix"
            if literal["status"] not in {"match", "mismatch"}:
                return literal
            if (
                (
                    not re.search(r"[￥¥]", "".join(lines[i + (3 if aligned else 2) :]))
                    or re.search(r"其中[，,]?不含税", "".join(aligned or lines[i : i + 2]))
                )
                and not any(
                    re.search(r"保证金|尾款|分期|预付|每期|单价|[￥¥]", context) for context in lines[:i]
                )
                and not re.search(
                    r"另付|价外|合同(?:总价|金额|价款)|尾款|单价|另行支付", "".join(lines[i + 1 :])
                )
            ):
                return literal
    if found and found["status"] in {"match", "mismatch"}:
        return found
    # Split numbers require the same anchor and geometry checks as a full reading.
    if headings and i + 1 < len(lines) and (pair := split_comparison(lines[i], lines[i + 1])):
        if not _isolated_group(lines, i):
            return {"status": "region_only"}
        return {
            **{k: pair[k] for k in ("tax_status", "tax", "net", "tax_sum") if k in pair},
            "status": pair["status"],
            "words": pair["words"],
            "digits": pair["head"][1:] + "\n" + pair["tail"],
            "computed": pair["computed"],
            "digit_layout": "wrapped",
            "role": "gross",
        }
    # Keep the original crop available when the total is visibly split but the
    # closing tax label is illegible. There is no numeric assertion in this case.
    if (
        not found
        and headings
        and i + 1 < len(lines)
        and boxes
        and _same_column(boxes[i], boxes[i + 1])
        and re.search(r"[￥¥][1-9][0-9]{0,5}$", lines[i].rstrip())
        and re.match(r"[0-9]{2,11}(?:[.．][0-9]{2})?元?[）)]", lines[i + 1].lstrip())
    ):
        return {"status": "region_only"}
    return found


# Raw digits with damaged punctuation or unreadable uppercase characters.
# Restrict to a single explicit gross header and its own parenthesized amount.
_LITERAL = re.compile(
    rf"(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?\s*+)?{GROSS_WITH_NOTE}"
    r"(?:为[:：]?|[:：])人民币（大写）[:：]?"
    rf"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿][\u4e00-\u9fff]{{0,35}}{CAPITAL_END})"
    r"（[￥¥](?P<digits>(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,3}|[0-9]{1,12}|[0-9]{1,3}[.．][0-9]{3})[.．][0-9]{2})元?）（含税）"
    r"(?:[。.]?$|(?P<net>(?:[。；;]其中[，,]?|[，,](?:其中[，,]?)?)不含税(?:价格?|价款|金额|人民币)))"
)


def _literal_amount(lines: list[str]) -> dict[str, str] | None:
    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.grounding import fold_brackets

    for count in range(1, len(lines) + 1):
        text = fold_brackets("".join(part.strip() for part in lines[:count]))
        m = _LITERAL.match(text)
        if not m or not any(m["digits"] in line for line in lines[:count]):
            continue
        if re.search(
            r"不含税|每期|支付|首期|定金|保证金|单价|美元|日元|税额|分期|违约|尾款|预付", m["words"]
        ):
            return None
        unclear = len(re.findall(r"[.．]", m["digits"])) > 1
        value = financial_amount(m["words"])
        if unclear and value:
            return {"status": "ambiguous", "words": m["words"], "digits": m["digits"], "computed": value}
        if not value:
            return {"status": "unclear_digits" if unclear else "unpaired", "digits": m["digits"]}
        # A second, separately headed net amount often wraps onto the next
        # line. Compare only the full labelled gross pair. Do not infer tax.
        if count == 2 and m.start("words") < len(lines[0].strip()) <= m.end("words"):
            boundary = len(lines[0].strip()) - m.start("words")
            number = Decimal(m["digits"].replace("，", "").replace(",", "").replace("．", "."))
            wrapped = boundary < len(m["words"])
            return {
                "status": "match" if number == Decimal(value) else "mismatch",
                "digits": m["digits"],
                "computed": value,
                "words": m["words"][:boundary] + "\n" + m["words"][boundary:] if wrapped else m["words"],
                "role": "gross",
                **({"words_layout": "wrapped"} if wrapped else {}),
            }
    return None


def date_options(lines: list[str]) -> list[dict[str, Any]]:
    """List only separately labelled literal dates. Never assign the signing role by position."""
    from omniocr.extraction.signing import SIGNING_LABEL, scoped_slot, signing_sections
    from omniocr.repair.date_band import regional_date

    if not 1 <= len(lines) <= 32 or sum(map(len, lines)) > 4096:
        return []
    options = []
    for i, line in enumerate(lines):
        if len(line) > 512:
            continue
        for slot in signing_sections(line):
            match = SIGNING_LABEL.search(slot)
            if not match:
                continue
            prefix, reading = scoped_slot(slot) or ("", slot)
            date = regional_date([reading])
            if date["status"] in ("day", "month"):
                options.append(
                    {
                        "line": i + 1,
                        "label": prefix + date["label"],
                        "raw": date["raw"],
                        "normalized": date["normalized"],
                    }
                )
    return options[:8]


def numeric_line(lines: list[str], digits: str) -> int | None:
    """Return a 1-based line only for one contiguous numeric literal in the crop."""
    if not digits or "\n" in digits:
        return None
    literal = re.compile(r"(?<![0-9.,，．])" + re.escape(digits) + r"(?![0-9.,，．])")
    found = [i for i, line in enumerate(lines, 1) for _ in literal.finditer(line)]
    return found[0] if len(found) == 1 else None


def numeric_lines(lines: list[str], digits: str, polygons: list[Any] | None = None) -> list[int]:
    """Locate both halves only for a unique adjacent pair with the same original punctuation."""
    if "\n" not in digits:
        pos = numeric_line(lines, digits)
        return [pos] if pos else []
    if digits.count("\n") != 1:
        return []
    if polygons and len(polygons) == len(lines) and len(lines) <= 32 and (boxes := _bounds(polygons)):
        from omniocr.repair.price_band import explicit_total_cue

        headings = [i for i, t in enumerate(lines) if explicit_total_cue(t)]
        if (
            len(headings) == 1
            and (partial := _partial_tax(lines, boxes, headings[0]))
            and partial[0]["digits"] == digits
        ):
            return partial[1]
    first, last = digits.split("\n")
    if first.isdecimal() and re.fullmatch(r"[0-9]+(?:[.．][0-9]+){0,2}", last):
        from omniocr.extraction.grouped_price import wrapped_rows

        matches = [
            i
            for i, (a, b) in enumerate(zip(lines, lines[1:], strict=False), 1)
            if (pair := wrapped_rows(a, b)) and pair["digits"] == digits
        ]
        return [matches[0], matches[0] + 1] if len(matches) == 1 else []
    early = bool(
        re.fullmatch(r"[0-9]{1,2}\n[0-9]{1,2}[,，][0-9]{3}[.．][0-9]{2}", digits)
        and re.fullmatch(r"[0-9]{2,3}[,，][0-9]{3}[.．][0-9]{2}", first + last)
    )
    if not early and (
        not re.fullmatch(r"[0-9]{1,3}[,，.．][0-9]{0,2}", first)
        or not re.fullmatch(r"[0-9]{1,3}[.．][0-9]{2}", last)
        or len(re.split(r"[,，.．]", first)[1]) + len(last[:-3]) != 3
    ):
        return []
    pairs = [
        i
        for i, (a, b) in enumerate(zip(lines, lines[1:], strict=False), 1)
        if a.rstrip().endswith(("￥" + first, "¥" + first))
        and re.match(re.escape(last) + r"元?[）)][（(]含税[）)]", b.lstrip())
    ]
    return [pairs[0], pairs[0] + 1] if len(pairs) == 1 else []


def crop_markers(region: dict[str, Any], polygons: list[Any], positions: list[int]) -> list[dict[str, Any]]:
    """Map bound line polygons to the 400 DPI input. No estimated character boxes."""
    x, y, _, _ = region["roi"]
    return [
        {"line": n, "polygon": [[2 * (px - x), 2 * (py - y)] for px, py in polygons[n - 1]]}
        for n in positions
        if 1 <= n <= len(polygons)
    ]
