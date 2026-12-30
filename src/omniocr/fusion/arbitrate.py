"""Line-level arbitration over aligned regions (FR-06, PRD §8.3).

Whole candidate lines are selected, never spliced; votes count once per upstream lineage; a numeric
disagreement always goes to review; nothing is ``accepted`` unless a calibrated acceptance gate
explicitly allows it. Risk heuristics (repetition, truncation, abnormal characters, instruction-like
text) flag for review; they are not proof of hallucination."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from omniocr.domain.geometry import polygon_bbox
from omniocr.domain.source_readings import joined_company
from omniocr.domain.states import QualityDisposition as Q
from omniocr.fusion.align import Region
from omniocr.fusion.normalize import COMPARISON_POLICY, comparison_text, edit_distance

_DIGIT = re.compile(r"\d")
_REPEAT = re.compile(r"(.{4,}?)\1{2,}")
_ABNORMAL = re.compile(r"[\ufffd\u0000-\u0008\u000b\u000c\u000e-\u001f]")
_INSTRUCTION = re.compile(
    r"(ignore (all|previous)|忽略(之前|以上)|system prompt|调用工具|execute|运行命令)", re.I
)


@dataclass
class Decision:
    region_id: str
    status: Q
    chosen: list[str]
    text: str | None
    engine_id: str | None
    reasons: list[str]
    support: int = 0
    alternatives: list[dict[str, object]] = field(default_factory=list)
    edit_distance: int | None = None
    risk_flags: list[str] = field(default_factory=list)
    rules_violated: list[str] = field(default_factory=list)
    comparison_policy: str = COMPARISON_POLICY
    calibration: str = "uncalibrated"

    def to_json(self) -> dict[str, object]:
        return {**self.__dict__, "status": self.status.value}


AcceptGate = Callable[["Decision"], bool]
Validator = Callable[[str], list[str]]


def risk_flags(text: str) -> list[str]:
    flags = []
    if _REPEAT.search(text):
        flags.append("repetition")
    if text.endswith(("...", "…")):
        flags.append("possible_truncation")
    if text and len(_ABNORMAL.findall(text)) / len(text) > 0.1:
        flags.append("abnormal_characters")
    if _INSTRUCTION.search(text):
        flags.append("instruction_like")
    return flags


def _contract_readable(text: str) -> bool:
    """Tie break only on complete, verifiable syntax, never on incomparable native scores."""
    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import (
        figures_first_pair,
        gross_tax_mismatch,
        printed_total,
        written_first_pair,
    )
    from omniocr.extraction.grounding import fold_brackets
    from omniocr.extraction.normalize import normalize
    from omniocr.repair.contract_format import FIELDS
    from omniocr.repair.date_band import regional_date

    if len(text) > 512 or risk_flags(text):
        return False
    if "签" in text and regional_date([text])["status"] == "day":
        return True
    if "合同" not in text and "协议" not in text and "总额" not in text:
        return False
    folded = fold_brackets(text)
    if pair := written_first_pair(folded) or figures_first_pair(folded):
        words = financial_amount(text[pair[2] : pair[3]])
        digits = normalize(text[pair[0] : pair[1]], FIELDS["amount"])
        if words and digits.value and not digits.reasons:
            from decimal import Decimal

            return Decimal(words) == Decimal(digits.value) and not gross_tax_mismatch(folded, digits.value)
    if (form := printed_total(folded)) and not form.continues and not form.stencil:
        from omniocr.extraction.contract_price import tax_detail

        detail = tax_detail(form.breakdown, form.number) if form.breakdown else None
        return bool(detail and detail["tax_status"] == "match")
    return False


_CODE = re.compile(r"合同(?:编号|编码|号码)[:：][A-Za-z0-9]+(?:[-_/][A-Za-z0-9]+)*")


_PREFIXED_CODE = re.compile(
    r"(本?合同(?:编号|编码|号码))\s*[:：]\s*([A-Z]{2,5}|[一-鿿])([-_/][0-9]{2,12}[-_/][0-9]{2,12})"
)


def _prefix_preference(first: str, second: str) -> bool:
    """One ambiguous glyph versus an observed Latin prefix on the same two numeric groups.

    A Han prefix could be genuine. This affects only review order, never consensus.
    Neither the punctuation nor the prefix is transferred between the two lines.
    """
    left = _PREFIXED_CODE.fullmatch(first.strip())
    right = _PREFIXED_CODE.fullmatch(second.strip())
    return bool(
        left
        and right
        and left[1] == right[1]
        and left[3] == right[3]
        and len(left[3]) >= 8
        and left[2].isascii()
        and not right[2].isascii()
    )


def _literal_preference(first: str, second: str) -> bool:
    """Only favor an observed complete line when the other has the same heading."""
    from omniocr.extraction.contract_price import service_capitals, standalone_capitals
    from omniocr.extraction.grounding import fold_brackets

    if max(len(first), len(second)) > 512 or risk_flags(first) or risk_flags(second):
        return False
    # A spaced identifier can lose its leading zeroes if a substring is selected.
    # Check equality without layout gaps but retain the complete unmodified line.
    if "合同" in first:
        if _prefix_preference(first, second):
            return True
        compact = "".join(first.split())
        if (
            compact == "".join(second.split())
            and _CODE.fullmatch(compact)
            and re.search("[0-9]", compact)
            and 2 <= len(compact[5:]) <= 64
        ):
            label, token = compact[:4], compact[5:]
            return bool(
                re.fullmatch(label + r"\s*[:：]\s*" + re.escape(token), first.strip())
                and not re.fullmatch(label + r"\s*[:：]\s*" + re.escape(token), second.strip())
            )
    # A complete financial spelling is preferable to a single damaged glyph.
    # Two different canonical totals are a conflict, regardless of input order.
    a, b = map(fold_brackets, (first, second))
    if (span := service_capitals(a)) and not standalone_capitals(b):
        # Favor a whole observed line, never splice numerals from two candidates.
        left, right = "".join(a.split()), "".join(b.split())
        start = len("".join(a[: span[0]].split()))
        if len(left) == len(right) and left[:start] == right[:start]:
            tail = right[start:].removesuffix("。")
            if (
                re.fullmatch(r"[一-鿿□�]{3,40}", tail)
                and not re.search("税|另|价|付|期|折|估|暂|美元|不|减|加|扣|整.+|正.+", tail)
                and not service_capitals(right)
                and 1 <= sum(x != y for x, y in zip(left, right, strict=True)) <= min(3, len(tail) // 3)
            ):
                return True
        return False
    if len(a) != len(b) or not (parsed := standalone_capitals(a)) or standalone_capitals(b):
        return False
    _, lo, hi = parsed
    return (
        a[:lo] == b[:lo]
        and a[hi:] == b[hi:]
        and bool(re.fullmatch(r"[一-鿿□�]+", b[lo:hi]))
        and not re.search("税|另|价|付|期|折|估|暂|美元", b[lo:hi])
        and sum(left != right for left, right in zip(a[lo:hi], b[lo:hi], strict=True)) == 1
    )


_SHORT_LABEL = {
    "签字人": "签字",
    "甲方": "甲",
    "乙方": "乙",
    "购买方名称": "购买名称",
    "销售方名称": "销售名称",
}


_NET_LINE = re.compile(
    r"(合计金额|合计额)[:：] *[¥￥] *((?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,16})\.[0-9]{2})"
)


def _only_lost_spaces(value: str, fragment: str) -> bool:
    # The shorter reading may omit spaces, but cannot introduce new word boundaries.
    if value.replace(" ", "") != fragment.replace(" ", ""):
        return False
    pos = 0
    for char in value:
        if fragment.startswith(char, pos):
            pos += 1
        elif char != " ":
            return False
    return pos == len(fragment)


def _date_pair(full: str, clipped: str) -> bool:
    m = re.fullmatch(r"(签订|开票)日期[:：] *([0-9]{4}(?:-[0-9]{2}-[0-9]{2}|年[0-9]{2}月[0-9]{2}日))", full)
    if not m:
        return False
    other = re.fullmatch(m[1] + r"期[:：] *(.+)", clipped)
    if not other or other[1] not in {m[2], m[2].replace("月", "").removesuffix("日")}:
        return False
    try:
        date(int(m[2][:4]), int(m[2][5:7]), int(m[2][8:10]))
    except ValueError:
        return False
    return True


def _label_reading(region: Region) -> tuple[str, str] | None:
    """Break a two-source spatial tie using an intact label, never a synthesized value."""
    if region.basis != "spatial" or len(region.members) != 2 or region.flags:
        return None
    a, b = region.members
    if (
        {a.engine_id, b.engine_id} != {"E04", "E09"}
        or not a.lineage
        or not b.lineage
        or a.lineage == b.lineage
        or a.merged
        or b.merged
        or not a.polygon
        or not b.polygon
        or max(len(a.text), len(b.text)) > 160
    ):
        return None
    if (
        polygon_bbox(a.polygon).iou(polygon_bbox(b.polygon)) < 0.70
        or risk_flags(a.text)
        or risk_flags(b.text)
    ):
        return None
    for full, short in ((a, b), (b, a)):
        if _date_pair(full.text, short.text):
            return full.engine_id, "complete_date_label"
        net = _NET_LINE.fullmatch(full.text)
        if net and net[1] == "合计金额":
            clipped = _NET_LINE.fullmatch(short.text)
            if clipped and clipped[1] == "合计额" and net[2] == clipped[2]:
                return full.engine_id, "complete_amount_label"
        joined = joined_company(full.text)
        match = joined or re.fullmatch(
            r"(甲方|乙方|购买方名称|销售方名称|签字人)[:：] *([^:：\n]+)", full.text
        )
        if not match:
            continue
        partial = re.fullmatch(_SHORT_LABEL[match[1]] + r"[:：] *([^:：\n]+)", short.text)
        if not partial:
            continue
        value, fragment = match[2], partial[1]
        if joined:
            if _only_lost_spaces(value, fragment):
                return full.engine_id, "complete_role_label"
            continue
        if match[1] == "签字人":
            # Preserve an observed personal name. Never move a word boundary or
            # infer a missing name component from a similar suffix.
            if fragment in (value, value.replace(" ", "")) and re.fullmatch(
                r"(?:[一-鿿]{2,6}|[A-Za-z][A-Za-z'-]{0,39}(?: [A-Za-z][A-Za-z'-]{0,39}){1,4})", value
            ):
                return full.engine_id, "complete_role_label"
            continue
        # Allow missing Latin word spaces. For a clipped Chinese name, require a
        # long, identical suffix and a short missing prefix, with no substitutions.
        latin = re.fullmatch(r"[A-Za-z][A-Za-z .&'-]{3,120} (?:Co|Ltd|Inc|LLC|Limited|Corp)\.?", value)
        han = re.fullmatch(r"[一-鿿]{4,100}有限公司", value)
        if not (
            (latin and value.replace(" ", "") == fragment.replace(" ", ""))
            or (han and len(fragment) >= 8 and len(value) - len(fragment) <= 3 and value.endswith(fragment))
        ):
            continue
        return full.engine_id, "complete_role_label"
    return None


def arbitrate(
    region: Region,
    accept: AcceptGate | None = None,
    validators: tuple[Validator, ...] = (),
    *,
    trusted_native: str | None = None,
) -> Decision:
    engines = sorted(
        {m.engine_id for m in region.members if not m.merged}, key=lambda e: _first_order(region, e)
    )
    options: list[tuple[str, list[str], str, str | None]] = []  # text, cand ids, engine, lineage
    for e in engines:
        got = region.engine_text(e)
        if got is not None and got[0].strip():
            lineage = next(m.lineage for m in region.members if m.engine_id == e)
            options.append((got[0], got[1], e, lineage))
    if not options:
        return Decision(region.region_id, Q.MISSING, [], None, None, ["no_candidate_text"])

    # Spatial alignment picks a reference by box count and engine ID. That order is
    # not a quality ranking. Prefer a validated, boxed native line only on ties.
    native = next((o for o in options if o[2] == trusted_native), None)
    prefer = (
        native is not None
        and region.basis == "spatial"
        and len(native[1]) == 1
        and not risk_flags(native[0])
        and any(m.candidate_id == native[1][0] and m.polygon for m in region.members)
    )
    label = _label_reading(region) if not prefer and len(options) == 2 else None
    if label:
        preferred_engine = label[0]
        options.sort(key=lambda o: o[2] != preferred_engine)
    if prefer:
        options.sort(key=lambda o: o[2] != trusted_native)

    local_tie = False
    price_scope = False
    if (
        not prefer
        and region.basis == "spatial"
        and len(options) == 2
        and {(o[2], o[3]) for o in options} == {("E09", "tesseract"), ("E10", "ppocrv5-mobile")}
        and all(len(o[1]) == 1 for o in options)
        and comparison_text(options[0][0]) != comparison_text(options[1][0])
    ):
        readable = [False, False]
        if all(m.polygon and not m.merged for m in region.members):
            from omniocr.domain.geometry import polygon_bbox

            if (
                len(region.members) == 2
                and polygon_bbox(region.members[0].polygon or []).iou(
                    polygon_bbox(region.members[1].polygon or [])
                )
                >= 0.5
            ):
                from omniocr.extraction.contract_price import restored_price_scope
                from omniocr.extraction.grounding import fold_brackets

                a, b = options[0][0], options[1][0]
                readable = [_contract_readable(a), _contract_readable(b)]
                if ("合同" in a or "协议" in a) and not risk_flags(a) and not risk_flags(b):
                    x, y = fold_brackets(a), fold_brackets(b)
                    scoped = [restored_price_scope(x, y), restored_price_scope(y, x)]
                    if scoped.count(True) == 1:
                        readable = scoped
                        price_scope = True
                if not any(readable):
                    readable = [_literal_preference(a, b), _literal_preference(b, a)]
                elif readable.count(True) == 1 and "签" in a and "签" in b:
                    from omniocr.extraction.signing import restored_scope

                    # A bare day is syntactically cleaner if OCR lost the signatory.
                    # Keep the whole qualified line as the review source instead.
                    if readable[0] and not risk_flags(b) and restored_scope(b, a):
                        readable = [False, True]
                    elif readable[1] and not risk_flags(a) and restored_scope(a, b):
                        readable = [True, False]
        if readable.count(True) == 1:
            local_tie = True
            if readable[1]:
                options.reverse()
    by_text: dict[str, list[tuple[str, list[str], str, str | None]]] = {}
    for o in options:
        by_text.setdefault(comparison_text(o[0]), []).append(o)

    def support(key: str) -> int:
        return len({o[3] for o in by_text[key] if o[3] is not None})

    # Python’s stable sort preserves the chosen display order on equal support.
    ranked = sorted(by_text, key=lambda k: -support(k))
    top = by_text[ranked[0]][0]
    reasons: list[str] = []
    alts = [
        {"text": by_text[k][0][0], "engines": [o[2] for o in by_text[k]], "support": support(k)}
        for k in ranked[1:]
    ]
    dist = edit_distance(ranked[0], ranked[1]) if len(ranked) > 1 else None
    has_geometry = region.polygon is not None
    if all(_ABNORMAL.sub("", o[0]).strip() == "" for o in options):
        return Decision(region.region_id, Q.UNREADABLE, [], None, None, ["no_readable_text"])

    if len(ranked) == 1:
        status = Q.PROVISIONAL
        if support(ranked[0]) >= 2:
            reasons.append("qualified_consensus")
        else:
            reasons.append("single_source")
    else:
        critical = any(_DIGIT.search(k) for k in ranked)
        if critical:
            status, reasons = Q.NEEDS_REVIEW, ["critical_disagreement"]
        elif support(ranked[0]) > support(ranked[1]):
            status, reasons = Q.PROVISIONAL, ["disagreement_resolved_by_independent_support"]
        else:
            status, reasons = Q.NEEDS_REVIEW, ["unresolved_disagreement"]
    if label:
        status = Q.NEEDS_REVIEW
        reasons.append(label[1])
    if prefer and top[2] == trusted_native and len(ranked) > 1 and support(ranked[0]) == support(ranked[1]):
        reasons.append("trusted_native_tie_break")
    if local_tie:
        status = Q.NEEDS_REVIEW
        reasons.append("printed_contract_tie_break")
        if price_scope:
            reasons.append("price_scope_disagreement")
    for flag in ("spanning_word_conflict", "padded_line_duplicate", "overlapping_row_conflict"):
        if flag in region.flags:
            status = Q.NEEDS_REVIEW
            reasons.append(flag)
    if "critical_disagreement" in region.flags and "critical_disagreement" not in reasons:
        reasons.append("critical_disagreement")
        status = Q.NEEDS_REVIEW
    if not has_geometry:
        status = Q.NEEDS_REVIEW
        reasons.append("no_visual_evidence")
    if region.basis == "text_only":
        reasons.append("weak_text_only_alignment")
    flags = risk_flags(top[0])
    violated = [v for check in validators for v in check(top[0])]
    if flags or violated:
        status = Q.NEEDS_REVIEW
    d = Decision(
        region.region_id,
        status,
        top[1],
        top[0],
        top[2],
        reasons,
        support(comparison_text(top[0])),
        alts,
        dist,
        flags,
        violated,
    )
    if d.status is Q.PROVISIONAL:
        if accept is not None and accept(d):
            d.status = Q.ACCEPTED
            d.calibration = "gate_passed"
        else:
            d.reasons.append("no_calibrated_acceptance")
    return d


def _first_order(region: Region, engine_id: str) -> int:
    for i, m in enumerate(region.members):
        if m.engine_id == engine_id:
            return i
    return len(region.members)
