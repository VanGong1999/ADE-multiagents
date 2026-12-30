"""Graph consistency checks and invalidation (FR-18.7).

Seven checks, each with a severity and the repair the reviewer is offered: orphan nodes, cardinality
violations against the edge registry, spans that do not fit their atom, header edges that point outside
the header's columns, containment cycles, one evidence span feeding fields with different values, and
any reference to another tenant. Rejected and stale edges do not count. ``invalidate`` marks every
edge touching a changed atom (or a span of it) ``stale`` instead of deleting it, so history stays."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from omniocr.relations.graph import EDGE_REGISTRY, Edge, Graph

LIVE = ("proposed", "confirmed")


@dataclass(frozen=True)
class Finding:
    check: str
    severity: str  # error | warning
    repair: str
    subject: str
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "severity": self.severity,
            "repair": self.repair,
            "subject": self.subject,
            "detail": self.detail,
        }


def _live(g: Graph) -> list[Edge]:
    return [e for e in g.edges.values() if e.status in LIVE]


def check(g: Graph, atom_text_len: dict[str, int] | None = None) -> list[Finding]:
    out: list[Finding] = []
    live = _live(g)
    touched = {e.src for e in live} | {e.dst for e in live}
    for n in g.nodes.values():
        if n.kind != "page" and n.node_id not in touched:
            out.append(Finding("orphan", "warning", "connect_or_remove", n.node_id))
    outs: dict[tuple[str, str], int] = {}
    ins: dict[tuple[str, str], int] = {}
    for e in live:
        outs[(e.kind, e.src)] = outs.get((e.kind, e.src), 0) + 1
        ins[(e.kind, e.dst)] = ins.get((e.kind, e.dst), 0) + 1
    for (kind, nid), n_out in sorted(outs.items()):
        lim = EDGE_REGISTRY[kind].max_out
        if lim is not None and n_out > lim:
            out.append(
                Finding("cardinality", "error", "reject_extra_edges", nid, f"{kind} out {n_out}>{lim}")
            )
    for (kind, nid), n_in in sorted(ins.items()):
        lim = EDGE_REGISTRY[kind].max_in
        if lim is not None and n_in > lim:
            out.append(Finding("cardinality", "error", "reject_extra_edges", nid, f"{kind} in {n_in}>{lim}"))
    lens = atom_text_len or {}
    for n in g.nodes.values():
        if n.kind != "span":
            continue
        a, s, e_ = n.attrs.get("atom_id"), n.attrs.get("start"), n.attrs.get("end")
        size = lens.get(str(a)) if a is not None else None
        if not isinstance(s, int) or not isinstance(e_, int) or size is None or not 0 <= s < e_ <= size:
            out.append(Finding("illegal_span", "error", "remove_span", n.node_id, f"{a}[{s}:{e_}] of {size}"))
    for e in live:
        if e.kind != "header_of":
            continue
        h, d = g.nodes[e.src].attrs, g.nodes[e.dst].attrs
        try:
            ds = int(d.get("col_span") or 1)
            hc, hs, dc = int(h["col"]), int(h.get("col_span") or 1), int(d["col"])
        except (KeyError, TypeError, ValueError):
            out.append(Finding("header_mismatch", "error", "reject_edge", e.edge_id, "cell position missing"))
            continue
        if not hc <= dc < dc + ds <= hc + hs or h.get("table") != d.get("table"):
            out.append(
                Finding(
                    "header_mismatch", "error", "reject_edge", e.edge_id, f"cols {dc}+{ds} not in {hc}+{hs}"
                )
            )
    parent: dict[str, str] = {}
    for e in live:
        if EDGE_REGISTRY[e.kind].structural:
            if e.dst in parent:
                out.append(
                    Finding("containment_cycle", "error", "reject_edge", e.edge_id, "multiple containers")
                )
            parent[e.dst] = e.src
    for start in parent:
        seen = {start}
        cur = parent.get(start)
        while cur is not None:
            if cur in seen:
                out.append(Finding("containment_cycle", "error", "reject_edge", start))
                break
            seen.add(cur)
            cur = parent.get(cur)
    feeds: dict[str, list[str]] = {}
    for e in live:
        if e.kind == "evidence_of":
            feeds.setdefault(e.src, []).append(e.dst)
    for src, fields in sorted(feeds.items()):
        values = {
            str(g.nodes[f].attrs.get("normalized"))
            for f in fields
            if g.nodes[f].attrs.get("normalized") is not None
        }
        if len(values) > 1:
            out.append(
                Finding("conflicting_fields", "warning", "review_fields", src, ",".join(sorted(fields)))
            )
    for n in g.nodes.values():
        tenant = n.attrs.get("tenant_id")
        targets = n.attrs.get("targets") or []
        foreign = [t for t in targets if isinstance(t, str) and not t.startswith(f"{g.tenant_id}/")]
        if (tenant is not None and tenant != g.tenant_id) or foreign:
            out.append(Finding("cross_tenant", "error", "remove_node", n.node_id))
    return out


def invalidate(g: Graph, changed_atoms: set[str], reason: str = "ATOM_CHANGED") -> list[str]:
    """Mark edges whose endpoints or evidence touch ``changed_atoms`` stale; returns the edge ids."""
    hit_nodes = {
        n.node_id
        for n in g.nodes.values()
        if (n.kind == "atom" and n.ref in changed_atoms)
        or (n.kind == "span" and n.attrs.get("atom_id") in changed_atoms)
    }
    stale = []
    for e in list(g.edges.values()):
        if e.status == "stale":
            continue
        if e.src in hit_nodes or e.dst in hit_nodes or set(e.evidence) & changed_atoms:
            g.set_status(e.edge_id, "stale", reason)
            stale.append(e.edge_id)
    return sorted(stale)
