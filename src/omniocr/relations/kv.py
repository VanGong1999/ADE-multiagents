"""Key-value matching (FR-18.2).

Inline pairs (``发票号码：12345678``) split at the first label separator into key and value spans of the
same line. Stand-alone keys (a label line, or a line that ends in a separator) are matched to value lines
with a min-cost assignment that includes an explicit "unmatched" option per key, so a key without a
plausible value stays unmatched instead of taking the nearest text. Costs use geometry only: same-row
values to the right, or values below with horizontal overlap, normalised by line height; lines that are
themselves keys, sit in tables, or are farther than the reach limit are not candidates. A key whose best
and second-best costs are within ``AMBIGUITY_MARGIN`` is reported ambiguous with both candidates rather
than resolved. Keys whose schema cardinality is ``many`` take the stacked lines directly below the match."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import Atom, DocumentRevision

SEP = re.compile(r"[:：]")
MAX_LABEL_CHARS = 24
REACH_LINES = 3.0
UNMATCHED_COST = 6.0
AMBIGUITY_MARGIN = 0.15
MAX_KEYS = 300
MAX_VALUES = 600
INF = 1e9


@dataclass(frozen=True)
class KVPair:
    key_atom: str
    key_span: tuple[int, int]
    value_atom: str
    value_span: tuple[int, int]
    key_text: str
    value_text: str
    rule: str
    cost: float | None = None


@dataclass
class KVResult:
    pairs: list[KVPair] = field(default_factory=list)
    unmatched_keys: list[str] = field(default_factory=list)
    ambiguous: list[dict[str, Any]] = field(default_factory=list)


def _box(a: Atom) -> tuple[float, float, float, float] | None:
    if not a.polygon:
        return None
    xs = [p[0] for p in a.polygon]
    ys = [p[1] for p in a.polygon]
    return min(xs), min(ys), max(xs), max(ys)


def _label_like(text: str) -> bool:
    t = text.strip()
    if not t or len(t) > MAX_LABEL_CHARS:
        return False
    digits = sum(ch.isdigit() for ch in t)
    return digits <= len(t) // 3


def hungarian(cost: list[list[float]]) -> list[int]:
    """Min-cost assignment of rows to columns (rows <= cols); returns the column per row."""
    n, m = len(cost), len(cost[0]) if cost else 0
    if n == 0:
        return []
    if n > m:
        raise ValueError("more rows than columns")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    p, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def _pair_cost(k: tuple[float, float, float, float], v: tuple[float, float, float, float]) -> float:
    h = max(1.0, k[3] - k[1])
    vy = min(k[3], v[3]) - max(k[1], v[1])
    if v[0] >= k[2] - 2 and vy >= 0.5 * min(h, v[3] - v[1]):  # same row, to the right
        dx = (v[0] - k[2]) / h
        return dx if dx <= 4 * REACH_LINES else INF
    hx = min(k[2], v[2]) - max(k[0], v[0])
    if v[1] >= k[3] - 2 and hx > 0:  # below, overlapping columns
        dy = (v[1] - k[3]) / h
        return 1.0 + dy if dy <= REACH_LINES else INF
    return INF


def match(rev: DocumentRevision, labels: set[str] | None = None, many: set[str] | None = None) -> KVResult:
    """``labels`` are schema aliases recognised as stand-alone keys even without a separator; ``many`` are
    aliases whose cardinality allows a stacked list of values."""
    labels = {lab.strip() for lab in (labels or set()) if lab.strip()}
    many = many or set()
    res = KVResult()
    for page in rev.pages:
        in_table = {a.atom_id for a in page.atoms if a.kind in ("cell", "table")}
        lines = [a for a in page.atoms if a.kind == "line" and a.parent_id not in in_table]
        keys: list[tuple[Atom, str]] = []
        values: list[Atom] = []
        for a in lines:
            text = a.text
            m = SEP.search(text)
            if m and _label_like(text[: m.start()]) and text[m.end() :].strip():
                lead = len(text[m.end() :]) - len(text[m.end() :].lstrip())
                res.pairs.append(
                    KVPair(
                        a.atom_id,
                        (0, m.start()),
                        a.atom_id,
                        (m.end() + lead, len(text.rstrip())),
                        text[: m.start()].strip(),
                        text[m.end() :].strip(),
                        "inline_separator",
                    )
                )
                continue
            stripped = SEP.sub("", text).strip()
            if (m and m.end() == len(text.rstrip()) and _label_like(stripped)) or stripped in labels:
                keys.append((a, stripped))
            else:
                values.append(a)
        keys, values = keys[:MAX_KEYS], values[:MAX_VALUES]
        if not keys:
            continue
        kb = [_box(k) for k, _ in keys]
        vb = [_box(v) for v in values]
        nv = len(values)
        cost = []
        for i in range(len(keys)):
            ki = kb[i]
            row = []
            for j in range(nv):
                vj = vb[j]
                row.append(_pair_cost(ki, vj) if ki is not None and vj is not None else INF)
            row += [UNMATCHED_COST if r == i else INF for r in range(len(keys))]  # one dummy per key
            cost.append(row)
        assign = hungarian(cost)
        taken: set[int] = set()
        for i, j in enumerate(assign):
            k_atom, k_text = keys[i]
            finite = sorted((c, jj) for jj, c in enumerate(cost[i][:nv]) if c < INF)
            if j >= nv or cost[i][j] >= INF:
                res.unmatched_keys.append(k_atom.atom_id)
                continue
            if len(finite) > 1 and finite[1][0] - finite[0][0] < AMBIGUITY_MARGIN:
                res.ambiguous.append(
                    {
                        "key_atom": k_atom.atom_id,
                        "candidates": [values[jj].atom_id for _, jj in finite[:2]],
                        "costs": [round(c, 3) for c, _ in finite[:2]],
                    }
                )
                continue
            chosen = [j]
            if k_text in many:
                vbox = vb[j]
                for jj in sorted(range(nv), key=lambda x: (vb[x] or (0, 0, 0, 0))[1]):
                    b = vb[jj]
                    if jj in chosen or b is None or vbox is None or jj in taken:
                        continue
                    h = max(1.0, vbox[3] - vbox[1])
                    if 0 <= b[1] - vbox[3] <= 0.8 * h and abs(b[0] - vbox[0]) <= h:
                        chosen.append(jj)
                        vbox = b
            for jj in chosen:
                taken.add(jj)
                v = values[jj]
                res.pairs.append(
                    KVPair(
                        k_atom.atom_id,
                        (0, len(k_atom.text)),
                        v.atom_id,
                        (0, len(v.text)),
                        k_text,
                        v.text.strip(),
                        "assignment" if jj == j else "assignment_list",
                        round(cost[i][j], 3),
                    )
                )
    return res
