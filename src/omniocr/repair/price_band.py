"""One review-only regional reading per eligible page with a grounded price cue."""

import re
from decimal import Decimal

from omniocr.extraction.cny import financial_amount
from omniocr.extraction.contract_price import (
    CAPITAL_END,
    GROSS_LABEL,
    GROSS_ROLES,
    GROSS_WITH_NOTE,
    historical_price,
    price_limit,
    tax_detail,
)
from omniocr.extraction.grounding import fold_brackets

LEGACY_VERSION = "contract-price-band-v2"
PRIOR_VERSION = "contract-price-band-v3"
VERSION = "contract-price-band-v4"
CUES = (
    *GROSS_ROLES,
    "合同含税",
    "价税合计",
    "人民币",
    "大写",
    "小写",
    "服务费",
    "报酬",
)
_DISCOUNT = re.compile(
    r"暂定|暂估|预计|估算|保证金|每期|首期|预付|罚款|尾款|"
    r"违约|分期|单价|折扣|不含税|美元|日元|[%％]"
)
_WORDS = re.compile(rf"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{{1,36}}{CAPITAL_END}")
_DIGITS = re.compile(
    r"[￥¥]\s*(?P<value>(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,3}|[0-9]{1,12})(?:[.．][0-9]{2})?)\s*(?:元整?)?\s*[）)]"
)


def price_cue(text: str) -> tuple[int, str] | None:
    if not text or len(text) > 512:
        return None
    compact = "".join(text.split())
    term = next((key for key in CUES if key in compact), None)
    if not term or price_limit(compact) or historical_price(compact):
        return None
    score = 4 * int("人民币" in compact) + 4 * int("大写" in compact) + 3 * int(term.startswith("合同"))
    score += 2 * int(bool(re.search(r"元|[￥¥]|[0-9][.．][0-9]{2}", compact)))
    score -= 5 * int(bool(_DISCOUNT.search(compact)))
    if term in GROSS_ROLES and "人民币" in compact and "大写" in compact:
        score += 5
    if not explicit_total_cue(text) and re.search(r"支付|分期|首付|付款|每月|每期", compact):
        score = max(3, score - 6) if score >= 3 else score
    return (score, term) if score >= 3 else None


def explicit_total_cue(text: str) -> bool:
    """A damaged amount can point to a payment heading. Prefer a literal price clause for review."""
    if not text or len(text) > 512:
        return False
    compact = "".join(fold_brackets(text).split())
    # A complete gross lead can be followed by net and tax detail. A payment or
    # conditional prefix cannot be discarded to make an alternate line eligible.
    from omniocr.extraction.contract_price import service_capitals

    return bool(_EXPLICIT_TOTAL.match(compact) or service_capitals(compact))


_EXPLICIT_TOTAL = re.compile(
    rf"(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?)?"
    rf"(?:{GROSS_WITH_NOTE}|本?(?:{'|'.join(GROSS_ROLES)}))(?:为[:：]?|[:：])人民币（?大写）?"
)


def _qualified(text: str, start: int, end: int) -> bool:
    # Line breaks and spaces are frequent inside role labels on scanned contracts.
    before = "".join(text[:start].split())[-96:]
    after = "".join(text[end:].split())[:24]
    return bool(
        historical_price(before + after[:10])
        or price_limit(before)
        or price_limit(after[:6])
        or _DISCOUNT.search(before)
        or re.match(
            r"[，,（(]*(?:万|亿|[/／％%]|至|到|不含税|(?:履约|投标)?保证金|预付|尾款|单价|每月|每期)", after
        )
    )


# Isolate the gross clause before a separately labelled net price. This is only
# a regional reading, never an extraction, and cannot resolve a conflicting role.
_GROSS_V2 = re.compile(
    rf"{GROSS_LABEL}\s*为\s*[:：]?\s*人民币\s*（大写）\s*[:：]?\s*_{{0,12}}\s*"
    rf"(?P<words>{_WORDS.pattern})\s*_{{0,12}}\s*（\s*(?:小写\s*[:：]?\s*)?"
    rf"{_DIGITS.pattern}\s*（含税）"
)


# In a complete, explicitly tax-inclusive clause, a printed 元 can
# independently supply the currency unit if the prefix glyph is missing.
_GROSS = re.compile(
    rf"{GROSS_WITH_NOTE}\s*为\s*[:：]?\s*人民币\s*（大写）\s*[:：]?\s*_{{0,12}}\s*"
    rf"(?P<words>{_WORDS.pattern})\s*_{{0,12}}\s*（\s*(?:小写\s*[:：]?\s*)?"
    r"(?P<symbol>[￥¥])?\s*(?P<value>(?:[0-9]{1,3}(?:[,，](?:[ \t]{0,4}\n[ \t]{0,4})?[0-9]{3}){1,3}"
    r"|[0-9]{1,12})(?:[.．][0-9]{2})?)"
    r"\s*(?(symbol)(?:元整?)?|元整?)\s*）\s*（含税）"
)


