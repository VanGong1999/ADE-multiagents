"""Bounded, same-line monetary cues. Do not convert units or assign a currency to bare digits."""

import re
import unicodedata
from dataclasses import dataclass, replace

_GAP = r"[^\S\r\n]{0,4}"
_CODE = r"(?<![A-Z])(?:CNY|RMB|USD|HKD|CAD|AUD|NZD|SGD|EUR|GBP|JPY|KRW|CHF|INR)(?![A-Z])"
_FOREIGN = rf"(?:美{_GAP}[元金]|港{_GAP}[元币]|日{_GAP}[元圆]|欧{_GAP}元|英镑|韩元|澳元|加元|新台币)"
_CURRENCY = rf"(?:人民币|{_FOREIGN}|{_CODE}|[¥$€£₩₹])"
_BEFORE = re.compile(rf"(?P<sign>[+−-]?){_GAP}(?P<currency>{_CURRENCY}){_GAP}\Z")
_AFTER = re.compile(
    rf"{_GAP}(?P<scale>百{_GAP}万|千{_GAP}万|千(?![克米瓦赫])|[万亿億萬])?{_GAP}"
    rf"(?P<currency>{_CURRENCY}|元|圆)?{_GAP}"
    rf"(?P<basis>[/每]{_GAP}(?:人次|小时|公斤|平方米|[天日月年季时次吨克件人台套份个张批米]))?"
)


@dataclass(frozen=True)
class MoneyContext:
    sign: str = ""
    prefix: str = ""
    suffix: str = ""
    scale: str = ""
    basis: str = ""

    @property
    def monetary(self) -> bool:
        return bool(self.prefix or self.suffix or self.scale)


def _part(match: re.Match[str] | None, key: str) -> str:
    return "".join((match[key] or "").split()) if match else ""


def money_context(text: str, start: int, end: int) -> MoneyContext:
    before = unicodedata.normalize("NFKC", text[max(0, start - 32) : start]).upper()
    after = unicodedata.normalize("NFKC", text[end : end + 32]).upper()
    left, right = _BEFORE.search(before), _AFTER.match(after)
    return MoneyContext(
        _part(left, "sign").replace("−", "-"),
        _part(left, "currency"),
        _part(right, "currency"),
        _part(right, "scale"),
        _part(right, "basis"),
    )


def separate_currency(gap: str, left: MoneyContext, right: MoneyContext) -> tuple[MoneyContext, MoneyContext]:
    """Avoid counting one shared marker twice when reviewing adjacent amounts.

    Use normalized offsets only within this gap. Never use them as evidence offsets
    or strip modifiers from extraction validators.
    """
    if not left.suffix or left.suffix != right.prefix or len(gap) > 64:
        return left, right
    between = unicodedata.normalize("NFKC", gap).upper()
    first, second = _AFTER.match(between), _BEFORE.search(between)
    if not first or not second or first.span("currency") != second.span("currency"):
        return left, right
    before = first.start("currency") - (first.end("scale") if first["scale"] else 0)
    after = len(between) - first.end("currency")
    if before < after:
        return left, replace(right, prefix="", sign="")
    return replace(left, suffix=""), right


def clipped_cny_context(text: str, start: int, end: int) -> bool:
    """Reject a partial quote even when the omitted modifier follows a valid CNY token."""
    # NUMBER_TOKEN also accepts 元 as a prefix. In 美元100 it would
    # otherwise retry a rejected "100" as the misleading substring "元100".
    if text[start:end].lstrip().startswith("元"):
        return True
    cues = money_context(text, start, end)
    after = unicodedata.normalize("NFKC", text[end : end + 32]).lstrip()
    return bool(
        cues.scale
        or cues.basis
        or cues.sign
        or after.startswith(("%", "‰"))
        or any(
            mark and mark not in {"CNY", "RMB", "人民币", "¥", "元", "圆"}
            for mark in (cues.prefix, cues.suffix)
        )
    )
