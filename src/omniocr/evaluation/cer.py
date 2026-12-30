"""Strict character error rate on Unicode code points. No normalisation of any kind.

CER = (S + D + I) / N with N = len(reference). It can exceed 1.0 when insertions dominate.
References with N = 0 have no defined CER; they are reported in their own bucket with the
insertion count and never folded into the aggregate.
"""

from __future__ import annotations

from dataclasses import dataclass, field


def edit_ops(ref: str, hyp: str) -> tuple[int, int, int]:
    """Return (substitutions, deletions, insertions) of a minimum-cost alignment."""
    n, m = len(ref), len(hyp)
    prev = [(j, 0, 0, j) for j in range(m + 1)]  # (cost, S, D, I)
    for i in range(1, n + 1):
        cur = [(i, 0, i, 0)] + [(0, 0, 0, 0)] * m
        for j in range(1, m + 1):
            if ref[i - 1] == hyp[j - 1]:
                cur[j] = prev[j - 1]
                continue
            sub = prev[j - 1]
            dele = prev[j]
            ins = cur[j - 1]
            best = min((sub[0], 0), (dele[0], 1), (ins[0], 2))
            if best[1] == 0:
                cur[j] = (sub[0] + 1, sub[1] + 1, sub[2], sub[3])
            elif best[1] == 1:
                cur[j] = (dele[0] + 1, dele[1], dele[2] + 1, dele[3])
            else:
                cur[j] = (ins[0] + 1, ins[1], ins[2], ins[3] + 1)
        prev = cur
    _, s, d, ins_ = prev[m]
    return s, d, ins_


@dataclass(frozen=True)
class CerItem:
    item_id: str
    n: int
    substitutions: int
    deletions: int
    insertions: int

    @property
    def errors(self) -> int:
        return self.substitutions + self.deletions + self.insertions

    @property
    def cer(self) -> float | None:
        return None if self.n == 0 else self.errors / self.n


@dataclass
class CerReport:
    items: list[CerItem] = field(default_factory=list)

    def add(self, item_id: str, ref: str, hyp: str) -> CerItem:
        s, d, i = edit_ops(ref, hyp)
        it = CerItem(item_id, len(ref), s, d, i)
        self.items.append(it)
        return it

    @property
    def scored(self) -> list[CerItem]:
        return [i for i in self.items if i.n > 0]

    @property
    def empty_reference(self) -> list[CerItem]:
        return [i for i in self.items if i.n == 0]

    def micro_cer(self) -> float | None:
        n = sum(i.n for i in self.scored)
        return None if n == 0 else sum(i.errors for i in self.scored) / n

    def to_json(self) -> dict[str, object]:
        return {
            "metric": "strict_cer_codepoint",
            "sample_count": len(self.scored),
            "micro_cer": self.micro_cer(),
            "reference_chars": sum(i.n for i in self.scored),
            "empty_reference": {
                "count": len(self.empty_reference),
                "insertions": sum(i.insertions for i in self.empty_reference),
            },
            "items": [
                {
                    "id": i.item_id,
                    "n": i.n,
                    "S": i.substitutions,
                    "D": i.deletions,
                    "I": i.insertions,
                    "cer": i.cer,
                }
                for i in self.items
            ],
        }
