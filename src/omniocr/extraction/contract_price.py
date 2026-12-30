"""Bounded purchase-price syntax. Keep raw offsets and never infer a tax-inclusive price."""

import re
from dataclasses import dataclass
from decimal import Decimal

from omniocr.extraction.normalize import nfkc

# Only recognized metadata may follow an explicit total. A second price or a
# qualification such as 不含税 must not disappear behind an unrestricted suffix.
_NUMBER = r"(?:[0-9０-９]{1,3}(?:[,，][0-9０-９]{3}){1,4}|[0-9０-９]{1,15})(?:[.．][0-9０-９]{1,2})?"
_PRICE = rf"(?:人民币|[￥¥])?\s*{_NUMBER}\s*元整?"
_TAX = rf"(?:税额|增值税(?:税?额)?)[:：为]?{_PRICE}"
_RATE = r"(?:增值税)?税率[:：为]?[0-9０-９]{1,2}(?:[.．][0-9０-９]{1,2})?[%％]"
_NET = rf"不含税(?:价[格款]?|金额)[:：为]?{_PRICE}"
_SEPARATOR = r"[,，;；]"
_PARTS = (
    rf"(?:其中{_SEPARATOR}?)?(?:含税{_SEPARATOR})?(?:{_NET}{_SEPARATOR})?"
    rf"(?:{_TAX}(?:{_SEPARATOR}{_RATE})?|{_RATE}(?:{_SEPARATOR}(?:其中)?{_TAX})?)"
)
_BREAKDOWN = re.compile(rf"(?:（含税）)?(?:{_SEPARATOR}{_PARTS}|（{_PARTS}）)[。.]?")
_LEADING = re.compile(rf"(?P<price>{_PRICE})")
_MODIFIER = re.compile(
    r"(?:单价|首期|尾款|每期|第[一二三四五六七八九十]+期|预付|分期|支付|税率|税额|税款|税前|不含税|定金|保证金|违约|暂定|暂估|约|[%％]|[0-9０-９])"
)
_BAD_TAIL = re.compile(r"(?:元整?)?(?:万|亿|[%％]|至|到|[-—~～]|[（(]?不含税|[,，;；]不含税)")


_LIMIT = re.compile(
    r"限额|上限|下限|限价|封顶|预算|不(?:得|应|能)?超(?:过|出)|不(?:得|应)?(?:高|低)于|至多|至少|"
    r"最[高低](?:合同|含税|金额|总价|价款|费用|报酬|支付|结算|为|人民币|[￥¥:：0-9０-９]|$)"
)


# Scope historical terms to price language. 原材料采购合同 and a separate
# sentence about an earlier agreement must not poison a current amount.
_HISTORICAL = re.compile(
    r"(?:(?:变更|调整|修改|修订|更新|签订|签署|补充|更正)前|原约定|原有?|原始|上次|此前|前次|历史|旧|"
    r"original|previous|prior)(?:的|本|约定|采购|技术|服务|销售|框架|协议|合同|补充|书|contract|agreement){0,8}"
    r"(?:总?金额|总价|价款|价格|含税|报酬|费用|价税合计|totalamount|amount)"
    r"|(?:变更|调整|修改|修订|更正)前|[(【](?:原|原价|原合同|旧价|原金额|原协议|调整前|变更前)[)】]"
)
_CHANGED = re.compile(r"(?:变更|调整|修订|修改|更正)后(?:的)?本?")


def historical_price(text: str) -> bool:
    return bool(_HISTORICAL.search("".join(nfkc(text).lower().split())))


def changed_price_label(prefix: str) -> bool:
    return bool(_CHANGED.fullmatch(prefix))


def price_limit(text: str) -> bool:
    """A ceiling, floor or budget is not evidence of an agreed total."""
    return bool(_LIMIT.search("".join(text.split())))


def before_tax_clause(value: str) -> str | None:
    if len(value) > 512:
        return None
    match = _LEADING.match(value)
    if not match:
        return None
    suffix = value[match.end() :]
    # Spaces between amount tokens are fine, but joining digits can fabricate a valid sum.
    if re.search(r"[0-9０-９.,，．]\s+[0-9０-９.,，．]", suffix):
        return None
    tail = "".join(suffix.split())
    return value[: match.end()] if _BREAKDOWN.fullmatch(tail) else None


_FACTOR = r"(?:[×*÷/]|乘以?|除以|[xX](?=[0-9一-鿿]))"
_FORMULA = re.compile(
    rf"(?:单价|费率|服务费|数量|金额|[0-9]元?){_FACTOR}|"
    rf"{_FACTOR}(?:费率|单价|实际|数量|人数|天数)|服务费.{{0,8}}费率|按(?:实际|实结算|单价|费率)"
)


def pricing_formula(value: str) -> bool:
    """Review hint only. Never compute an amount from an unparsed clause."""
    return bool(_FORMULA.search("".join(nfkc(value[:512]).split())))


def clipped_factor(text: str, start: int, end: int) -> bool:
    """A cropped operand does not establish a gross price, even in a total column."""
    left = "".join(nfkc(text[max(0, start - 64) : start]).split())
    right = "".join(nfkc(text[end : end + 64]).split())
    return bool(
        re.match(rf"^(?:元整?)?(?:[)）])?(?:{_FACTOR}|%)", right)
        or re.search(r"(?:[×*÷/]|乘以?|除以|[0-9元][xX]|费率[:为]?)(?:[(]?[¥]?|人民币)$", left)
    )


