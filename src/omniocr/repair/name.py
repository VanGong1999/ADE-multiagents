"""One-character alternatives for a printed contract name. Never automatic replacements."""

import re
from collections.abc import Sequence

from omniocr.fusion.coverage import covered_fraction

Box = tuple[float, float, float, float]
_LABELS = {
    "signer": r"签字人",
    "party_a": r"甲方(?:[（(〈](?:需方|采购方|买方)[）)])?",
    "party_b": r"乙方(?:[（(〈](?:供方|供应商|卖方)[）)])?",
}


def literal_name(line: str, role: str) -> str | None:
    label = _LABELS.get(role)
    if not label:
        return None
    value = r"[一-鿿]{2,4}" if role == "signer" else r"[一-鿿]{2,28}(?:有限责任公司|有限公司)"
    match = re.fullmatch(rf"{label}[:：]({value})", line)
    return match[1] if match else None


def alternate_name(
    role: str, source: str, reading: str, ranges: Sequence[Sequence[int]], original: Box, reread: Box
) -> tuple[str, int] | None:
    before, after = literal_name(source, role), literal_name(reading, role)
    if (
        not before
        or not after
        or len(before) != len(after)
        or source[: -len(before)] != reading[: -len(after)]
    ):
        return None
    differences = [i for i, (a, b) in enumerate(zip(before, after, strict=True)) if a != b]
    if len(differences) != 1:
        return None
    index = differences[0]
    if not any(0 <= lo <= index < hi <= len(before) for lo, hi in ranges):
        return None
    if min(covered_fraction(original, [reread]), covered_fraction(reread, [original])) < 0.85:
        return None
    return after, index
