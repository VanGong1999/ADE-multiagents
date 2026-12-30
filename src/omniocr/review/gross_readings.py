"""Compare observed whole-page OCR candidates to a gross-price reread without repairing digits."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from omniocr.domain.geometry import polygon_bbox
from omniocr.extraction.cny import financial_amount
from omniocr.extraction.contract_price import CAPITAL_END, GROSS_WITH_NOTE
from omniocr.extraction.grounding import fold_brackets
from omniocr.repair.mobile_band import _bounds, _same_column, numeric_lines, price_reading
from omniocr.repair.price_band import explicit_total_cue

# This grammar locates a comparison, never a value for extraction or correction.
# Retain uncertain glyphs and blank rules exactly as observed. Only the complete
# gross declaration can precede a separate net-price clause.
_READING = re.compile(
    rf"(?P<lead>(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?)?{GROSS_WITH_NOTE})"
    r"(?:为[:：]?|[:：])人民币（大写）[:：]?[_＿]{0,12}"
    rf"(?P<words>[一-鿿]{{1,36}}{CAPITAL_END})"
    r"[_＿]{0,12}[,，]?（(?:小写[:：]?)?(?P<symbol>[¥￥YＹyｙ]?)[_＿]{0,8}"
    r"(?P<digits>(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,3}|[0-9]{1,3}[.．][0-9]{3}|[0-9]{1,12})[.．][0-9]{2}|[1-9][0-9]{4,11})"
    r"[_＿]{0,8}元?）（含税）"
    r"(?:[。.]?|[，,][本该]合同价格包括.{1,80}|(?:[。;；]其中[，,]?|[，,](?:其中[，,]?)?)不含税(?:价[格款]?|金额|人民币).{0,180})"
)
_UNSAFE = re.compile(
    r"暂定|估算|暂估|保证金|另付|另计|另行支付|尾款|定金|单价|首期|分期|实际以|每期|美元|港币|日元|欧元|[€$£]"
)


@dataclass(frozen=True)
class Reading:
    lead: str
    symbol: str
    digits: str
    words: str
    rows: int

    def display(self, engine: str) -> dict[str, Any]:
        amount = financial_amount(self.words)
        ambiguous = len(re.findall("[.．]", self.digits)) > 1
        clear = self.symbol in {"￥", "¥"}
        number = re.sub(r"[,，\s]", "", self.digits).replace("．", ".")
        return {
            "engine": engine,
            "symbol": self.symbol,
            "digits": self.digits,
            "words": self.words,
            "marker_unclear": not clear,
            "ambiguous": ambiguous,
            "words_unreadable": amount is None,
            "words_conflict": bool(amount and clear and not ambiguous and Decimal(number) != Decimal(amount)),
        }


def gross_sample(lines: list[str], *, wrapped_integer: bool = False) -> Reading | None:
    if not 1 <= len(lines) <= 2 or any(not s.strip() or len(s) > 512 for s in lines):
        return None
    # Spaces between Han characters are common in Tesseract. A digit gap is
    # not a delimiter, a thousands separator, or a licence to join two values.
    original = "\n".join(lines)
    if any(re.search(r"[0-9,.，．]\s+[0-9,.，．]", line) for line in lines):
        return None
    text = "".join(fold_brackets(original).split())
    if _UNSAFE.search(text) or not (m := _READING.fullmatch(text)):
        return None
    if not re.search("[壹贰叁肆伍陆柒捌玖拾佰仟万亿]", m["words"]) or re.search(
        r"税|单价|预付|付款|支付|折扣|价款|小写|合同|价格|费", m["words"]
    ):
        return None
    raw = m["digits"]
    whole = raw.isdecimal()
    if whole and (
        not wrapped_integer
        or len(lines) != 2
        or m["symbol"] not in {"￥", "¥"}
        or not m["words"].endswith(("元整", "圆整", "元正", "圆正"))
    ):
        return None
    if len(lines) == 2:
        cut = len("".join(fold_brackets(lines[0]).split()))
        if m.start("digits") < cut < m.end("digits"):
            n = cut - m.start("digits")
            valid = (
                (1 <= n <= 6 and len(raw) - n >= 2)
                if whole
                else (1 <= n <= 2 and bool(re.fullmatch(r"[0-9]{1,2}[,，.．][0-9]{3}[.．][0-9]{2}", raw[n:])))
            )
            if not valid and wrapped_integer and not whole:
                # A decimal split must be witnessed by both complete printed rows.
                from omniocr.extraction.grouped_price import wrapped_rows

                plain = wrapped_rows(text[:cut], text[cut:])
                valid = bool(plain and plain["digits"] == raw[:n] + "\n" + raw[n:])
            if (
                not valid
                or not lines[0].rstrip().endswith(raw[:n])
                or not lines[1].lstrip().startswith(raw[n:])
            ):
                return None
            raw = raw[:n] + "\n" + raw[n:]
        elif whole or cut < m.start("words") or cut > m.start("symbol"):
            return None
    if "\n" not in raw and raw not in lines[-1]:
        return None
    positions = [idx for idx, ch in enumerate(original) if not ch.isspace()]
    words = original[positions[m.start("words")] : positions[m.end("words") - 1] + 1]
    return Reading(m["lead"].replace("．", "."), m["symbol"], raw, words, len(lines))


def _stacked(rows: list[dict[str, Any]]) -> bool:
    boxes = _bounds([row.get("polygon") for row in rows])
    return bool(boxes and (len(boxes) == 1 or _same_column(boxes[0], boxes[1])))


def _uncertain_peer(lines: list[str], local: Reading) -> dict[str, Any] | None:
    """Retain a damaged section or marker only as a warning beside an aligned reading.

    Do not repair the missing section, infer currency, or expose any other clause.
    This is called only for the two fully observed Tesseract rows.
    """
    if len(lines) != 2 or local.rows != 2 or any(len(t) > 512 for t in lines):
        return None
    verified = re.fullmatch(r"([0-9]{1,2})\.[0-9]{1,2}(" + GROSS_WITH_NOTE + r")", local.lead)
    if not verified or local.symbol not in {"￥", "¥"} or "\n" in local.digits:
        return None
    head, figures = ("".join(fold_brackets(line).split()) for line in lines)
    if _UNSAFE.search(head + figures) or re.search(r"[0-9,.，．]\s+[0-9,.，．]", lines[1]):
        return None
    damaged = re.fullmatch(
        re.escape(verified[1])
        + r"[.．][?？_□◇。·、．.�]"
        + re.escape(verified[2])
        + r"为[:：]?人民币（大写）[:：]?[_＿]{0,12}([一-鿿]{1,36}[元圆](?:整|正))[_＿]{0,12}",
        head,
    )
    if not damaged or re.search(r"税|单价|预付|付款|支付|折扣|价款|小写|合同|价格|费", damaged[1]):
        return None
    if not re.search("[壹贰叁肆伍陆柒捌玖拾佰仟万亿]", damaged[1]):
        return None
    tail = re.fullmatch(
        r"（([A-Za-z¥￥])[_＿]{0,8}([0-9]{1,3}(?:[,，][0-9]{3}){1,3}[.．][0-9]{2})[_＿]{0,8}元?）（含税）"
        r"(?:[。.]?|[，,]其中[，,]?不含税(?:价格?|金额|人民币).{0,160})",
        figures,
    )
    if not tail or tail[2] not in lines[1]:
        return None
    positions = [i for i, ch in enumerate(lines[0]) if not ch.isspace()]
    literal = lines[0][positions[damaged.start(1)] : positions[damaged.end(1) - 1] + 1]
    return {**Reading(head, tail[1], tail[2], literal, 2).display("E09"), "section_unclear": True}


def _fragment_peer(lines: list[str], local: Reading) -> dict[str, Any] | None:
    """A damaged marker may leave aligned digits. Never supply the missing prefix."""
    if len(lines) != 2 or "\n" not in local.digits or local.symbol not in {"￥", "¥"}:
        return None
    if any(len(t) > 512 for t in lines) or _UNSAFE.search("".join("".join(lines).split())):
        return None
    a, b = lines
    # Preserve OCR confusers exactly, including an unreadable 大写 label. These
    # observations can warn about disagreements, never complete a currency mark.
    head = re.fullmatch(
        re.escape(local.lead) + r"为[:：]?人民币（(?P<label>大写|大与)）[:：]?[_＿]{0,8}"
        rf"(?P<words>[一-鿿]{{1,36}}(?:{CAPITAL_END}|[元圆]参角[壹贰叁肆伍陆柒捌玖]分))"
        r"(?P<bracket>（{0,2})(?P<mark>[一-鿿A-Za-z?？□#]{1,2})(?P<digits>[0-9]{0,6})",
        "".join(fold_brackets(a).split()).replace("．", "."),
    )
    tail = re.fullmatch(
        r"([0-9]{2,11}(?:[.．][0-9]{2})?|[0-9]{1,2}[，,.．][0-9]{3}[.．][0-9]{2})[_＿]{0,8}元?）（含税）"
        r"(?:[。.]?|[，,][该本]合同价格包括[一-鿿，、。]{1,80})",
        "".join(fold_brackets(b).split()),
    )
    if (
        not head
        or not tail
        or not b.lstrip().startswith(tail[1])
        or not a.rstrip().endswith(head["digits"])
        or re.search(
            "支付|税|折扣|价格|合同|单价|预付|价款|费用|分期|未付|余额", head["words"] + head["mark"]
        )
        or not re.search("[壹贰叁肆伍陆柒捌玖拾佰仟万亿]", head["words"])
        or tail[1].isdecimal() != local.digits.split("\n")[1].isdecimal()
        or (len(head["bracket"]) == 2 and head["mark"] not in {"关", "半", "羊", "Y"})
        or (head["label"] != "大写" and (not head["digits"] or head["mark"] not in {"关", "半", "羊", "Y"}))
    ):
        return None
    positions = [i for i, ch in enumerate(a) if not ch.isspace()]
    literal = a[positions[head.start("words")] : positions[head.end("words") - 1] + 1]
    raw = head["digits"] + "\n" + tail[1]
    marker = a[positions[head.start("mark")] : positions[head.end("mark") - 1] + 1]
    return {
        **Reading(local.lead, marker, raw, literal, 2).display("E09"),
        "prefix_missing": not head["digits"],
        **({"damaged_label": head["label"]} if head["label"] != "大写" else {}),
        **(
            {"extra_bracket": a[positions[head.start("bracket")] : positions[head.end("bracket") - 1] + 1]}
            if len(head["bracket"]) == 2
            else {}
        ),
    }


def _open_reading(lines: list[str], polygons: list[Any], i: int) -> tuple[Reading, list[int], str] | None:
    """A separated or incomplete tax marker gives positions for comparison only."""
    result = price_reading(lines, polygons)
    if (
        not result
        or result.get("boundary") not in ("detached", "open")
        or result.get("status") != "region_only"
    ):
        return None
    positions = [p - 1 for p in numeric_lines(lines, result["digits"], polygons)]
    if len(positions) not in (2, 3) or positions[0] != i:
        return None
    title = fold_brackets(lines[i].strip())
    match = re.fullmatch(
        rf"(?P<lead>(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?\s*)?{GROSS_WITH_NOTE})"
        r"为[:：]?人民币（大写）[:：]?" + re.escape(result["words"]) + r"（(?P<symbol>[￥¥])[1-9][0-9]{0,5}",
        title,
    )
    if not match:
        return None
    lead = "".join(match["lead"].split()).replace("．", ".")
    return Reading(lead, match["symbol"], result["digits"], result["words"], 2), positions, result["boundary"]


def compare_gross(
    doc: dict[str, Any],
    hits: list[dict[str, Any]],
    region: dict[str, Any],
    lines: list[str],
    polygons: list[Any],
) -> tuple[dict[str, Any], str] | None:
    """Resolve only unshared candidates bound to the visible atom, page, ROI and OCR attempt."""
    if region.get("engine") != "E10" or not 1 <= len(lines) <= 32 or len(polygons) != len(lines):
        return None
    headings = [i for i, t in enumerate(lines) if explicit_total_cue(t)]
    if len(headings) != 1 or _UNSAFE.search("".join("".join(lines).split())):
        return None
    i = headings[0]
    read = gross_sample(lines[i : i + 1]) or gross_sample(lines[i : i + 2], wrapped_integer=True)
    boundary = None
    if read:
        indices = list(range(i, i + read.rows))
    elif open_reading := _open_reading(lines, polygons, i):
        read, indices, boundary = open_reading
    else:
        return None
    if not read.symbol or not explicit_total_cue(lines[i]):
        return None
    boxes = _bounds([polygons[k] for k in indices])
    if not boxes or (read.rows == 2 and not _same_column(boxes[0], boxes[1])):
        return None
    idx = region["page_index"]
    rows = sorted(
        [
            a
            for page in doc["pages"]
            if page["page_index"] == idx
            for a in page["atoms"]
            if a["kind"] == "line"
        ],
        key=lambda a: (a["reading_order"], a["atom_id"]),
    )
    start = next((j for j, a in enumerate(rows) if a["atom_id"] == region["atom_id"]), None)
    if start is None:
        return None
    atoms = rows[start : start + read.rows]
    if len(atoms) != read.rows or not atoms[0].get("parent_id"):
        return None
    if not _stacked(atoms) or (len(atoms) > 1 and atoms[0]["reading_order"] >= atoms[1]["reading_order"]):
        return None
    observed = {h["atom_id"]: h for h in hits if h["page_index"] == idx and h["kind"] == "line"}
    x, y, r, b = region["roi"]
    if not all(x <= u <= r and y <= v <= b for k in indices for u, v in polygons[k]):
        return None
    for j, a in enumerate(atoms):
        h = observed.get(a["atom_id"])
        if (
            not h
            or a["parent_id"] != atoms[0]["parent_id"]
            or a["page_index"] != idx
            or a["localization"] != "native"
            or a.get("text") != h["text"]
            or not a.get("polygon")
            or a["polygon"] != h["polygon"]
            or not all(x <= px <= r and y <= py <= b for px, py in a["polygon"])
            or polygon_bbox(a["polygon"]).iou(polygon_bbox(polygons[indices[j]])) < 0.4
        ):
            return None
    refs = Counter(
        cid
        for page in doc["pages"]
        for a in page["atoms"]
        if a["kind"] == "line"
        for cid in set(a.get("candidate_ids", []))
    )
    ids = {cid for a in atoms for cid in a.get("candidate_ids", []) if refs[cid] == 1}
    eligible = [c for c in doc.get("candidates", []) if c["candidate_id"] in ids]
    pool = {c["candidate_id"]: c for c in eligible}
    if len(pool) != len(eligible):
        return None
    views = []
    pins = []
    for engine in ("E09", "E10"):
        group = []
        for a in atoms:
            options = [
                pool[k] for k in a.get("candidate_ids", []) if k in pool and pool[k]["engine_id"] == engine
            ]
            if len(options) != 1:
                break
            c = options[0]
            if (
                c.get("granularity") != "line"
                or c.get("localization") != "native"
                or c["page_index"] != idx
                or not c.get("attempt_id")
                or not c.get("raw_artifact_id")
                or c.get("repair_accepted") is not None
                or not _bounds([c.get("polygon")])
                or not all(x <= px <= r and y <= py <= b for px, py in c["polygon"])
                or polygon_bbox(a["polygon"]).iou(polygon_bbox(c["polygon"])) < 0.5
            ):
                break
            group.append(c)
        if (
            len(group) != len(atoms)
            or not _stacked(group)
            or len({(c["attempt_id"], c["raw_artifact_id"], c.get("engine_version")) for c in group}) != 1
        ):
            continue
        raw = [c["text"] for c in group]
        sample = gross_sample(raw, wrapped_integer=True)
        if sample and sample.lead == read.lead:
            views.append(sample.display(engine))
        elif engine == "E09" and (uncertain := _uncertain_peer(raw, read) or _fragment_peer(raw, read)):
            views.append(uncertain)
        else:
            continue
        pins.extend(group)
    # Partial context needs two actual page observers. An E10 crop cannot
    # substitute for a missing E10 page observation or an independent attempt.
    if not views or views[0]["engine"] != "E09":
        return None
    if len(views) == 1 and (boundary or views[0].get("section_unclear") or "prefix_missing" in views[0]):
        return None
    if any(len({c[k] for c in pins}) != len(views) for k in ("attempt_id", "raw_artifact_id")) or set(
        region.get("candidate_ids", ())
    ).intersection(c["candidate_id"] for c in pins):
        return None
    views.append(
        {**read.display("E10"), "regional": True, **({"tax_boundary": boundary} if boundary else {})}
    )
    sequences = {re.sub("[^0-9]", "", v["digits"]) for v in views}
    # A missing prefix cannot hide a conflict in the visible continuation.
    partial = next((v["digits"] for v in views if v.get("prefix_missing")), None)
    status = (
        "incomplete"
        if partial
        and all(
            v["digits"].partition("\n")[2] == partial.removeprefix("\n")
            for v in views
            if v["engine"] == "E10"
        )
        and len({v["digits"] for v in views if v["engine"] == "E10"}) == 1
        else "different"
        if len(sequences) > 1
        else "boundary"
        if boundary
        else "punctuation"
        if any(v["ambiguous"] for v in views)
        or len({bool(re.search(r"[.．][0-9]{2}$", v["digits"])) for v in views}) > 1
        else "same_digits"
    )
    result = {
        "status": status,
        "readings": views,
        "atom_id": atoms[-1]["atom_id"],
        "crop_line": indices[read.rows - 1] + 1,
    }
    digest = hashlib.sha256(
        json.dumps(["gross-observed-v1", pins], sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    return result, digest