def qualified_price(before: str, after: str) -> bool:
    """Detect clipped qualifiers on a proposal using the original label-to-value context."""
    left = "".join(before.split())
    right = "".join(after.split())
    if historical_price(left) or historical_price(right.removeprefix("元").removeprefix("整")[:10]):
        return True
    if _MODIFIER.search(left) or price_limit(left) or price_limit(right.removeprefix("元").lstrip("（(")[:4]):
        return True
    return bool(_BAD_TAIL.match(right))


def tax_mismatch(value: str, digits: str) -> bool:
    """Use explicit net and tax amounts only to veto inconsistent printed figures."""
    price = before_tax_clause(value)
    if not price:
        return False
    tail = "".join(value[len(price) :].split())
    parts = re.findall(rf"({_NUMBER})元", tail)
    return len(parts) == 2 and sum(Decimal(nfkc(x).replace(",", "")) for x in parts) != Decimal(digits)


# These role cues are valid only inside a complete printed amount pair.
# In isolation, "合同价格" can refer to a heading or a payment calculation.
CLAUSE_ROLES = ("合同价格", "技术服务报酬总额", "技术咨询报酬总额", "技术服务费总额")
# Normal total labels also occur without an uppercase pair. Keep them out of
# CLAUSE_ROLES, which prevents generic single-price extraction for service headings.
TOTAL_LABELS = (
    "合同含税总金额",
    "合同含税总价",
    "合同价税合计",
    "合同总金额",
    "合同总价",
    "合同价款",
    "合同金额",
)
_FORM_LABELS = (
    "合同含税总额",
    "合同费用总额",
    "合同总额",
    "协议总金额",
    "协议含税总额",
    "协议总价",
    "协议总额",
    "协议含税总价",
    "协议含税总金额",
)
AGREEMENT_FEE = "协议费用总额"
GROSS_ROLES = (*CLAUSE_ROLES, *TOTAL_LABELS, *_FORM_LABELS, AGREEMENT_FEE)
GROSS_LABEL = rf"(?:本?(?:{'|'.join((CLAUSE_ROLES[0], *TOTAL_LABELS))})|{'|'.join(CLAUSE_ROLES[1:])})"
# Only explicit descriptions of the contract-wide service fee are permitted.
# "服务费单价", "服务费首期" and "服务费（预估）" have a different scope.
SERVICE_NOTE = r"（(?:技术)?(?:服务|咨询)(?:费用|费|报酬)(?:总额)?）"
GROSS_WITH_NOTE = rf"{GROSS_LABEL}(?:{SERVICE_NOTE})?"
WORDS_ONLY = "CNY_WORDS_ONLY"
_WORDS_ONLY = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"本?(?P<role>{'|'.join((*TOTAL_LABELS, CLAUSE_ROLES[0]))})"
    r"\s*+(?P<tax>（含税）)?\s*+(?:为\s*+[:：]?|[:：])?\s*+"
    r"(?:人民币\s*+（大写）\s*+[:：]?|（大写）\s*+[:：]?\s*+人民币)\s*+"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]{3,40})"
    r"\s*+(?P<end>（含税）)?\s*+。?\s*+"
)


SERVICE_SCOPE = "CNY_SERVICE_SCOPE"
# A prefixed tax label may be followed by a service description. The text of
# that description never supplies a digit or expands the invoice grammar.
_SERVICE_CAPITALS = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    r"本?含税合同价格（(?P<note>[一-鿿]{0,8})服务费(?:用)?）"
    r"\s*+为\s*+人民币（大写）[:：]?\s*+(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]{3,40})\s*+。?\s*+"
)
_SERVICE_RISK = re.compile(
    r"不|未|非|除|限|分|期|每|单|暂|估|预|调|返|减|折|付|另|加|补|差|扣|罚|赔|定金|保证|违约|"
    r"税|货币|价格|金额|款|费|元|结算|部分|原合同|上次|仅|起|参考|计划|约定|拟|可选|"
    r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿一二三四五六七八九十百千]"
)


def service_capitals(text: str) -> tuple[int, int] | None:
    """Locate an intact financial spelling only on an explicitly tax-inclusive service total."""
    from omniocr.extraction.cny import financial_amount

    if len(text) > 512 or not (match := _SERVICE_CAPITALS.fullmatch(text)):
        return None
    if _SERVICE_RISK.search(match["note"]) or not financial_amount(match["words"]):
        return None
    return match.span("words")


def standalone_capitals(text: str) -> tuple[str, int, int] | None:
    """A complete, explicitly tax-inclusive total with no lower-case figures."""
    from omniocr.extraction.cny import financial_amount

    if "含税合同价格" in text and (span := service_capitals(text)):
        return "合同价格", *span
    if len(text) > 512 or "大写" not in text or not (match := _WORDS_ONLY.fullmatch(text)):
        return None
    if not (
        match["tax"] or match["end"] or match["role"] in {"合同含税总价", "合同含税总金额", "合同价税合计"}
    ):
        return None
    if not financial_amount(match["words"]):
        return None
    return match["role"], *match.span("words")


