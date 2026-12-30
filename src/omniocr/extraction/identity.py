"""Printed contract identity slots. All spans refer to the unmodified source line."""

import re

from omniocr.extraction.signing import (
    PARTY,
    SIGNING_LABEL,
    has_party_suffix,
    mask_signing_tags,
    signing_labels,
)

_SPACE = r"[ \t　]{0,8}"
_NUMBER = re.compile(rf"合{_SPACE}同{_SPACE}(?:编{_SPACE}[号码]|号{_SPACE}码)")
_CODE = r"(?:合同编[号码]|合同号码|Contract No)"
_REFERENCE = (
    r"(?:原始?|前次|旧|上期|上一份|关联|引用|参考|被替代|(?i:original|previous|prior|related|reference))"
    r"(?:的)?(?:采购|服务|技术|销售|框架)?(?:的)?"
)
_REFERENCE_END = re.compile(_REFERENCE + rf"(?:{PARTY}(?:的)?)?$")
_TAG = rf"[（(]{_SPACE}{PARTY}{_SPACE}[）)]"
_TAG_HEAD = re.compile(rf"({_CODE})({_SPACE}{_TAG})(?={_SPACE}[:：])")
_TAG_TAIL = re.compile(rf"{_TAG}$")
# Match on the original label to include its padding in the same section.
_NEXT = re.compile(
    rf"(?:(?:{_REFERENCE}|本)?(?:{PARTY}(?:的)?)?{_SPACE}(?:{_NUMBER.pattern}|Contract No)"
    rf"|(?:本合同|合同|{PARTY})?{_SPACE}{SIGNING_LABEL.pattern})"
)


def _compact(text: str) -> str:
    """Fold whitespace in keys only. A party tag in a heading is not a party-name field."""
    text = signing_labels(text)
    if "合" in text:
        text = _NUMBER.sub(lambda m: "".join(m[0].split()).rjust(len(m[0])), text)
    return text


def identity_labels(text: str) -> str:
    text = mask_signing_tags(_compact(text))
    return _TAG_HEAD.sub(lambda m: m[1] + " " * len(m[2]), text)


def follows_number(text: str) -> bool:
    """After a comma require another labelled field, not arbitrary continuation text."""
    match = _NEXT.match(text)
    return bool(match and text[match.end() :].lstrip().startswith((":", "：")))


def historical_number(prefix: str) -> bool:
    return _REFERENCE_END.search(prefix) is not None


def party_number(text: str, offset: int, suffix: str) -> bool:
    compact = _compact(text)
    return (
        has_party_suffix(compact[:offset])
        or bool(_TAG_HEAD.match(compact, offset))
        or bool(re.match(rf"{_TAG}(?=$|[；;，,。\s])", suffix.lstrip()))
    )


def clipped_number(prefix: str, suffix: str) -> bool:
    """Do not accept a model picking just one side of an OCR-inserted gap."""
    return bool(
        re.search(r"[A-Za-z0-9/_-]+[ \t　]+$", prefix)
        or re.match(r"[ \t　]+[A-Za-z0-9/_-]+(?=$|[；;，,。])", suffix)
    )


def without_party_tag(value: str) -> str:
    match = _TAG_TAIL.search(value)
    return value[: match.start()].rstrip() if match else value


def number_sections(text: str) -> list[str]:
    """Separate adjacent printed fields only. Never split the identifier on spaces."""
    if "合" not in text and "Contract No" not in text:
        return [text]
    starts = [m.start() for m in _NEXT.finditer(text)]
    if len(starts) < 2:
        return [text]
    bounds = [0, *starts[1:], len(text)]
    return [
        text[a:b].rstrip().rstrip("；;，,").rstrip() if b < len(text) else text[a:b]
        for a, b in zip(bounds, bounds[1:], strict=False)
    ]
