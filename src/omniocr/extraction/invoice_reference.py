"""Distinguish a referenced invoice from the current VAT invoice."""

import re

from omniocr.extraction.normalize import nfkc

REFERENCE = "INVOICE_REFERENCE"
IDENTITY = frozenset({"invoice_no", "invoice_code", "issue_date"})
LABELS = frozenset({"发票号码", "发票代码", "开票日期"})
_PREFIX = (
    r"(?:原有?|原始|对应|被红冲|被冲红|已作废|作废|旧|被冲销)(?:的)?(?:蓝字|蓝票|正数)?(?:电子)?(?:发票)?"
)
_REFERENCE_PREFIX = re.compile(_PREFIX + r"[:(]*$")
_REFERENCE_GROUP = re.compile(
    _PREFIX + r"(?:[:(]?(?:发票代码|发票号码|开票日期):?[0-9年月日./-]{6,24},?){1,2}$"
)
_NEXT = re.compile(r"[，,；;\s]*(?:" + _PREFIX + r"|本次|当前|本张|新开|红字)?$")
_TAG = re.compile(r"^[:(]*(?:已作废|作废联?|原票|原发票|被红冲|被冲红)(?:[):]|$)")


def invoice_reference(label_text: str, start: int, label: str, value_line: str, pos: int, end: int) -> bool:
    """Inspect the original slot even when a provider quotes only the digits."""
    prefix = "".join(nfkc(label_text[max(0, start - 96) : start]).split())
    if _REFERENCE_PREFIX.search(prefix) or _REFERENCE_GROUP.search(prefix):
        return True
    after = start + len(label)
    for fragment in (
        label_text[after : after + 24],
        value_line[pos : min(end, pos + 24)],
        value_line[end : end + 24],
    ):
        if _TAG.match("".join(nfkc(fragment).split())):
            return True
    return bool(
        re.search(r"\((?:已作废|作废联?|原票|原发票)\)$", nfkc(value_line[max(pos, end - 16) : end]).strip())
    )


def invoice_boundary(text: str, start: int, stop: int) -> int:
    """Keep qualifiers of the next key out of a literal on the same line."""
    if stop < len(text) and any(text.startswith(label, stop) for label in LABELS):
        match = _NEXT.search(text, max(start, stop - 48), stop)
        if match:
            return match.start()
    return stop
