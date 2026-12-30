"""One local reread of an anchored, malformed contract literal. Never replace the source."""

import re
from typing import Any

from omniocr.extraction.normalize import normalize
from omniocr.fusion.coverage import covered_fraction
from omniocr.schema.compiler import compile_schema
from omniocr.schema.templates import CONTRACT

FIELDS = compile_schema(CONTRACT).by_path()
# Trigger only. The proposed value must be read on the full original row, not built here.
_DAMAGED_PRICE = re.compile(
    r"(?:人民币|[¥￥])?[ ]*[0-9][0-9,，.．]{0,17}[OoIlSBZ][0-9,，.．]{0,17}(?:[ ]*元整?)?"
)
_PRINTED_PRICE = re.compile(
    r"(?:人民币|[¥￥])?[ ]*(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,4}|[0-9]{1,15})(?:[.．][0-9]{1,2})?(?:[ ]*元整?)?"
)
FORMAT_ERRORS = {
    "amount": {"NUMBER_UNPARSEABLE"},
    "contract_no": {"IDENTIFIER_FORMAT", "CONSTRAINT_PATTERN"},
    "sign_date": {"DATE_INVALID", "DATE_UNPARSEABLE"},
}
Box = tuple[float, float, float, float]


def format_source(field: dict[str, Any], line: str) -> bool:
    name, raw = field.get("name"), field.get("raw")
    if name not in FORMAT_ERRORS or not raw or not 2 <= len(raw) <= 64:
        return False
    reasons = set(field.get("reasons", []))
    if name == "amount" and (
        field.get("unit") != "CNY"
        or field.get("normalized") is not None
        or field.get("cny_check")
        or reasons - {"NUMBER_UNPARSEABLE", "CRITICAL_FIELD_REQUIRES_REVIEW"}
        or not _DAMAGED_PRICE.fullmatch(raw)
        or sum(c.isdigit() for c in raw) < 3
    ):
        return False
    if (
        not reasons.intersection(FORMAT_ERRORS[name])
        or "FIELD_CONFLICT" in reasons
        or field.get("alternatives")
        or not line.endswith(raw)
        or not any(c.isdigit() for c in raw)
        or name != "amount"
        and not re.fullmatch(r"[A-Za-z0-9一-鿿./_－ \-]+", raw)
    ):
        return False
    prefix = line[: -len(raw)]
    return any(
        re.fullmatch(re.escape(alias) + r"[ \t]*[:：][ \t]*", prefix)
        for alias in FIELDS[name].semantics.aliases
        if name != "amount" or alias.startswith("合同")
    )


def alternate_format(
    field: dict[str, Any], source: str, reading: str, original: Box, reread: Box
) -> dict[str, Any] | None:
    if not format_source(field, source) or len(reading) != len(source):
        return None
    raw = field["raw"]
    prefix = source[: -len(raw)]
    if not reading.startswith(prefix):
        return None
    new = reading[len(prefix) :]
    diff = [i for i, (old, new_char) in enumerate(zip(raw, new, strict=True)) if old != new_char]
    if (
        len(diff) != 1
        or min(covered_fraction(original, [reread]), covered_fraction(reread, [original])) < 0.85
    ):
        return None
    if field["name"] == "amount" and (
        not _PRINTED_PRICE.fullmatch(new) or not new[diff[0]].isdigit() or raw[diff[0]].isdigit()
    ):
        return None
    norm = normalize(new, FIELDS[field["name"]])
    if norm.value is None or norm.reasons or not any(c.isdigit() for c in new):
        return None
    if field["name"] == "contract_no" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/-]*", new):
        return None
    return {"original": raw, "reading": new, "value": norm.value, "index": diff[0]}