_TAX_PAIR = (
    rf"{_SEPARATOR}\s*+其中{_SEPARATOR}?\s*+不含税(?:价[格款]?|金额)[:：为]?\s*+"
    rf"(?:人民币|[￥¥])?\s*+(?P<net>{_NUMBER})\s*+元整?\s*+{_SEPARATOR}\s*+"
    rf"(?:税额|增值税(?:税?额)?)[:：为]?\s*+(?:人民币|[￥¥])?\s*+"
    rf"(?P<tax>{_NUMBER})\s*+元整?"
)
_TAX_DETAIL = re.compile(rf"\s*+{_TAX_PAIR}\s*+[。]?\s*+")


def tax_detail(tail: str, digits: str) -> dict[str, str] | None:
    """Compare complete CNY components only. Never reconstruct a missing price."""
    if len(tail) > 512 or not (pair := _TAX_DETAIL.fullmatch(tail)):
        return None
    net, tax = (Decimal(nfkc(pair[key]).replace(",", "")) for key in ("net", "tax"))
    total = net + tax
    return {
        "net": pair["net"],
        "tax": pair["tax"],
        "tax_sum": format(total, ".2f"),
        "tax_status": "match" if total == Decimal(nfkc(digits).replace(",", "")) else "mismatch",
    }


@dataclass(frozen=True)
class PrintedTotal:
    role: str
    digits: tuple[int, int]
    stencil: bool
    continues: bool
    breakdown: str | None
    number: str


_PRINTED = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?本?"
    rf"(?P<role>{'|'.join((*TOTAL_LABELS, *_FORM_LABELS))})\s*+"
    r"(?P<tax_label>（含税）)?\s*+(?:为\s*+[:：]?|[:：])\s*+"
    rf"(?P<price>(?:人民币|[￥¥])?\s*+(?P<blank>[_＿]{{0,12}})\s*+(?P<figures>(?P<number>{_NUMBER})\s*+元整?))"
    r"\s*+(?P<inclusive>（含税）)?\s*+"
    rf"(?:(?P<breakdown>{_TAX_PAIR})?[。.]?|(?P<more>[，,]))\s*+"
)


def printed_total(text: str) -> PrintedTotal | None:
    """Only complete gross declarations. A dangling comma requires the next line."""
    if len(text) > 512 or not (m := _PRINTED.fullmatch(text)):
        return None
    if not (m["tax_label"] or m["inclusive"] or "含税" in m["role"] or m["breakdown"]):
        return None
    return PrintedTotal(
        m["role"],
        m.span("figures" if m["blank"] else "price"),
        bool(m["blank"]),
        bool(m["more"]),
        m["breakdown"],
        m["number"],
    )


# An arithmetic match can belong to a prior agreement or a forecast. Never
# discard a printed qualifier merely because the other OCR lost that token.
_PRICE_SCOPE = r"(?:原有?|旧|上期|前次|上一份|调整前|变更前|参考|预计|暂估|暂定|拟定|不超过)"
_QUALIFIED_TOTAL = re.compile(
    rf"^(?:[0-9]{{1,2}}(?:[.．][0-9]{{1,2}}){{1,3}}[、.]?)?(?P<scope>{_PRICE_SCOPE})(?=本?(?:合同|协议))"
)
_BEFORE_TOTAL = re.compile(rf"{_PRICE_SCOPE}本?$")


def qualified_total_prefix(prefix: str) -> bool:
    return bool(_BEFORE_TOTAL.search(prefix))


def restored_price_scope(full: str, short: str) -> bool:
    """Ordering only. Require the exact same declaration except the scope."""
    if max(len(full), len(short)) > 512:
        return False
    form = printed_total(short)
    if not form or form.continues:
        return False
    left, right = "".join(full.split()), "".join(short.split())
    marker = _QUALIFIED_TOTAL.match(left)
    if marker:
        return left[: marker.start("scope")] + left[marker.end("scope") :] == right
    # 不 may only be missing in the printed gross/net qualifier, not
    # somewhere in the tax breakdown or another clause.
    return "（不含税）" in left and left.replace("（不含税）", "（含税）", 1) == right


# A fresh sentence about the net amount can begin on the same physical
# line as a complete gross pair. The net amount often continues on the next
# line. Do not consume its figures or infer the tax from this partial clause.
_NET_DIGIT = r"[零壹贰叁肆伍陆柒捌玖]"
_NET_WORDS = r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]"
_NEXT_NET = (
    r"(?:[。；;]\s*+其中[，,]?|[，,]\s*+(?:其中[，,]?)?)\s*+不含税(?:价[款格]?|金额|(?=人民币))[:：为]?\s*+"
    # A ruled blank belongs to the following net clause only. Require an actual
    # financial digit after it so a blank template cannot confirm the total.
    rf"(?:人民币\s*+(?:（大写）\s*+[:：]?\s*+|[_＿]{{0,12}}\s*+(?={_NET_DIGIT}))|(?={_NET_DIGIT}))"
    # A single lower-case or traditional numeral at the end of a line can
    # belong to a truncated net spelling. It never enters the gross evidence.
    rf"(?:{_NET_WORDS}{{0,40}}|{_NET_DIGIT}{_NET_WORDS}{{1,37}}[〇一二三四五六七八九十百千万两貳參陸萬億圓])\s*+"
)

