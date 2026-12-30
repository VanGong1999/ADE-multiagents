"""Signing dates must refer to this agreement. Keep offsets on the original line."""

import re

from omniocr.extraction.normalize import DATE_TOKEN, nfkc

_OTHER = re.compile(
    r"(?:(?:变更|调整|修改|修订|更新|更正)前|原有?|原始|旧|此前|上次|前次|先前|历史|首次拟|拟定?|预计|计划|预定|暂定|最迟|拟于|预估|"
    r"original|previous|prior|planned|proposed|estimated|expected|tentative|draft)"
    r"[)】\]]?(?:的|本|该|本次|约定|采购|服务|技术|销售|合同|协议|补充|框架|书|contract|agreement|signing|signature|execution){0,8}$"
)
_PLACE = re.compile(r"[，,；;]?\s*签[订约署]地点\s*[:：]\s*[一-鿿A-Za-z· \-]{1,80}[。；;]?")
_QUALIFIER = re.compile(
    r"预计|预定|预估|暂定|最迟|计划|拟定|待定|之前|以后|不晚于|不早于|截止|另定|原合同|原协议|"
    r"planned|proposed|estimated|tentative|expected|deadline",
    re.I,
)


def other_date_label(prefix: str) -> bool:
    key = "".join(nfkc(prefix[-64:]).lower().split()).rstrip(":([])-【】")
    return bool(_OTHER.search(key))


def signing_tail(tail: str) -> bool:
    """Only discard terminal punctuation or an explicit signing place, never another date."""
    text = tail.strip()
    return text in ("", "。", "；", ";") or (
        len(text) <= 112 and bool(_PLACE.fullmatch(text)) and not _QUALIFIER.search("".join(text.split()))
    )


def signing_literal(value: str) -> str:
    match = DATE_TOKEN.match(value)
    if match and signing_tail(value[match.end() :]):
        return match[0]
    return value


def narrative_signing(text: str) -> str | None:
    """Return a literal verb for navigation, never the preceding date."""
    match = re.search(
        r"[0-9０-９]{4}年[0-9０-９]{1,2}月[0-9０-９]{1,2}日?[,，]?(签[订署约])(?!日期|时间|地点)",
        "".join(text[:2048].split()),
    )
    return match[1] if match and match[1] in text else None


def date_warning(text: str) -> bool:
    """A navigation warning, never authority to populate or correct a value."""
    if len(text) > 2048:
        return False
    if narrative_signing(text):
        return True
    label = re.search(r"签[订署约](?:日期|时间)|(?:Signing |Signature |Contract )?Date\b", text)
    if not label:
        return False
    if other_date_label(text[: label.start()]):
        return True
    tail = text[label.end() :]
    if _QUALIFIER.search("".join(tail.split())):
        return True
    first = DATE_TOKEN.search(tail)
    return bool(first and DATE_TOKEN.search(tail, first.end()))
