"""Versioned comparison text. ``raw_text`` is never modified; only comparisons use this policy.
NFKC, traditional/simplified conversion, punctuation, digit, currency and date rewriting are excluded."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

COMPARISON_POLICY = "cmp-v1:nfc+collapse-ws"
MAX_COMPARE_CHARS = 2000
_WS = re.compile(r"\s+")


def comparison_text(raw: str) -> str:
    return _WS.sub(" ", unicodedata.normalize("NFC", raw)).strip()


def similarity(a: str, b: str) -> tuple[float, bool]:
    """Ratio on comparison text; inputs beyond the cap are compared on their prefix and flagged."""
    ca, cb = comparison_text(a), comparison_text(b)
    truncated = len(ca) > MAX_COMPARE_CHARS or len(cb) > MAX_COMPARE_CHARS
    ca, cb = ca[:MAX_COMPARE_CHARS], cb[:MAX_COMPARE_CHARS]
    if not ca and not cb:
        return 1.0, truncated
    return SequenceMatcher(None, ca, cb, autojunk=False).ratio(), truncated


def edit_distance(a: str, b: str, cap: int = MAX_COMPARE_CHARS) -> int:
    """Code-point Levenshtein on comparison text, bounded by ``cap`` characters per side."""
    x, y = comparison_text(a)[:cap], comparison_text(b)[:cap]
    if len(x) < len(y):
        x, y = y, x
    prev = list(range(len(y) + 1))
    for i, cx in enumerate(x, 1):
        cur = [i]
        for j, cy in enumerate(y, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (cx != cy)))
        prev = cur
    return prev[-1]