def gross_reading(lines: list[str], *, legacy: bool = False) -> dict[str, str] | None:
    if not lines or len(lines) > 32 or sum(map(len, lines)) > 4096:
        return None
    text = fold_brackets("\n".join(lines))
    found = list((_GROSS_V2 if legacy else _GROSS).finditer(text))
    if len(found) != 1:
        return None
    match = found[0]
    prefix = text[: match.start()].split("。")[-1].split("\n")[-1].strip()
    if prefix and not re.fullmatch(r"[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?", prefix):
        return None
    if _qualified(text, match.start(), match.end()):
        return None
    tail = "".join(text[match.end() :].split())
    if tail and not re.match(r"^(?:。|[，,](?:其中[，,]?不含税|[该本]合同价格包括))", tail):
        return None
    if re.search(r"合同(?:总价|金额|价款)|另计|实际以|暂定|另行支付", tail):
        return None
    if text[: match.start()].count("￥") + text[: match.start()].count("¥"):
        return None
    if re.search("[￥¥]", tail) and not re.match(r"^[，,]其中[，,]?不含税", tail):
        return None
    computed = financial_amount(match["words"])
    if computed is None:
        return None
    value = match["value"]
    # Keep the literal line break on the receipt. Never concatenate arbitrary
    # columns or complete a decimal from a neighbouring line.
    wrapped = "\n" in value
    if wrapped and (value.count("\n") != 1 or not match["symbol"] or not re.search(r"[.．][0-9]{2}$", value)):
        return None
    number = "".join(value.split()).replace("，", "").replace(",", "").replace("．", ".")
    detail = tax_detail(text[match.end() :], number)
    return {
        **(detail or {}),
        "words": match["words"],
        "digits": value,
        **({"digit_layout": "wrapped"} if wrapped else {}),
        "computed": computed,
        "status": "match" if Decimal(number) == Decimal(computed) else "mismatch",
        "role": "gross",
    }


def paired_reading(lines: list[str]) -> dict[str, str] | None:
    """Only show two literal excerpts. Do not infer a field role from arithmetic."""
    if not lines or len(lines) > 32 or sum(map(len, lines)) > 4096:
        return None
    text = "\n".join(lines)
    if text.count("￥") + text.count("¥") != 1:
        return None
    words = list(_WORDS.finditer(text))
    digits = _DIGITS.search(text)
    if len(words) != 1 or not digits:
        return None
    word = words[0]
    if not re.fullmatch(r"\s*[，,]?\s*[（(]\s*(?:小写\s*[:：]?\s*)?", text[word.end() : digits.start()]):
        return None
    prefix = text[max(0, word.start() - 80) : word.start()]
    if _qualified(text, word.start(), digits.end()) or not re.search(
        r"人民币\s*(?:[（(]?大写[）)]?[:：]?)?\s*$", prefix
    ):
        return None
    computed = financial_amount(word[0])
    if computed is None:
        return None
    raw = digits["value"]
    number = raw.replace("，", "").replace(",", "").replace("．", ".")
    return {
        "words": word[0],
        "digits": raw,
        "computed": computed,
        "status": "match" if Decimal(number) == Decimal(computed) else "mismatch",
    }


def reading_digest(lines: list[str], *, legacy: bool = False, previous: bool = False) -> str:
    import hashlib
    import json

    version = LEGACY_VERSION if legacy else PRIOR_VERSION if previous else VERSION
    return hashlib.sha256(json.dumps([version, lines]).encode()).hexdigest()


def _numeric_lead(lines: list[str]) -> dict[str, str] | None:
    """A numeric-only reading is a lead for page navigation, never a checked pair."""
    if pair := paired_reading(lines):
        return pair
    if not lines or len(lines) > 32 or sum(map(len, lines)) > 4096:
        return None
    text = "\n".join(lines)
    if text.count("￥") + text.count("¥") != 1:
        return None
    digits = _DIGITS.search(text)
    if not digits or not re.search(r"[（(]\s*(?:小写\s*[:：]?\s*)?$", text[: digits.start()]):
        return None
    # Show only a complete literal decimal. Never infer missing uppercase characters.
    prefix = text[max(0, digits.start() - 96) : digits.start()]
    if not re.search(r"人民币\s*[（(]?大写", prefix) or not re.search(r"[.．][0-9]{2}$", digits["value"]):
        return None
    if _qualified(text, digits.start(), digits.end()):
        return None
    return {"digits": digits["value"], "status": "unpaired"}


def regional_reading(lines: list[str], *, legacy: bool = False) -> dict[str, str] | None:
    """Offer the input image alone if context suggests a price but the role is uncertain."""
    if not lines or len(lines) > 32 or sum(map(len, lines)) > 4096:
        return None
    if gross := gross_reading(lines, legacy=legacy):
        return gross
    compact = "".join("".join(lines).split())
    # Do not let the generic pair matcher restore a rejected gross price.
    if (
        not (_GROSS_V2 if legacy else _GROSS).search(fold_brackets("\n".join(lines)))
        and not re.search(r"实际以|另计|暂定|另行支付|暂估|估算", compact)
        and (result := _numeric_lead(lines))
    ):
        return result
    if (
        "人民币" in compact
        and "大写" in compact
        and re.search(r"[（(][￥¥][0-9]", compact)
        and re.search(r"[0-9][.．][0-9]{2}", compact)
    ):
        return {"status": "region_only"}
    # The symbol and figures can disappear under stamps or a handwritten fill.
    # Keep only a navigation target. Never derive digits from words or a tax line.
    if (
        "人民币" in compact
        and "大写" in compact
        and any(term in compact for term in (*GROSS_ROLES, "总额", "总金额", "总价"))
        and re.search(r"含税|税额|税率|价税合计", compact)
    ):
        return {"status": "region_only"}
    return None
