"""Advisory-only same-engine rereads of flagged decimal amounts."""

import re
from collections.abc import Iterable, Sequence
from decimal import Decimal

from omniocr.domain.ir import Atom

DECIMAL = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,15})\.[0-9]{2}")


# Do not parse the prefix as a currency or a digit. A separate full reading is required.
_PREFIX = re.compile(
    r"[^:：\n]{0,24}(?:金额|价款|合计|税额)[^:：0-9\n]{0,10}[:：]\s*"
    r"([半羊¥￥])\s*([LlI])\s*(" + DECIMAL.pattern + ")"
)


# Confusion observed in a raster contract. Only request a separate reading.
# Keep this out of the invoice arithmetic exception and never strip it to parse a value.
_SCAN_PREFIX = re.compile(r"(?:合同总?)?金额[:：]\s*([站闻])\s*(L)\s*(" + DECIMAL.pattern + ")")


# A two-digit group starting with zero after a vertical mark is suspicious.
# This can only qualify an existing, separately located OCR result for human review.
_ZERO_GROUP = re.compile(r"(?:合同总?)?金额[:：] *半L(0[0-9],[0-9]{3}\.[0-9]{2})")


def _prefix_match(text: str) -> re.Match[str] | None:
    if len(text) > 96:
        return None
    value = text.strip()
    return _PREFIX.fullmatch(value) or _SCAN_PREFIX.fullmatch(value)


# On a blurred currency row OCR can insert a vertical mark *within* the
# leading digits. Match only one mark in a complete, labelled decimal.
# This comparison key is never exported as a prediction or normalized value.
_EMBEDDED = re.compile(
    r"(?:合同总金额|合同金额|合同价款|金额|合计金额)[:：] *([半羊¥￥]) *"
    r"([0-9]{1,2})([LlI])([0-9][0-9,]{0,16}\.[0-9]{2})"
)


def _embedded(text: str) -> re.Match[str] | None:
    hit = _EMBEDDED.fullmatch(text.strip()) if len(text) <= 96 else None
    if hit and DECIMAL.fullmatch(hit[2] + hit[4]):
        return hit
    return None


def inserted_mark(text: str) -> str | None:
    match = _embedded(text)
    return match[3] if match else None


def ambiguous_prefix(text: str) -> bool:
    return _prefix_match(text) is not None or _embedded(text) is not None


def _suffix(original: str) -> tuple[str, str] | None:
    if inserted := _embedded(original):
        return inserted[1], inserted[2] + inserted[3] + inserted[4]
    if prefix := _prefix_match(original):
        return prefix[1] + prefix[2], prefix[3]
    # A currency glyph merged with a leading digit may appear as one spurious word.
    # Keep that entire word inside the crop. Do not interpret the glyph as a currency.
    value = re.split("[:：]", original)[-1].strip()
    match = re.fullmatch(r"([^\d\s.,+()−-]?)\s*(" + DECIMAL.pattern + ")", value)
    return (match[1], match[2]) if match else None


def amount_target(line: Atom, words: Sequence[Atom]) -> tuple[float, float, float, float] | None:
    """Use only observed word coordinates. Keep line height so small punctuation is not cut off."""
    if (
        not line.polygon
        or not line.candidate_ids
        or not (line.attributes.get("amount_digit_alert") or line.attributes.get("amount_prefix_alert"))
    ):
        return None
    parts = _suffix(line.text)
    if not parts:
        return None
    # If OCR split the amount across words, require the whole suffix including punctuation.
    expected = "".join(parts)
    suffix: list[Atom] = []
    text = ""
    for word in reversed(words):
        if not word.polygon or word.parent_id != line.atom_id:
            return None
        suffix.append(word)
        text = word.text.strip() + text
        if len(text) >= len(expected):
            break
    if text != expected:
        return None
    xs = [x for w in suffix for x, _ in w.polygon or []]
    ys = [y for _, y in line.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def leading_digit_candidate(original: str, reread: str) -> bool:
    """Only suggest a complete observed amount, never join characters from two readings."""
    before = _suffix(original)
    if not before or not DECIMAL.fullmatch(reread):
        return False
    new = reread.replace(",", "")
    if inserted := _embedded(original):
        return new == (inserted[2] + inserted[4]).replace(",", "")
    if len(original) <= 96 and (group := _ZERO_GROUP.fullmatch(original.strip())):
        return reread.startswith("1") and reread[1:] == group[1]
    if ambiguous_prefix(original):
        return new == before[1].replace(",", "")
    return new[0] != "0" and new[1:] == before[1].replace(",", "")


_SUMMARY_AMOUNT = re.compile(r"(合计金额|合计税额)[:：]\s*[¥￥半羊]?\s*(" + DECIMAL.pattern + ")")
_GROSS = re.compile(r"价税合计(?:[（(〈]小写[）)〉])?[:：]")


def invoice_total_candidate(original: str, reread: str, page_lines: Iterable[tuple[str, bool]]) -> bool:
    """Allow a full observed reread for review when the printed invoice summary corroborates it.

    A prefix resembling 'L' can obscure a digit. Never derive a replacement from arithmetic.
    The proposed value must already occur in a single local OCR observation. Reject duplicate
    sections, unlocated lines, negative amounts, other digit changes and cross-page sums.
    """
    if not _GROSS.match(original) or not ambiguous_prefix(original) or not DECIMAL.fullmatch(reread):
        return False
    prefix = _PREFIX.fullmatch(original.strip())
    value = reread.replace(",", "")
    if not prefix or value != "1" + prefix[3].replace(",", ""):
        return False
    totals: dict[str, Decimal] = {}
    gross = False
    for text, located in page_lines:
        if not text.startswith(("合计金额", "合计税额", "价税合计")):
            continue
        if not located or gross or len(text) > 96:
            return False
        if text == original:
            gross = True
            continue
        m = _SUMMARY_AMOUNT.fullmatch(text.strip())
        if not m or m[1] in totals:
            return False
        totals[m[1]] = Decimal(m[2].replace(",", ""))
    return gross and len(totals) == 2 and sum(totals.values()) == Decimal(value)