# Include the optional terminator on whole jiao. financial_amount still verifies
# the complete spelling before any amount can be used.
CAPITAL_END = r"[元圆](?:整|正|[壹贰叁肆伍陆柒捌玖]角[整正]|[零壹贰叁肆伍陆柒捌玖角分]{2,4})"

_CLAUSE = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"(?P<lead>{GROSS_LABEL})(?:{SERVICE_NOTE})?\s*+为\s*+[:：]?\s*+"
    r"人民币\s*+（大写）\s*+[:：]?\s*+[_＿]{0,12}\s*+"
    rf"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿\s]{{1,72}}{CAPITAL_END})"
    r"\s*+[_＿]{0,12}\s*+[，,]?\s*+（\s*+(?:小写\s*+[:：]?\s*+)?"
    rf"(?P<digits>(?:[￥¥]\s*+)?{_NUMBER}(?:\s*+元整?)?)\s*+）\s*+（含税）\s*+"
    rf"(?:(?P<breakdown>{_TAX_PAIR})?[。]?|(?P<next_net>{_NEXT_NET}))\s*+"
)


# A printed 元 amount may precede its capitalized spelling. Require a complete
# labelled contract clause and a closed pair, even when OCR lost the colon.
_FIGURES_FIRST = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"(?P<role>{GROSS_LABEL})(?:{SERVICE_NOTE})?\s*+(?P<inclusive>（含税）)?\s*+"
    r"(?:为\s*+[:：]?|[:：])\s*+"
    rf"(?P<digits>{_PRICE})\s*+（\s*+(?:人民币\s*+)?大写\s*+[:：]?\s*+"
    r"(?P<words>[^（）\r\n]{1,100}?)\s*+）\s*+(?P<gross_suffix>（含税）)?\s*+"
    rf"(?P<breakdown>{_TAX_PAIR})?[。.]?\s*+"
)


# A printed separator and explicit capital label put both literals in one
# clause. Only accept total roles with an explicit tax-inclusive scope.
_SEPARATED_TOTAL = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"本?(?P<role>{'|'.join(TOTAL_LABELS)})\s*+(?P<inclusive>（含税）)?\s*+"
    r"(?:为\s*+[:：]?|[:：])\s*+"
    rf"(?P<digits>{_PRICE})\s*+{_SEPARATOR}\s*+"
    r"(?:人民币\s*+)?(?:（大写）|大写金额|大写)\s*+[:：]\s*+(?:人民币\s*+)?"
    r"(?P<words>[一-鿿]{1,36}[元圆](?:整|正|[一-鿿]角[整正]|[一-鿿]角[一-鿿]分|[一-鿿]角|零?[一-鿿]分))"
    r"\s*+(?P<gross_suffix>（含税）)?\s*+[。.]?\s*+"
)


def figures_first_pair(text: str) -> tuple[int, int, int, int] | None:
    """Offsets in bracket-folded text. Service headings alone have ambiguous scope."""
    if len(text) > 512:
        return None
    if not (m := _FIGURES_FIRST.fullmatch(text)):
        m = _SEPARATED_TOTAL.fullmatch(text)
        if (
            not m
            or not (
                m["inclusive"]
                or m["gross_suffix"]
                or m["role"] in {"合同含税总价", "合同含税总金额", "合同价税合计"}
            )
            or not re.search(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]", m["words"])
            or re.search(
                r"付|税|价|款|金额|合同|暂|保证金|美元|日元|港币|欧元|折扣|元.+元|圆.+圆", m["words"]
            )
        ):
            return None
    if m["role"].removeprefix("本") in CLAUSE_ROLES and not (m["inclusive"] or m["gross_suffix"]):
        return None
    return *m.span("digits"), *m.span("words")


_RULED_FIGURE = re.compile(
    r"[￥¥]\s*+[_＿]{1,12}\s*+(?P<number>(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,3}|[0-9]{1,12})[.．][0-9]{2})"
    r"\s*+[_＿]{0,12}\s*+(?:元整?)?\s*+）\s*+（含税）"
)


def ruled_gross(text: str) -> tuple[re.Match[str], tuple[int, int]] | None:
    """A printed blank after the currency sign can separate it from intact digits.

    Validate the full original clause with only exterior rules masked at
    equal width. Return the literal numeric span, never the masked string.
    """
    if len(text) > 512 or "大写" not in text or not ("_" in text or "＿" in text):
        return None
    hit = _RULED_FIGURE.search(text)
    if not hit:
        return None
    masked = text[: hit.start()] + hit[0].replace("_", " ").replace("＿", " ") + text[hit.end() :]
    clause = _CLAUSE.fullmatch(masked)
    if not clause or clause.start("digits") != hit.start() or clause.end("digits") < hit.end("number"):
        return None
    return clause, hit.span("number")


def separate_net_clause(text: str) -> bool:
    if len(text) > 512:
        return False
    m = _CLAUSE.fullmatch(text)
    if not m and (ruled := ruled_gross(text)):
        m = ruled[0]
    return bool(m and m["next_net"])


