"""Structure and localization metrics (FR-20.2): TEDS / TEDS-S on table trees, cell exact match, one-to-one
box matching (P/R/F1 at an IoU threshold), reading order over matched lines and grounded field P/R.

Every metric reports its denominators; an empty denominator gives ``None`` (never 0 or 1), so a run with
no tables or no truth boxes cannot look perfect or broken."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from omniocr.evaluation.cer import edit_ops
from omniocr.relations.kv import hungarian

Box = tuple[float, float, float, float]


# ---------------------------------------------------------------- tables


@dataclass
class Node:
    tag: str  # "table" | "tr" | "td"
    span: tuple[int, int] = (1, 1)
    text: str = ""
    children: list[Node] = field(default_factory=list)


def table_tree(cells: Sequence[dict[str, Any]]) -> Node:
    """HTML-like tree (PubTabNet TEDS): one ``tr`` per start row, cells by column, spans on ``td``."""
    rows: dict[int, list[dict[str, Any]]] = {}
    for c in cells:
        rows.setdefault(int(c["row"]), []).append(c)
    root = Node("table")
    for r in sorted(rows):
        tr = Node("tr")
        for c in sorted(rows[r], key=lambda c: int(c["col"])):
            span = (int(c.get("row_span") or 1), int(c.get("col_span") or 1))
            tr.children.append(Node("td", span, " ".join(str(c.get("text") or "").split())))
        root.children.append(tr)
    return root


def _size(n: Node) -> int:
    return 1 + sum(_size(c) for c in n.children)


def _postorder(root: Node) -> tuple[list[Node], list[int]]:
    """Nodes in post-order and, per node, the index of its leftmost leaf descendant."""
    nodes: list[Node] = []
    lml: list[int] = []

    def walk(n: Node) -> int:
        first = -1
        for c in n.children:
            leftmost = walk(c)
            if first < 0:
                first = leftmost
        nodes.append(n)
        lml.append(first if first >= 0 else len(nodes) - 1)
        return lml[-1]

    walk(root)
    return nodes, lml


def _rename(a: Node, b: Node, structure_only: bool) -> float:
    if a.tag != b.tag or a.span != b.span:
        return 1.0
    if a.tag != "td" or structure_only:
        return 0.0
    if not a.text and not b.text:
        return 0.0
    s, d, i = edit_ops(a.text, b.text)
    return (s + d + i) / max(len(a.text), len(b.text))


def tree_edit_distance(t1: Node, t2: Node, structure_only: bool = False) -> float:
    """Zhang-Shasha with unit insert/delete and TEDS rename costs (normalized text distance on cells)."""
    n1, l1 = _postorder(t1)
    n2, l2 = _postorder(t2)
    k1 = [i for i in range(len(n1)) if not any(l1[j] == l1[i] for j in range(i + 1, len(n1)))]
    k2 = [j for j in range(len(n2)) if not any(l2[k] == l2[j] for k in range(j + 1, len(n2)))]
    td = [[0.0] * len(n2) for _ in range(len(n1))]
    for i in k1:
        for j in k2:
            a0, b0 = l1[i], l2[j]
            m, n = i - a0 + 2, j - b0 + 2
            fd = [[0.0] * n for _ in range(m)]
            for x in range(1, m):
                fd[x][0] = fd[x - 1][0] + 1
            for y in range(1, n):
                fd[0][y] = fd[0][y - 1] + 1
            for x in range(1, m):
                for y in range(1, n):
                    ii, jj = a0 + x - 1, b0 + y - 1
                    if l1[ii] == a0 and l2[jj] == b0:
                        fd[x][y] = min(
                            fd[x - 1][y] + 1,
                            fd[x][y - 1] + 1,
                            fd[x - 1][y - 1] + _rename(n1[ii], n2[jj], structure_only),
                        )
                        td[ii][jj] = fd[x][y]
                    else:
                        p, q = l1[ii] - a0, l2[jj] - b0
                        fd[x][y] = min(fd[x - 1][y] + 1, fd[x][y - 1] + 1, fd[p][q] + td[ii][jj])
    return td[-1][-1]


MAX_TABLE_NODES = 2000


def teds(pred: Node | None, truth: Node, structure_only: bool = False) -> float | None:
    """1 - TED / max(|T1|, |T2|); a missing prediction scores 0. Trees above ``MAX_TABLE_NODES`` are not
    scored (``None``) rather than truncated."""
    if pred is None:
        return 0.0
    size = max(_size(pred), _size(truth))
    if size > MAX_TABLE_NODES:
        return None
    return 1.0 - tree_edit_distance(pred, truth, structure_only) / size


def cell_exact_match(pred: Sequence[dict[str, Any]], truth: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Truth cells whose (row, col, spans) exist in the prediction with the same whitespace-free text."""

    def key(c: dict[str, Any]) -> tuple[int, int, int, int]:
        return int(c["row"]), int(c["col"]), int(c.get("row_span") or 1), int(c.get("col_span") or 1)

    got = {key(c): "".join(str(c.get("text") or "").split()) for c in pred}
    hit = sum(1 for c in truth if got.get(key(c)) == "".join(str(c.get("text") or "").split()))
    return {"correct": hit, "truth_cells": len(truth), "em": hit / len(truth) if truth else None}


