"""Bounded signing-date rereads. Only the human review service resolves these readings."""

import hashlib
import json
import re
from typing import Any

from omniocr.extraction.normalize import normalize
from omniocr.extraction.signing import SIGNING_LABEL as _LABEL
from omniocr.extraction.signing import after_format, before_signature
from omniocr.repair.contract_format import FIELDS

VERSION = "contract-sign-date-band-v1"
_PREFIX = re.compile(r"(?:[0-9]{1,2}[.、])?(?:本?合同|本?协议)?")
_OTHER = re.compile(
    r"交付|生效|到期|截止|履行|履约|预计|计划|暂定|原合同|拟签|另行|终止|开票|有效期|至|[~～]"
)
_LOCATION = re.compile(r"[，,；;]?\s*签[订约署]地点\s*[:：][^0-9０-９年月日]{1,64}$")


def date_cue(text: str) -> tuple[int, str] | None:
    if len(text) > 512 or not (match := _LABEL.search(text)):
        return None
    if not _PREFIX.fullmatch("".join(text[: match.start()].split())):
        return None
    tail = text[match.end() :].lstrip()
    if _OTHER.search(tail) or (
        tail and tail[0] not in "：:为_＿年月日（(〇零一二三四五六七八九" and not tail[0].isdecimal()
    ):
        return None
    return (12 if any(ch.isdecimal() for ch in tail) else 8, "".join(match[0].split()))


def reading_digest(lines: list[str], region: dict[str, Any]) -> str:
    binding = [region[k] for k in ("page_index", "atom_id", "roi", "candidate_ids")]
    return hashlib.sha256(json.dumps([VERSION, binding, lines], ensure_ascii=False).encode()).hexdigest()


def regional_date(lines: list[str]) -> dict[str, str]:
    """Do not split ranges, guess obscured digits, or borrow a date from an adjacent clause."""
    image = {"status": "image"}
    if not 1 <= len(lines) <= 32 or any(len(line) > 512 for line in lines):
        return image
    labels = [(i, m) for i, line in enumerate(lines) for m in _LABEL.finditer(line)]
    if len(labels) > 1:
        return {"status": "multiple"}
    if not labels:
        return image
    i, m = labels[0]
    if not (cue := date_cue(lines[i])):
        return image
    tail = after_format(lines[i][m.end() :].strip()).removeprefix("为").lstrip()
    tail = tail.removeprefix("：").removeprefix(":").strip()
    if not tail and i + 1 < len(lines):
        i += 1
        tail = lines[i].strip()
    if not tail or len(tail) > 128 or _OTHER.search(tail):
        return image
    raw = before_signature(_LOCATION.sub("", tail).strip())
    if raw.endswith(("。", "；", ";")):
        raw = raw[:-1].rstrip()
    if len(raw) > 64:
        return image
    value = normalize(raw, FIELDS["sign_date"])
    if not value.value or "DATE_MIXED_SEPARATORS" in value.reasons:
        return image
    # Another date in the crop, even on a separate line, precludes a unique read.
    for j, line in enumerate(lines):
        if j != i and re.search(
            r"[0-9０-９〇零一二三四五六七八九]{4}\s*[年./－．／-]", "".join(line.split())
        ):
            return {"status": "multiple"}
    return {
        "status": "month" if value.precision == "month" else "day",
        "label": cue[1],
        "raw": raw,
        "normalized": value.value,
    }
