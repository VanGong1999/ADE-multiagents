"""Signing-label syntax shared by the proposal, evidence and regional reading paths."""

import re
from datetime import date

SIGNING_LABEL = re.compile(r"签[ \t　]{0,8}[约订署][ \t　]{0,8}(?:日[ \t　]{0,8}期|时[ \t　]{0,8}间)")
ISOLATED_HEADING = "DATE_ISOLATED_HEADING"
_HEADING = re.compile(
    rf"(?:本?(?:合同|协议))?{SIGNING_LABEL.pattern}\s*[:：]\s*"
    r"(?P<fragment>[0-9０-９]{2,4}[./年．／－-][0-9０-９]{1,2}[./月．／－-][0-9０-９]{0,2}日?)"
)


def date_heading(text: str, raw: str) -> bool:
    """Only standalone document-level slots. Never infer the missing characters."""
    match = _HEADING.fullmatch(text.strip())
    return bool(match and match["fragment"] == raw)


COMPACT_DAY = "DATE_SEPARATOR_MISSING"
_COMPACT_DAY = re.compile(r"(?:[0-9０-９]{6}[.．][0-9０-９]{2}|[0-9０-９]{4}[.．][0-9０-９]{4})")


def compact_signing_day(raw: str) -> str | None:
    """A review-only reading of eight printed digits. No padding or character substitution."""
    if not _COMPACT_DAY.fullmatch(raw):
        return None
    digits = raw.replace(".", "").replace("．", "")
    try:
        return date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
    except ValueError:
        return None


_QUALIFIER_TEXT = (
    r"(?:预计|计划|拟|预定|暂定|最迟|截止|约定|建议|最晚|预期|原始?|上期|前次|上次|旧|以前|上一份|关联|参考|引用|被替代)"
    r"(?:的)?(?:采购|服务|技术|销售|框架|租赁|施工|供货)?(?:的)?(?:合同|协议)?(?:的)?"
)
_QUALIFIER = re.compile(_QUALIFIER_TEXT + r"$")
_FORMAT = re.compile(r"[（(]\s*(?:年\s*[/／]\s*月\s*[/／]\s*日|YYYY[-/]MM[-/]DD)\s*[）)]\s*[:：]\s*")
_SIGNATURE = re.compile(r"\s*[（(](?:签字|盖章|签章|签字盖章|签字或盖章)[）)]\s*[。；;]?$")


# Keep number-label syntax separate from the signing-specific forms below.
PARTY = r"(?:[甲乙丙丁]\s{0,4}方|采购方|供应方|买方|卖方|供方|需方)"
_PARTY_END = re.compile(PARTY + r"(?:的)?$")
_SIDE = rf"(?:{PARTY}|采购人|供应商|供货方|委托方|受托方|发包方|承包方)"
_BEFORE = rf"{_SIDE}(?:的|[（(](?:签章|盖章|签字)[）)])?[:：]?"
_BEFORE_END = re.compile(_BEFORE + r"$")
_TAG = rf"[（(]\s{{0,4}}({_SIDE})\s{{0,4}}[）)]"
_TAG_HEAD = re.compile(rf"\s{{0,8}}{_TAG}(?=\s{{0,8}}[:：])")
_TAG_END = re.compile(rf"\s{{0,8}}{_TAG}[。；;]?$")
_PARTY_AFTER = re.compile(rf"{_TAG}(?=$|[。；;，,\s]|{SIGNING_LABEL.pattern})")
_MASK = re.compile(rf"({SIGNING_LABEL.pattern})({_TAG_HEAD.pattern})")
_NUMBER_SLOT = r"(?:本?合同(?:编号|编码|号码)|Contract No)\s{0,8}[:：]"
_NEXT = re.compile(
    rf"(?:{_QUALIFIER_TEXT})?(?:{_BEFORE}|本?合同|本?协议)?(?:的)?[ \t　]{{0,8}}{SIGNING_LABEL.pattern}"
    rf"|{_NUMBER_SLOT}"
)


def signing_labels(text: str) -> str:
    """Right-align the compact label within its original span. Date offsets never move."""
    if "签" not in text:
        return text
    return SIGNING_LABEL.sub(lambda m: "".join(m[0].split()).rjust(len(m[0])), text)


def qualified_signing(prefix: str) -> bool:
    return bool(_QUALIFIER.search(_BEFORE_END.sub("", prefix)))


def mask_signing_tags(text: str) -> str:
    """A printed party inside the key is not an independent party-name label."""
    if "签" not in text:
        return text
    if (match := _TAG_END.search(text)) and SIGNING_LABEL.search(text, 0, match.start()):
        text = text[: match.start()] + " " * len(match[0])
    return _MASK.sub(lambda m: m[1] + " " * len(m[2]), text)


