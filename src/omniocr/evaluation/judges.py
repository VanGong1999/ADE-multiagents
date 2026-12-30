"""Pairwise judging protocol (FR-20.4). The judge is any callable; only scripted/mock judges run offline
(a real local judge needs approval A3). Outputs are debranded before judging, every pair is judged in
both orders (AB and BA) ``repeats`` times, replies are parsed strictly, and a pair only gets a verdict
when the two orders agree. Invalid replies and order flips are counted, never dropped."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

PROTOCOL_VERSION = "judge-1"
VERDICTS = ("first", "second", "tie")
Judge = Callable[[str, str, str, str], str]  # (rubric, item, first, second) -> raw reply


@dataclass(frozen=True)
class Rubric:
    rubric_id: str
    criteria: tuple[str, ...]
    instructions: str

    def render(self) -> str:
        lines = [self.instructions, *(f"- {c}" for c in self.criteria)]
        lines.append('Reply with JSON only: {"winner": "first" | "second" | "tie", "reason": "<= 200 chars"}')
        return "\n".join(lines)


def debrand(text: str, names: Sequence[str]) -> str:
    """Replace system, engine and provider names so the judge cannot tell which arm produced a text."""
    for n in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(n), "[SYSTEM]", text, flags=re.IGNORECASE)
    return text


def parse_reply(raw: str) -> str | None:
    """The winner of a well-formed reply, else None (invalid)."""
    try:
        obj = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or set(obj) - {"winner", "reason"} or obj.get("winner") not in VERDICTS:
        return None
    reason = obj.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 200:
        return None
    return str(obj["winner"])


def _flip(v: str) -> str:
    return {"first": "second", "second": "first"}.get(v, v)


@dataclass
class PairResult:
    item_id: str
    verdict: str | None  # "a" | "b" | "tie" | None (no consistent verdict)
    runs: list[dict[str, Any]] = field(default_factory=list)

    @property
    def invalid(self) -> int:
        return sum(1 for r in self.runs if r["winner"] is None)

    @property
    def flips(self) -> int:
        return sum(1 for r in self.runs if r.get("order_flip"))


def judge_pair(
    judge: Judge,
    rubric: Rubric,
    item_id: str,
    item: str,
    a: str,
    b: str,
    brands: Sequence[str] = (),
    repeats: int = 3,
) -> PairResult:
    a, b = debrand(a, brands), debrand(b, brands)
    prompt = rubric.render()
    out = PairResult(item_id, None)
    votes: Counter[str] = Counter()
    for k in range(repeats):
        ab = parse_reply(judge(prompt, item, a, b))
        ba = parse_reply(judge(prompt, item, b, a))
        ab_arm = None if ab is None else {"first": "a", "second": "b", "tie": "tie"}[ab]
        ba_arm = None if ba is None else {"first": "b", "second": "a", "tie": "tie"}[ba]
        flip = ab_arm is not None and ba_arm is not None and ab_arm != ba_arm
        out.runs.append({"repeat": k, "order": "AB", "winner": ab, "arm": ab_arm})
        out.runs.append({"repeat": k, "order": "BA", "winner": ba, "arm": ba_arm, "order_flip": flip})
        if ab_arm is not None and ab_arm == ba_arm:
            votes[ab_arm] += 1
    if votes:
        (top, n), *rest = votes.most_common()
        if n * 2 > repeats and not (rest and rest[0][1] == n):
            out.verdict = top
    return out


def summarize(results: Sequence[PairResult]) -> dict[str, Any]:
    runs = sum(len(r.runs) for r in results)
    invalid = sum(r.invalid for r in results)
    decided = [r for r in results if r.verdict is not None]
    first_pos = sum(1 for r in results for x in r.runs if x["winner"] == "first")
    decisive = sum(1 for r in results for x in r.runs if x["winner"] in ("first", "second"))
    return {
        "protocol": PROTOCOL_VERSION,
        "pairs": len(results),
        "runs": runs,
        "invalid_replies": invalid,
        "invalid_rate": invalid / runs if runs else None,
        "order_flips": sum(r.flips for r in results),
        "decided": len(decided),
        "a_wins": sum(1 for r in decided if r.verdict == "a"),
        "b_wins": sum(1 for r in decided if r.verdict == "b"),
        "ties": sum(1 for r in decided if r.verdict == "tie"),
        "first_position_share": first_pos / decisive if decisive else None,
    }