def gross_tax_mismatch(text: str, normalized: str) -> bool:
    """A printed breakdown can disprove the gross amount, never substitute for it."""
    if len(text) > 512:
        return False
    match = _CLAUSE.fullmatch(text) or _FIGURES_FIRST.fullmatch(text)
    if not match and (ruled := ruled_gross(text)):
        match = ruled[0]
    if not match or not match["net"]:
        return False
    detail = tax_detail(match["breakdown"], normalized)
    return bool(detail and detail["tax_status"] == "mismatch")


# Apply to bracket-folded text only. All offsets remain in the original line.
_WRITTEN_FIRST = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?本?合同(?:含税总金额|含税总价|价税合计|总金额|金额|总价|价款)(?:（含税）)?"
    r"\s*+[:：为]?\s*+(?:人民币\s*+(?:(?:（大写）|大写)\s*+[:：]?\s*+)?|(?:（大写）|大写)\s*+[:：]?\s*+)"
    r"(?P<words>(?:人民币)?[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正\s]{2,100}?)"
    r"\s*+(?:(?<=整)元)?(?:[;；]\s*+(?=[￥¥])|[,，;；]?\s*+(?:(?P<bracket>（)\s*+(?:小写\s*+[:：]?\s*+)?|(?:（小写）|小写)\s*+[:：]?\s*+))"
    rf"(?P<digits>(?:人民币|[￥¥])?\s*+{_NUMBER}(?:\s*+元整?)?)"
    r"\s*+(?(bracket)）)\s*+(?:（含税）)?\s*+[。]?\s*+"
)


# Recover the two *printed spans* even when a capital glyph is damaged.
# Requiring both labels and the final tax marker avoids guessing the end of
# an unlabelled price. financial_amount must independently validate the text.
_LABELLED_PAIR = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"本?(?:{'|'.join(TOTAL_LABELS)})(?:（含税）)?\s*+(?:为\s*+[:：]?|[:：])\s*+"
    r"人民币\s*+（大写）\s*+[:：]?\s*+"
    rf"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿参什抽喜拥揽融]{{1,36}}{CAPITAL_END})"
    rf"\s*+{_SEPARATOR}\s*+（小写）\s*+[:：]?\s*+(?P<digits>{_PRICE})\s*+（含税）\s*+[。.]?\s*+"
)


def written_first_pair(text: str) -> tuple[int, int, int, int] | None:
    """A single printed contract total, with uppercase CNY before its numeric representation."""
    if len(text) > 512:
        return None
    if clause := _CLAUSE.fullmatch(text):
        if not re.search(r"[￥¥元]", clause["digits"]):
            return None
        return *clause.span("digits"), *clause.span("words")
    if ruled := ruled_gross(text):
        return *ruled[1], *ruled[0].span("words")
    if not (match := _WRITTEN_FIRST.fullmatch(text)):
        labelled = _LABELLED_PAIR.fullmatch(text)
        if not labelled:
            return None
        return *labelled.span("digits"), *labelled.span("words")
    if not re.search("[元圆]", match["words"]):
        return None
    if match["bracket"] and not re.search(r"小写|[￥¥元]|人民币", text[match.start("bracket") :]):
        return None
    start, end = match.span("digits")
    return start + len(match["digits"]) - len(match["digits"].lstrip()), end, *match.span("words")


# A closed gross declaration can be followed by an explanation of covered costs.
# Keep this grammar separate from the review path for broken digit strings.
_COST_SCOPE = re.compile(r"[，,]\s*+[本该]合同价格包括(?P<note>[一-鿿、，,]{1,80})[。]?\s*+\Z")
_COST_RISK = re.compile(
    r"另|不含|不包|未含|未包|除外|扣|减免|折|税|付|分期|保证金|定金|尾款|单价|每|暂|估|"
    r"人民币|[￥¥$€£]|美元|港币|欧元|日元|英镑|违约|以实际|实际以|结算|调整|附加|浮动|追加|不计|不在|可变|变更|超出|补差|补价|"
    r"总价|价款|金额|上限|下限|价格|[壹贰叁肆伍陆柒捌玖拾佰仟]|[0-9０-９]|[%％]"
)


def included_cost_pair(text: str) -> tuple[int, int, int, int] | None:
    """Return only two intact printed spans. Never use the following cost list as a value."""
    if len(text) > 512 or "合同价格包括" not in text:
        return None
    tail = _COST_SCOPE.search(text)
    if not tail or _COST_RISK.search(tail["note"]) or not re.search("[一-鿿]", tail["note"]):
        return None
    clause = _CLAUSE.fullmatch(text, 0, tail.start())
    if (
        not clause
        or clause["next_net"]
        or clause["breakdown"]
        or not text[: tail.start()].rstrip().endswith("（含税）")
        or not re.fullmatch(
            r"[￥¥](?:[1-9][0-9]{0,2}(?:[,，][0-9]{3}){1,3}|[1-9][0-9]{0,11})[.．][0-9]{2}元?",
            clause["digits"],
        )
    ):
        return None
    return *clause.span("digits"), *clause.span("words")


def cost_scope_unclear(text: str, following: str | None) -> bool:
    """An unfinished list must not silently drop a later qualification or competing price."""
    if text.rstrip().endswith("。"):
        return False
    if not following or not following.strip():
        # A complete printed list of included services can end without a full stop.
        return not bool(
            re.search(r"[，,]该合同价格包括但不限于乙方提供的?(?:咨询服务|技术服务|服务)$", text.rstrip())
        )
    if len(following) > 512:
        return True
    continuation = "".join(following.split()).partition("。")[0]
    return bool(_COST_RISK.search(continuation))


