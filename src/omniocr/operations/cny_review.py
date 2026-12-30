"""Compare explicitly printed CNY pairs without assigning a contract total."""

import re
from collections import Counter
from decimal import Decimal
from typing import Any

from omniocr.extraction.cny import financial_amount
from omniocr.extraction.normalize import nfkc

# Keep an unrecognized ideograph in the quote. It cannot pass financial_amount.
_PAIR = re.compile(
    r"人民币[ \t　]{0,8}+(?:[（(]大写[）)][ \t　]{0,8}+[:：]?[ \t　]{0,8}+)?"
    r"(?P<words>[一-鿿〇]{1,48}?[元圆](?:整|正|[零壹贰叁肆伍陆柒捌玖角分]{2,4}))"
    r"[ \t　]{0,8}+[（(][ \t　]{0,8}+(?:小写[ \t　]{0,8}+[:：]?[ \t　]{0,8}+)?[￥¥][ \t　]{0,8}+"
    r"(?P<digits>(?:[0-9０-９]{1,3}(?:[,，][0-9０-９]{3}){1,4}|[0-9０-９]{1,15})(?:[.．][0-9０-９]{1,2})?)"
    r"(?:[ \t　]{0,8}+(?:元整?)?[）)]|\Z)"
)
_CUES = {
    "percentage": re.compile(r"[0-9０-９]+(?:[.．][0-9０-９]+)?[%％]合同价款[，,]即$"),
    "net": re.compile(r"不含税(?:金额|价款?)为?[:：]?$"),
    "fee": re.compile(r"服务费用?为?[:：]?$"),
    "total": re.compile(r"合同总(?:金额|价款?)为?[:：]?$"),
    "equivalent": re.compile(r"即$"),
}
_LIMIT = 20


def _read(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for i, unit in enumerate(units):
        text = unit["text"]
        if "人民币" not in text:
            continue
        for pair in _PAIR.finditer(text):
            # Permit a wrapped closing unit only. Never complete a split number.
            if pair.end("digits") == len(text) and (
                i + 1 == len(units)
                or unit["kind"] != "line"
                or units[i + 1]["kind"] != "line"
                or not re.match(r"^\s*元[）)]", units[i + 1]["text"])
            ):
                continue
            context = text[max(0, pair.start() - 24) : pair.start()]
            prefix = "".join(context.split())
            cue = next((k for k, rx in _CUES.items() if rx.search(prefix)), "other")
            words = financial_amount(pair["words"])
            value = Decimal(nfkc(pair["digits"]).replace(",", ""))
            check = "unreadable" if words is None else "match" if Decimal(words) == value else "mismatch"
            rows.append(
                dict(
                    cue=cue,
                    atom_id=unit["atom_id"],
                    span=list(pair.span()),
                    quote=pair[0],
                    context=context,
                    words=pair["words"],
                    digits=pair["digits"],
                    check=check,
                )
            )
            if len(rows) > _LIMIT:
                return rows
    return rows


def wrapped_fee_reading(first: dict[str, Any], second: dict[str, Any]) -> dict[str, str] | None:
    """Compare an intact fee when only its closing unit wraps. Never assign a total."""
    label = first.get("text") or ""
    tail = second.get("text") or ""
    if (
        not label
        or max(len(label), len(tail)) > 512
        or "服务费" not in label
        or not label[-1].isdigit()
        or not re.match(r"^元[）)](?:[。；;]?$|[，,]其中[，,]?不含税)", tail)
        or not first.get("polygon")
        or not second.get("polygon")
        or first.get("parent_id") != second.get("parent_id")
        or first.get("page_index") != second.get("page_index")
        or not first.get("atom_id")
        or not second.get("atom_id")
    ):
        return None
    rows = _read([first, second])
    if (
        not rows
        or rows[0]["cue"] != "fee"
        or rows[0]["atom_id"] != first["atom_id"]
        or rows[0]["span"][1] != len(label)
    ):
        return None
    return {k: rows[0][k] for k in ("words", "digits", "check")}


def _status(a: dict[str, Any], b: dict[str, Any]) -> str:
    values = {Decimal(nfkc(item["digits"]).replace(",", "")) for item in (a, b)}
    checks = [a["check"], b["check"]]
    if a["cue"] == "percentage":
        rates = {nfkc("".join(item["context"].split())).rsplit("%", 1)[0] for item in (a, b)}
        if len({re.split(r"[^0-9.]", r)[-1] for r in rates}) != 1:
            return "conflict"
    if len(values) > 1 or "mismatch" in checks:
        return "conflict"
    return ("unverified", "single", "both")[checks.count("match")]


def cny_review(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Only align unique explicit cues within the same render. Preserve ambiguous occurrences."""
    a, b = _read(left), _read(right)
    if not a and not b:
        return None
    counts = [Counter(r["cue"] for r in side) for side in (a, b)]
    unique = {k for k in counts[0] if k != "other" and counts[0][k] == counts[1][k] == 1}
    if max(len(a), len(b)) > _LIMIT:
        unique.clear()
    by_cue = {r["cue"]: r for r in b if r["cue"] in unique}
    rows = []
    for item in a:
        peer = by_cue.get(item["cue"])
        rows.append(
            dict(cue=item["cue"], base=item, other=peer, status=_status(item, peer) if peer else "unpaired")
        )
    for item in b:
        if item["cue"] not in unique:
            rows.append(dict(cue=item["cue"], base=None, other=item, status="unpaired"))
    return {"rows": rows[:_LIMIT], "limited": len(rows) > _LIMIT}
