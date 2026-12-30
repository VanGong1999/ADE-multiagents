"""Review-only comparison of grouped amounts across adjacent lines."""

import re

# Only a review comparison. Never turn either fragment or their concatenation into a field.
_SPLIT_HEAD = re.compile(r"[（(](?P<part>[¥￥][0-9]{1,3}[,，][0-9]{0,2})$")
_EARLY_HEAD = re.compile(r"[（(](?P<part>[¥￥][0-9]{1,2})$")
_EARLY_END = re.compile(
    r"(?P<part>[0-9]{1,2}[,，][0-9]{3}[.．][0-9]{2})(?:元)?[）)][（(]含税[）)]"
    r"(?:[。.]?$|(?:[。；;]其中[，,]?|[，,](?:其中[，,]?)?)不含税(?:价|金额|人民币)|[，,][本该]合同价格包括)"
)
_SPLIT_END = re.compile(
    r"(?P<part>[0-9]{1,3}[.．][0-9]{2})(?:元)?[）)][（(]含税[）)]"
    r"(?:[。.]?$|(?:[。；;]其中[，,]?|[，,](?:其中[，,]?)?)不含税(?:价|金额|人民币))"
)


def split_comparison(first: str, second: str) -> dict[str, str] | None:
    """Check a single grouped CNY amount against its separately printed uppercase form."""
    from decimal import Decimal

    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import tax_detail, written_first_pair
    from omniocr.extraction.grounding import fold_brackets

    if len(first) + len(second) > 512 or not first or not second:
        return None
    a, b = first.rstrip(), second.lstrip()
    head, tail = _SPLIT_HEAD.search(a), _SPLIT_END.match(b)
    if not head and not tail:
        # Only a strict thousands group can justify an earlier line break.
        # The intact gross clause below must also contain both exact fragments.
        head, tail = _EARLY_HEAD.search(a), _EARLY_END.match(b)
    if not head or not tail:
        return None
    # Only the gross declaration is considered. Never consume following tax amounts.
    stop = b.index("税", tail.end("part")) + 2
    clause = fold_brackets(a + b[:stop])
    pair = written_first_pair(clause)
    if not pair or pair[0] != head.start("part") or pair[1] < len(a) + tail.end("part"):
        return None
    words = a[pair[2] : pair[3]]
    value = financial_amount(words)
    if not value:
        return None
    prefix, suffix = head["part"], tail["part"]
    number = Decimal((prefix[1:] + suffix).replace("，", "").replace(",", "").replace("．", "."))
    breakdown = tax_detail(b[stop:], str(number))
    return {
        **(breakdown or {}),
        "head": prefix,
        "tail": suffix,
        "words": words,
        "computed": value,
        "status": "match" if number == Decimal(value) else "mismatch",
    }


_DAMAGED_HEAD = re.compile(r"[（(](?P<part>[￥¥][0-9]{1,3}[.．](?P<group>[0-9]{0,2}))$")
_DAMAGED_END = re.compile(
    r"(?P<part>[0-9]{1,3}[.．][0-9]{2})元?[）)][（(]含税[）)]"
    r"(?:[。.]?$|[，,](?:(?:其中[，,]?)?不含税(?:价|金额|人民币)|[本该]合同价格包括))"
)


def damaged_group(first: str, second: str) -> dict[str, str] | None:
    """Expose two ambiguous fragments next to an intact capital amount, never repair the separator."""
    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import GROSS_WITH_NOTE
    from omniocr.extraction.grounding import fold_brackets

    if len(first) + len(second) > 512:
        return None
    a, b = first.rstrip(), second.lstrip()
    left, right = _DAMAGED_HEAD.search(a), _DAMAGED_END.match(b)
    if not left or not right or len(left["group"]) + len(right["part"][:-3]) != 3:
        return None
    header = re.fullmatch(
        rf"\s*(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?\s*)?{GROSS_WITH_NOTE}"
        r"\s*为\s*[:：]?\s*人民币\s*（大写）\s*[:：]?\s*(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]{2,40})\s*",
        fold_brackets(a[: left.start()]),
    )
    if not header or not (computed := financial_amount(header["words"])):
        return None
    return {
        "status": "ambiguous",
        "words": header["words"],
        "computed": computed,
        "head": left["part"],
        "tail": right["part"],
    }