def declared_pair(text: str) -> tuple[int, int, int, int] | None:
    """Only for complete printed figures, never concatenate two numeric fragments."""
    return written_first_pair(text) or included_cost_pair(text)


def _numeric_start(text: str, start: int, boundary: int) -> int:
    # Cite only the contiguous digits on the last line. Never join numeric fragments.
    if start < boundary and text[start:boundary].strip() in ("￥", "¥") and _CLAUSE.fullmatch(text):
        return boundary + len(text[boundary:]) - len(text[boundary:].lstrip())
    return start


# The currency prefix may wrap, but both amounts must independently fit a single observation.
_TOTAL_LINE = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}\s*+)?(?:甲乙双方确定)?本?合同总价款?为人民币[:：]?"
    rf"(?P<digits>{_NUMBER}元整?)（大写[:：]?(?P<prefix>人民币|人民|人)?"
)
_TOTAL_WORDS = re.compile(
    r"(?P<prefix>民币|币|人民币)?(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{1,48}元(?:整|正|[零壹贰叁肆伍陆柒捌玖角分]{2,4}))"
    r"）(?:。(?:合同总价包含[一-鿿、，。 ]{1,80})?)?"
)


def total_continuation(first: str, second: str) -> tuple[int, int, int, int] | None:
    if len(first) + len(second) > 512:
        return None
    a, b = _TOTAL_LINE.fullmatch(first), _TOTAL_WORDS.fullmatch(second)
    if b and re.search(
        r"不含|另计|另付|另加|不包括|未税|税前|除外|暂定|暂估|[壹贰叁肆伍陆柒捌玖拾佰仟]",
        second[b.end("words") :],
    ):
        return None
    if not a or not b or (a["prefix"] or "") + (b["prefix"] or "") != "人民币":
        return None
    return *a.span("digits"), *b.span("words")


# An amendment may cite the old price, its replacement and the payment due.
# Only the complete, explicitly changed total can anchor the paired reading.
_AMENDED_TOTAL = re.compile(
    r"(?:原(?:合同|协议))?约定的合同总金额变更为人民币[:：]?"
    rf"(?P<digits>{_NUMBER}元整?)（大写[:：](?:人民币)?"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{1,48}元(?:整|正|[零壹贰叁肆伍陆柒捌玖角分]{2,4}))）。?"
)


def paragraph_total(text: str) -> tuple[int, int, int, int] | None:
    """A paragraph OCR engine can join both halves of a printed total into one atom."""
    if len(text) > 512:
        return None
    if changed := _AMENDED_TOTAL.fullmatch(text):
        return *changed.span("digits"), *changed.span("words")
    if not (head := _TOTAL_LINE.match(text)) or head["prefix"] != "人民币":
        return None
    split = head.end()
    pair = total_continuation(text[:split], text[split:])
    if not pair:
        return None
    return pair[0], pair[1], split + pair[2], split + pair[3]


# An integer ending on the numeric line must have its own citation. Do not
# merge split digits or use the following net-price clause as the gross price.
_CONSULTING_HEAD = re.compile(
    r"(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3} *)?本?合同价格（咨询费用）为人民币（大写）"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{1,48}元)"
)
_CONSULTING_TAIL = re.compile(
    rf"整（(?P<digits>[￥¥]{_NUMBER})）（含税）。"
    r"(?:其中不含税价人民币（大写）[零壹贰叁肆伍陆柒捌玖拾佰仟万亿]{1,48})?"
)


# A list of included services may start on the gross-price line. Match only
# a literal inclusion, never a generic comma and an arbitrary payment clause.
_INCLUDED_SERVICES = re.compile(
    r"[，,]该合同价格包括但不限于乙方提供(?:的)?(?:咨(?:询(?:服(?:务)?)?)?|技术服务|服务)?[、。]?"
)


def wrapped_price(first: str, second: str) -> tuple[int, int, int, int] | None:
    """The numeric citation must fit entirely in line two and the written one in line one."""
    if not first or not second or len(first) + len(second) > 511:
        return None
    if (head := _CONSULTING_HEAD.fullmatch(first)) and (tail := _CONSULTING_TAIL.fullmatch(second)):
        return *tail.span("digits"), *head.span("words")
    # The separator prevents completing a split label, currency or number.
    combined = first + " " + second
    if suffix := _INCLUDED_SERVICES.search(second):
        if suffix.end() != len(second) or "合同价格为人民币（大写）" not in first:
            return None
        combined = first + " " + second[: suffix.start()]
        if not combined.endswith("（含税）"):
            return None
    pair = declared_pair(combined)
    boundary = len(first) + 1
    if not pair or pair[3] > len(first):
        return None
    start = _numeric_start(first + " " + second, pair[0], boundary)
    if start < boundary:
        return None
    return start - boundary, pair[1] - boundary, pair[2], pair[3]


@dataclass(frozen=True)
class StackedPrice:
    role: str
    digits: tuple[int, int]
    words: tuple[int, int]
    clause: str
    continuation: tuple[int, int] | None = None


