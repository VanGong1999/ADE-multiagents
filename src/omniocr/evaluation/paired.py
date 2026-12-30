"""Same-raster diagnostics. Numeric matching counts repeated tokens within each page only."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from math import ceil
from typing import Any

from omniocr.evaluation.cer import edit_ops
from omniocr.evaluation.structure import prf

# Keep leading zeroes and fractional precision. A hyphen separating identifier/date parts
# is not a negative sign. A comma is removed only inside valid thousands groups.
_NUMBER = re.compile(r"(?:(?<![a-zA-Z0-9])[-+])?(?:[0-9]{1,3}(?:,[0-9]{3})+(?![0-9,])|[0-9]+)(?:\.[0-9]+)?")


def numbers(text: str) -> Counter[str]:
    folded = unicodedata.normalize("NFKC", text).replace("−", "-")
    return Counter(m.group().replace(",", "") for m in _NUMBER.finditer(folded))


def grade(reference: str, candidate: str) -> dict[str, Any]:
    if max(len(reference), len(candidate)) > 4096:
        raise ValueError("single sample limit")
    # Whitespace WER is auxiliary for CJK. Preserve punctuation inside tokens.
    words = {v: chr(i) for i, v in enumerate(dict.fromkeys(reference.split() + candidate.split()))}
    ref_words, got_words = ("".join(words[w] for w in t.split()) for t in (reference, candidate))
    word_errors = sum(edit_ops(ref_words, got_words))
    truth, pred = numbers(reference), numbers(candidate)
    sub, delete, insert = edit_ops(reference, candidate)
    return {
        "words": len(ref_words),
        "word_errors": word_errors,
        "wer": word_errors / len(ref_words) if ref_words else None,
        "n": len(reference),
        "sub": sub,
        "delete": delete,
        "insert": insert,
        "cer": (sub + delete + insert) / len(reference) if reference else None,
        "numeric": prf((truth & pred).total(), pred.total(), truth.total()),
        "missing": list((truth - pred).elements()),
        "extra": list((pred - truth).elements()),
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    success = [r for r in rows if r["status"] == "ok"]
    timed = sorted(r["ms"] for r in success if r.get("ms") is not None)
    scored = [r for r in success if r["n"]]
    n = sum(r["n"] for r in scored)
    words = sum(r["words"] for r in scored)
    word_errors = sum(r["word_errors"] for r in scored if r["words"])
    errors = sum(r["sub"] + r["delete"] + r["insert"] for r in scored)
    return {
        "attempts": len(rows),
        "wer": word_errors / words if words else None,
        "p99": timed[ceil(len(timed) * 0.99) - 1] if timed else None,
        "pages_s": 1000 * len(timed) / sum(timed) if sum(timed) else None,
        "success_rate": len(success) / len(rows) if rows else None,
        "timeout_rate": sum(r["status"] == "timeout" for r in rows) / len(rows) if rows else None,
        "ok": len(success),
        "failed": len(rows) - len(success),
        "timeouts": sum(r["status"] == "timeout" for r in rows),
        "timed": len(timed),
        "p50": timed[ceil(len(timed) * 0.5) - 1] if timed else None,
        "p95": timed[ceil(len(timed) * 0.95) - 1] if timed else None,
        "cer": errors / n if n else None,
        "errors": errors,
        "n": n,
        "numeric": prf(*(sum(r["numeric"][k] for r in success) for k in ("tp", "predicted", "truth"))),
    }