def party_date(text: str, offset: int, label: str, suffix: str) -> bool:
    compact = signing_labels(text)
    prefix = "".join(compact[:offset].split())
    return bool(
        _BEFORE_END.search(prefix)
        or _TAG_HEAD.match(compact, offset + len(label))
        or _TAG_END.fullmatch(compact, offset + len(label))
        or _PARTY_AFTER.match(suffix.lstrip())
    )


def strip_date_party(value: str) -> str:
    match = _TAG_END.search(value)
    return value[: match.start()].rstrip() if match else value


def scoped_slot(slot: str) -> tuple[str, str] | None:
    """For review only. Separate an explicit party from a single labelled crop reading."""
    match = SIGNING_LABEL.search(slot)
    if not match:
        return None
    prefix = "".join(slot[: match.start()].split())
    tail = slot[match.end() :]
    side = _BEFORE_END.fullmatch(prefix)
    if prefix and not side:
        return None
    head, end = _TAG_HEAD.match(tail), _TAG_END.search(tail)
    if sum(bool(tag) for tag in (side, head, end)) != 1:
        return None
    if head:
        prefix, tail = head[1], tail[head.end() :]
    elif end:
        prefix, tail = end[1], tail[: end.start()]
    return "".join(prefix.split()).rstrip(":："), match[0] + tail


def clipped_signing(before: str, after: str) -> bool:
    """Reject a proposed calendar token that omits the role, a qualification or a range."""
    if len(before) > 128:
        return True
    header = before.strip()
    if tag := _TAG_HEAD.match(header) or _TAG_END.fullmatch(header):
        header = header[tag.end() :].lstrip()
    # A second date or business milestone between this key and value is not a separator.
    header = after_format(header).strip(" :：\t")
    if header not in ("", "为"):
        return True
    tail = after[:128].lstrip()
    if tag := _PARTY_AFTER.match(tail):
        tail = tail[tag.end() :].lstrip()
    if not tail or next_signing(tail.lstrip("，,；;")):
        return False
    # Text following the value still belongs to this signing slot until a boundary.
    if mark := re.match(r"^[（(](?:签字|盖章|签章|签字盖章|签字或盖章)[）)]", tail):
        following = tail[mark.end() :].strip()
        return bool(
            following
            and not following.startswith(("。", "；", ";"))
            and not next_signing(following.lstrip("，,"))
        )
    return bool(
        re.match(
            r"^[，,]?\s*(?:[（(]|至|到|起至|起算|以前|以后|之前|之后|[~～—－-]|"
            r"待定|待确认|拟|暂定|预计|计划|截止|[0-9０-９]{4}\s*[年./-])",
            tail,
        )
    )


def adjacent_signing(text: str) -> bool:
    """Require a new labelled slot after any optional stamp or party suffix."""
    tail = text.strip()
    if tag := _PARTY_AFTER.match(tail):
        tail = tail[tag.end() :].lstrip()
    tail = re.sub(r"^[（(](?:签字|盖章|签章|签字盖章|签字或盖章)[）)]", "", tail)
    return next_signing(tail.lstrip("，,；; "))


def next_signing(text: str) -> bool:
    return bool(_NEXT.match(text.lstrip()))


def after_format(text: str) -> str:
    return _FORMAT.sub("", text, count=1) if _FORMAT.match(text) else text


def before_signature(text: str) -> str:
    if len(text) <= 128 and (suffix := _SIGNATURE.search(text)):
        return text[: suffix.start()].rstrip()
    return text


def has_party_suffix(prefix: str) -> bool:
    return bool(_PARTY_END.search("".join(prefix.split())))


def signing_sections(line: str) -> list[str]:
    """Separate adjacent labelled signature slots, keeping every prefix and the original text.

    No bare date, punctuation, or business milestone can start another slot. This
    deliberately leaves ambiguous suffixes attached for the calendar parser to reject.
    """
    if "签" not in line or (line.count("签") < 2 and "合同" not in line and "Contract No" not in line):
        return [line]
    matches = list(_NEXT.finditer(line))
    if len(matches) < 2:
        return [line]
    starts = [0, *(m.start() for m in matches[1:]), len(line)]
    return [
        line[a:b].strip().rstrip("，,").rstrip() if b < len(line) else line[a:b].strip()
        for a, b in zip(starts, starts[1:], strict=False)
    ]


def restored_scope(richer: str, bare: str) -> bool:
    """Match a dropped party or historical qualifier only on an otherwise identical slot."""
    if not (0 < len(bare) < len(richer) <= 512 and SIGNING_LABEL.match(bare)):
        return False
    if len(SIGNING_LABEL.findall(richer)) != 1:
        return False
    if side := scoped_slot(richer):
        return side[1] == bare
    return richer.endswith(bare) and bool(_QUALIFIER.fullmatch(richer[: -len(bare)]))