# Only equivalent written numerals are allowed. Do not infer a glyph from
# the printed digits. This table is deliberately not used for standalone prices.
_VARIANT_DIGITS = str.maketrans(
    "〇一二三四五六七八九十百千貳參陸萬億圓", "零壹贰叁肆伍陆柒捌玖拾佰仟贰叁陆万亿圆"
)
VARIANT_WORDS = "CNY_VARIANT_WORDS"


def variant_spelling(raw: str) -> str | None:
    if len(raw) > 72 or sum(ord(ch) in _VARIANT_DIGITS for ch in raw) != 1:
        return None
    if len(re.findall("[壹贰叁肆伍陆柒捌玖拾佰仟]", raw)) < 2:
        return None
    return raw.translate(_VARIANT_DIGITS)


def _variant_clause(text: str) -> re.Match[str] | None:
    """Restrict a single one-to-one change to a complete gross spelling, never the tax suffix."""
    if len(text) > 510 or "（大写）" not in text:
        return None
    start = text.index("（大写）") + 4
    stop = text.find("（", start)
    if stop <= start:
        return None
    before = text[start:stop]
    folded = variant_spelling(before)
    if not folded:
        return None
    match = _CLAUSE.fullmatch(text[:start] + folded + text[stop:])
    if not match or not re.fullmatch(
        r"[￥¥](?:[1-9][0-9]{0,2}(?:[,，][0-9]{3}){1,3}|[1-9][0-9]{0,11})[.．][0-9]{2}元?",
        match["digits"],
    ):
        return None
    words = text[slice(*match.span("words"))]
    return match if variant_spelling(words) == match["words"] else None


def spanning_capitals(first: str, second: str) -> StackedPrice | None:
    """A complete gross clause with split uppercase words and one intact printed number."""
    a, b = first.rstrip(), second.lstrip()
    if not a or not b or len(first) + len(second) > 510 or "大写" not in a:
        return None
    text = a + b
    match = _CLAUSE.fullmatch(text) or _variant_clause(text)
    if not match or not match["digits"].startswith(("￥", "¥")):
        return None
    start, end = match.span("words")
    boundary = len(a)
    if not start < boundary < end or match.start("digits") <= boundary:
        return None
    # Ensure a digit or currency unit actually precedes the break, never only whitespace.
    if not a[start:].strip() or not b[: end - boundary].strip():
        return None
    offset = len(second) - len(b) - boundary
    return StackedPrice(
        match["lead"].removeprefix("本"),
        (match.start("digits") + offset, match.end("digits") + offset),
        (start, boundary),
        match.string,  # normalized syntax for net/tax checks, never the cited literals
        (len(second) - len(b), end + offset),
    )


_STACK_HEAD = re.compile(
    r"\s*+(?:[0-9]{1,2}(?:[.．][0-9]{1,2}){1,3}[、.]?\s*+)?"
    rf"(?P<label>{GROSS_LABEL})(?:{SERVICE_NOTE})?\s*+(?:（含税）)?\s*+"
    r"(?:为\s*+[:：]?|[:：])\s*+(?:人民币\s*+)?(?:(?:（大写）|大写)\s*+[:：]?\s*+)?_{0,12}\s*+"
)


def stacked_price(lines: tuple[str, ...]) -> StackedPrice | None:
    """Parse a header or a wrapped capital amount. Never merge numeric fragments."""
    if len(lines) not in (2, 3) or sum(map(len, lines)) > 510 or not all(t.strip() for t in lines):
        return None
    if len(lines) == 2 and (span := spanning_capitals(*lines)):
        return span
    header = _STACK_HEAD.fullmatch(lines[0])
    if not header:
        return None
    text = " ".join(lines)
    pair = written_first_pair(text) or figures_first_pair(text)
    if not pair:
        return None
    d0, d1, w0, w1 = pair
    last = len(text) - len(lines[-1])
    second = len(lines[0]) + 1
    if len(lines) == 3:
        d0 = _numeric_start(text, d0, last)
    if d0 < last or w0 < second or w1 > second + len(lines[1]):
        return None
    return StackedPrice(
        header["label"].removeprefix("本"), (d0 - last, d1 - last), (w0 - second, w1 - second), text
    )


@dataclass(frozen=True)
class DetachedTax:
    """All offsets belong to their own input lines, in reading order."""

    role: str
    words: tuple[int, int]
    digits: tuple[int, int]
    marker: tuple[int, int]
    clause: str
    continuation: tuple[int, int] | None = None


def detached_tax(lines: tuple[str, ...]) -> DetachedTax | None:
    """Only a complete, explicit CNY clause whose closing tax label occupies its own OCR run.

    lines[-2] must hold the entire numeric literal. Do not complete a broken
    digit string or attach a tax label to an already complete declaration.
    """
    if len(lines) not in (2, 3) or sum(map(len, lines)) > 510 or not all(t.strip() for t in lines):
        return None
    marker = re.match(r"\s*+）?\s*+(?P<tax>（含税）)", lines[-1])
    if not marker or "大写" not in lines[0] or not re.search("[￥¥]", lines[-2]):
        return None
    # Exclude title-only first lines. A third line can complete only the
    # explicitly labelled gross pair, never an adjacent form or breakdown.
    first = lines[0].rstrip()
    figures = lines[-2].rstrip()
    text = (first if len(lines) == 3 else "") + figures + lines[-1]
    match = _CLAUSE.fullmatch(text)
    if not match or not re.fullmatch(
        r"[￥¥]\s*+[0-9]{1,12}(?:[,，][0-9]{3}){0,3}[.．][0-9]{2}(?:\s*+元整?)?", match["digits"]
    ):
        return None
    # An already complete declaration keeps its original evidence. A printed
    # net/tax breakdown must still be checked for contradictions.
    if not match["breakdown"] and (
        written_first_pair(first) or (len(lines) == 3 and wrapped_price(first, figures))
    ):
        return None
    offset = len(first) if len(lines) == 3 else 0
    start, end = match.span("digits")
    left, right = match.span("words")
    if not (offset <= start < end <= offset + len(figures) and left < len(first)):
        return None
    tail = (0, right - offset) if offset and right > offset else None
    return DetachedTax(
        match["lead"].removeprefix("本"),
        (left, min(right, len(first))),
        (start - offset, end - offset),
        marker.span("tax"),
        text,
        tail,
    )