# ---------------------------------------------------------------- boxes and order


def iou(a: Box, b: Box) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def match_boxes(pred: Sequence[Box], truth: Sequence[Box], threshold: float = 0.5) -> list[tuple[int, int]]:
    """One-to-one (pred, truth) pairs maximizing total IoU, kept only at IoU >= threshold."""
    if not pred or not truth:
        return []
    flip = len(pred) > len(truth)
    rows, cols = (truth, pred) if flip else (pred, truth)
    cost = [[1.0 - iou(r, c) for c in cols] for r in rows]
    out = []
    for r, c in enumerate(hungarian(cost)):
        if c < 0 or cost[r][c] > 1.0 - threshold:
            continue
        out.append((c, r) if flip else (r, c))
    return sorted(out)


def prf(tp: int, n_pred: int, n_truth: int) -> dict[str, Any]:
    p = tp / n_pred if n_pred else None
    r = tp / n_truth if n_truth else None
    f = (
        2 * p * r / (p + r)
        if p is not None and r is not None and p + r > 0
        else (0.0 if p == 0 or r == 0 else None)
    )
    return {"tp": tp, "predicted": n_pred, "truth": n_truth, "precision": p, "recall": r, "f1": f}


def detection(pred: Sequence[Box], truth: Sequence[Box], threshold: float = 0.5) -> dict[str, Any]:
    return prf(len(match_boxes(pred, truth, threshold)), len(pred), len(truth)) | {"iou": threshold}


def reading_order(pairs: Sequence[tuple[int, int]]) -> dict[str, Any]:
    """Kendall tau distance between predicted and truth order over matched items: the share of discordant
    pairs (0 = same order). Fewer than two matched items have no order to compare."""
    n = len(pairs)
    if n < 2:
        return {"matched": n, "discordant": 0, "pairs": 0, "kendall_tau_distance": None}
    ordered = sorted(pairs)
    truth_rank = [t for _, t in ordered]
    disc = sum(1 for i in range(n) for j in range(i + 1, n) if truth_rank[i] > truth_rank[j])
    total = n * (n - 1) // 2
    return {"matched": n, "discordant": disc, "pairs": total, "kendall_tau_distance": disc / total}


def contains(outer: Box, inner: Box, slack: float = 2.0) -> bool:
    return (
        inner[0] >= outer[0] - slack
        and inner[1] >= outer[1] - slack
        and inner[2] <= outer[2] + slack
        and inner[3] <= outer[3] + slack
    )


def grounded(
    evidence: dict[str, list[Box]], truth: dict[str, list[Box]], threshold: float = 0.5
) -> dict[str, Any]:
    """Field-level grounding. A field's evidence is correct when every evidence box lies on a truth box
    for that field (inside it or IoU >= threshold). Precision over fields with evidence whose truth
    location is known, recall over fields whose truth location is known; evidence for a field without a
    known truth location is reported as unjudged, not as wrong."""
    with_ev = [k for k, v in evidence.items() if v]
    judged = [k for k in with_ev if truth.get(k)]
    ok = [
        k
        for k in judged
        if all(any(contains(t, b) or iou(t, b) >= threshold for t in truth[k]) for b in evidence[k])
    ]
    located = [k for k, v in truth.items() if v]
    return prf(len(ok), len(judged), len(located)) | {
        "wrong_location": sorted(set(judged) - set(ok)),
        "unjudged": len(with_ev) - len(judged),
    }