def wrapped_rows(first: str, second: str) -> dict[str, str] | None:
    """Review two aligned rows. Keep their boundary and any ambiguous punctuation."""
    from decimal import Decimal

    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import CAPITAL_END, GROSS_WITH_NOTE, written_first_pair
    from omniocr.extraction.grounding import fold_brackets

    if len(first) + len(second) > 512:
        return None
    a, b = first.rstrip(), second.lstrip()
    head = re.fullmatch(
        rf"\s*(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?\s*)?{GROSS_WITH_NOTE}"
        rf"为[:：]?人民币（大写）[:：]?(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿][一-鿿]{{1,35}}{CAPITAL_END})"
        r"（[￥¥](?P<left>[1-9][0-9]{0,5})",
        fold_brackets(a),
    )
    if not head or re.search("支付|税|折扣|价格|合同|单价|预付|另|期|暂|美元|港币|违约", head["words"]):
        return None
    tail = re.fullmatch(
        r"(?P<right>[0-9]{2,11}(?:[.．][0-9]{2})?|[0-9]{1,2}[.．][0-9]{3}[.．][0-9]{2})元?）（含税）"
        r"(?:[。.]?|[，,][本该]合同价格包括(?P<note>[一-鿿，、。]{1,80}))",
        fold_brackets(b),
    )
    if not tail or re.search(
        "另|期|付|税|单价|扣|暂|估|保证金|预|美元|港币|违约|合同|金额|价款", tail["note"] or ""
    ):
        return None
    left, right = head["left"], tail["right"]
    words = a[slice(*head.span("words"))]
    amount = financial_amount(words)
    result = {"digits": left + "\n" + right, "digit_layout": "wrapped"}
    if len(re.findall("[.．]", right)) == 2:
        if len(left) + len(re.split("[.．]", right)[0]) > 3:
            return None
        if not amount:
            return {**result, "status": "unclear_digits"}
        return {**result, "status": "ambiguous", "words": words, "computed": amount}
    if right.isdecimal() and not words.endswith(("元整", "元正", "圆整", "圆正")):
        return None
    if not amount or not 5 <= len(left) + len(re.split("[.．]", right)[0]) <= 12:
        return None
    clause = fold_brackets(a + b[: b.index("税") + 2])
    pair = written_first_pair(clause)
    if (
        not pair
        or pair[0] != head.start("left") - 1
        or pair[1] < len(a) + len(right)
        or pair[2:] != head.span("words")
    ):
        return None
    return {
        **result,
        "role": "gross",
        "status": "match" if Decimal(left + right.replace("．", ".")) == Decimal(amount) else "mismatch",
        "words": words,
        "computed": amount,
    }


def grouped_whole_hint(first: str, second: str) -> dict[str, str] | None:
    """Compare wrapped whole yuan on the page only. Never issue a selectable pair."""
    from decimal import Decimal

    from omniocr.extraction.cny import financial_amount
    from omniocr.extraction.contract_price import _CLAUSE
    from omniocr.extraction.grounding import fold_brackets

    if len(first) + len(second) > 512:
        return None
    left, right = first.rstrip(), second.lstrip()
    if not re.match(r"[0-9]", right) or not re.search(r"[0-9,，]$", left):
        return None
    match = _CLAUSE.fullmatch(fold_brackets(left + right))
    if not match or not match["next_net"] or not match["words"].endswith(("元整", "圆整", "元正", "圆正")):
        return None
    start, stop = match.span("digits")
    original = (left + right)[start:stop].removesuffix("元")
    if not start + 1 < len(left) < start + len(original) or not re.fullmatch(
        r"[￥¥][1-9][0-9]{0,2}(?:[,，][0-9]{3}){1,3}", original
    ):
        return None
    words = left[slice(*match.span("words"))]
    if not (computed := financial_amount(words)):
        return None
    amount = Decimal(original[1:].replace(",", "").replace("，", ""))
    return {
        "head": left[start:],
        "tail": right[: start + len(original) - len(left)],
        "words": words,
        "computed": computed,
        "status": "match" if amount == Decimal(computed) else "mismatch",
    }