AGREEMENT_SCOPE = "CNY_AGREEMENT_SCOPE"


@dataclass(frozen=True)
class AgreementFee:
    digits: tuple[int, int]
    words: tuple[int, int]
    continuation: tuple[int, int] | None
    hold: bool


# The numeric span must be complete on the heading line. Only the capital
# spelling may wrap, and each half retains its own source offsets.
_AGREEMENT = re.compile(
    rf"\s*+本?{AGREEMENT_FEE}\s*+(?:为\s*+[:：]?|[:：])\s*+"
    r"(?P<scope>[一-鿿（）_＿]{0,8})人民币\s*+[_＿]{0,12}\s*+"
    rf"(?P<digits>{_NUMBER}\s*+元整?)\s*+（含税）\s*+[,，]?\s*+"
    r"（大写\s*+[:：]?\s*+[_＿]{0,12}\s*+"
    rf"(?P<words>[一-鿿]{{1,36}}{CAPITAL_END})\s*+）\s*+"
    r"(?:。?|(?P<tail>[，,。；;][一-鿿，,；;：:。（）_＿%％0-9.．]{1,96}))\s*+"
)
_AGREEMENT_RISK = re.compile(
    r"预|暂|估|上限|最高|约|单价|每|付|分期|暂定|保证金|违约|折|不含|未税|外币|美元|扣|减|另加|罚|补差"
)


def agreement_fee(first: str, second: str = "") -> AgreementFee | None:
    """Return a review candidate. Ambiguous scope or tax prose cannot produce a normalized total."""
    if len(first) + len(second) > 512 or AGREEMENT_FEE not in first or "大写" not in first:
        return None
    a, b = first.rstrip(), second.lstrip()
    if second and not b:
        return None
    m = _AGREEMENT.fullmatch(a + b)
    if not m or _AGREEMENT_RISK.search(m["scope"]):
        return None
    # A fixed-price declaration has a stricter grammar and its own continuation
    # proof. Do not turn its explicit scope into a generic agreement warning.
    if m["scope"] in ("包干价", "固定价") and lump_sum(first, second):
        return None
    words = m["words"]
    if len(re.sub(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元整正角分]", "", words)) > 1:
        return None
    tail = m["tail"]
    if tail and not re.search("税率|增值税|不含税金额", tail):
        return None
    left, right = m.span("words")
    continuation = None
    if second:
        if not left < len(a) < right:
            return None
        offset = len(second) - len(b)
        continuation = (offset, offset + right - len(a))
        right = len(a)
    return AgreementFee(m.span("digits"), (left, right), continuation, bool(m["scope"] or tail))


_TABLE_PRICE = re.compile(
    rf"\s*(?P<digits>[￥¥] *{_NUMBER}) *大写（人民币） *[:：] *"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正 ]{2,100})"
)


def table_price(text: str) -> tuple[int, int, int, int] | None:
    """Only the literal paired price. The row and header are checked during grounding."""
    if len(text) > 180 or not (m := _TABLE_PRICE.fullmatch(text)):
        return None
    return *m.span("digits"), *m.span("words")


# A unit-labelled total must be a full amount cell, never a substring of a clause.
PRICE_CELL = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}|[0-9]{1,15})[.][0-9]{2}")


# Keep unclear glyphs in the citation. They must fail financial_amount, never
# get repaired from the nearby digits. Only the words may span a line break.
_LUMP = re.compile(
    rf"\s*本?(?P<role>协议|合同)费用总额为(?:包干价|固定价)?人民币[_＿ ]*"
    rf"(?P<price>{_NUMBER}元)（含税）[,，]?（大写[:：_＿ ]*"
    r"(?P<words>[零壹贰叁肆伍陆柒捌玖拾佰仟任万亿]{1,40}[_＿]?元整)）"
    r"(?:。如遇国家税率调整，本(?P=role)不含税金额保持不变，税率按照?最?|。?)\s*"
)


def lump_sum(first: str, second: str = "") -> tuple[int, int, int, int, int] | None:
    """Return local digit and word spans on line one, then continuation length."""
    boundary = len(first)
    if boundary + len(second) > 512:
        return None
    match = _LUMP.fullmatch(first + second)
    if not match:
        return None
    left, right = match.span("words")
    if second and not left < boundary < right:
        return None
    return *match.span("price"), left, min(boundary, right), max(0, right - boundary)
