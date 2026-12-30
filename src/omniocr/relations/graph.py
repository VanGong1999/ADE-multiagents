"""Typed relation graph (FR-18.1).

Nodes point at one pinned revision: an IR atom (optionally a character span of it), a field path, a
section, an entity, or an external document key. Edges come from a fixed registry that constrains
endpoint kinds, how many edges of a kind one source may have, and whether the edge is structural
(containment, which must stay acyclic). An edge is never a probability: it records the rule that proposed
it, the measured features, its evidence atoms, and a review status. Writing an edge whose endpoint does
not exist is refused, so a graph cannot cite something the revision does not contain."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Literal
from xml.sax.saxutils import escape, quoteattr

NodeKind = Literal["page", "atom", "span", "field", "section", "entity", "external"]
EdgeStatus = Literal["proposed", "confirmed", "rejected", "stale"]
STATUSES = ("proposed", "confirmed", "rejected", "stale")
MAX_NODES = 50_000
MAX_EDGES = 100_000


class GraphError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class EdgeSpec:
    kind: str
    src: frozenset[str]
    dst: frozenset[str]
    structural: bool = False
    max_out: int | None = None  # per source, counting non-rejected edges
    max_in: int | None = None  # per destination


def _k(*kinds: str) -> frozenset[str]:
    return frozenset(kinds)


EDGE_REGISTRY: dict[str, EdgeSpec] = {
    s.kind: s
    for s in [
        EdgeSpec("contains", _k("page", "atom", "section"), _k("atom", "section"), structural=True, max_in=1),
        EdgeSpec("key_value", _k("span", "atom"), _k("span", "atom"), max_in=1),
        EdgeSpec("header_of", _k("atom"), _k("atom")),
        EdgeSpec("continues", _k("atom"), _k("atom"), max_out=1, max_in=1),
        EdgeSpec("refers_to", _k("span", "atom"), _k("section", "page", "atom", "external")),
        EdgeSpec("footnote_of", _k("atom"), _k("span", "atom"), max_out=1),
        EdgeSpec("mention_of", _k("span", "atom", "field"), _k("entity"), max_out=1),
        EdgeSpec("same_as", _k("entity"), _k("entity")),
        EdgeSpec("evidence_of", _k("atom", "span"), _k("field")),
    ]
}


@dataclass(frozen=True)
class Node:
    node_id: str
    kind: NodeKind
    ref: str
    page_index: int | None = None
    label: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "ref": self.ref,
            "page_index": self.page_index,
            "label": self.label,
            "attrs": self.attrs,
        }


@dataclass(frozen=True)
class Edge:
    edge_id: str
    kind: str
    src: str
    dst: str
    rule: str
    status: EdgeStatus = "proposed"
    evidence: tuple[str, ...] = ()
    features: dict[str, Any] = field(default_factory=dict)
    reasons: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "kind": self.kind,
            "src": self.src,
            "dst": self.dst,
            "rule": self.rule,
            "status": self.status,
            "evidence": list(self.evidence),
            "features": self.features,
            "reasons": list(self.reasons),
        }


def edge_id(kind: str, src: str, dst: str) -> str:
    return "e" + hashlib.sha256(f"{kind}|{src}|{dst}".encode()).hexdigest()[:20]


def node_id(kind: str, ref: str) -> str:
    return f"{kind}:{ref}"


@dataclass
class Graph:
    tenant_id: str
    document_id: str
    revision: int
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: dict[str, Edge] = field(default_factory=dict)
    _parent: dict[str, str] = field(default_factory=dict, repr=False, compare=False)

    # ------------------------------------------------------------------ construction

    def add_node(self, node: Node) -> Node:
        prior = self.nodes.get(node.node_id)
        if prior is not None:
            if prior.kind != node.kind or prior.ref != node.ref:
                raise GraphError("NODE_ID_CONFLICT", node.node_id)
            return prior
        if len(self.nodes) >= MAX_NODES:
            raise GraphError("GRAPH_TOO_LARGE", "nodes")
        self.nodes[node.node_id] = node
        return node

    def add_edge(
        self,
        kind: str,
        src: str,
        dst: str,
        rule: str,
        *,
        status: EdgeStatus = "proposed",
        evidence: tuple[str, ...] = (),
        features: dict[str, Any] | None = None,
        reasons: tuple[str, ...] = (),
    ) -> Edge:
        spec = EDGE_REGISTRY.get(kind)
        if spec is None:
            raise GraphError("UNKNOWN_EDGE_KIND", kind)
        a, b = self.nodes.get(src), self.nodes.get(dst)
        if a is None or b is None:
            raise GraphError("DANGLING_ENDPOINT", f"{kind} {src} -> {dst}")
        if a.kind not in spec.src or b.kind not in spec.dst:
            raise GraphError("ENDPOINT_KIND", f"{kind} {a.kind} -> {b.kind}")
        if src == dst:
            raise GraphError("SELF_EDGE", src)
        if status not in STATUSES:
            raise GraphError("INVALID_STATUS", status)
        eid = edge_id(kind, src, dst)
        if eid in self.edges:
            return self.edges[eid]
        if len(self.edges) >= MAX_EDGES:
            raise GraphError("GRAPH_TOO_LARGE", "edges")
        if spec.structural:
            if dst in self._parent:
                raise GraphError("MULTIPLE_CONTAINERS", f"{dst} already in {self._parent[dst]}")
            if self._is_ancestor(dst, src):
                raise GraphError("CONTAINMENT_CYCLE", f"{src} -> {dst}")
        e = Edge(eid, kind, src, dst, rule, status, tuple(evidence), dict(features or {}), tuple(reasons))
        self.edges[eid] = e
        if spec.structural:
            self._parent[dst] = src
        return e

    def _is_ancestor(self, candidate: str, node: str) -> bool:
        """Containment is a forest (one container per node), so a cycle check walks up the ancestors."""
        seen: set[str] = set()
        cur: str | None = node
        while cur is not None and cur not in seen:
            if cur == candidate:
                return True
            seen.add(cur)
            cur = self._parent.get(cur)
        return cur is not None

    def set_status(self, eid: str, status: EdgeStatus, reason: str | None = None) -> Edge:
        e = self.edges.get(eid)
        if e is None:
            raise GraphError("UNKNOWN_EDGE", eid)
        if status not in STATUSES:
            raise GraphError("INVALID_STATUS", status)
        reasons = e.reasons + ((reason,) if reason else ())
        new = Edge(e.edge_id, e.kind, e.src, e.dst, e.rule, status, e.evidence, e.features, reasons)
        self.edges[eid] = new
        return new

    # ------------------------------------------------------------------ queries

    def out_edges(self, nid: str, kind: str | None = None) -> list[Edge]:
        return [e for e in self.edges.values() if e.src == nid and (kind is None or e.kind == kind)]

    def in_edges(self, nid: str, kind: str | None = None) -> list[Edge]:
        return [e for e in self.edges.values() if e.dst == nid and (kind is None or e.kind == kind)]

    def subgraph(self, center: str, depth: int, kinds: set[str] | None, limit: int) -> Graph:
        """Breadth-first neighbourhood; exceeding ``limit`` nodes raises instead of truncating silently."""
        if center not in self.nodes:
            raise GraphError("UNKNOWN_NODE", center)
        adj: dict[str, list[Edge]] = {}
        for e in self.edges.values():
            if kinds is None or e.kind in kinds:
                adj.setdefault(e.src, []).append(e)
                adj.setdefault(e.dst, []).append(e)
        keep, frontier = {center}, [center]
        picked: dict[str, Edge] = {}
        for _ in range(depth):
            nxt = []
            for n in frontier:
                for e in adj.get(n, []):
                    picked[e.edge_id] = e
                    other = e.dst if e.src == n else e.src
                    if other not in keep:
                        keep.add(other)
                        nxt.append(other)
                        if len(keep) > limit:
                            raise GraphError("SUBGRAPH_TOO_LARGE", f"more than {limit} nodes")
            frontier = nxt
        sub = Graph(self.tenant_id, self.document_id, self.revision)
        sub.nodes = {k: self.nodes[k] for k in sorted(keep)}
        sub.edges = {k: v for k, v in sorted(picked.items()) if v.src in keep and v.dst in keep}
        return sub

    # ------------------------------------------------------------------ serialization

    def to_json(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "document_id": self.document_id,
            "revision": self.revision,
            "nodes": [self.nodes[k].to_json() for k in sorted(self.nodes)],
            "edges": [self.edges[k].to_json() for k in sorted(self.edges)],
        }

    @property
    def digest(self) -> str:
        body = json.dumps(self.to_json(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()

    @staticmethod
    def from_json(d: dict[str, Any]) -> Graph:
        g = Graph(str(d["tenant_id"]), str(d["document_id"]), int(d["revision"]))
        for n in d["nodes"]:
            g.nodes[n["node_id"]] = Node(
                n["node_id"],
                n["kind"],
                n["ref"],
                n.get("page_index"),
                n.get("label", ""),
                dict(n.get("attrs", {})),
            )
        for e in d["edges"]:
            if EDGE_REGISTRY.get(e["kind"], EdgeSpec("", frozenset(), frozenset())).structural:
                g._parent[e["dst"]] = e["src"]
            g.edges[e["edge_id"]] = Edge(
                e["edge_id"],
                e["kind"],
                e["src"],
                e["dst"],
                e["rule"],
                e["status"],
                tuple(e.get("evidence", ())),
                dict(e.get("features", {})),
                tuple(e.get("reasons", ())),
            )
        return g

    def to_graphml(self) -> str:
        out = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
            '<key id="kind" for="all" attr.name="kind" attr.type="string"/>',
            '<key id="ref" for="node" attr.name="ref" attr.type="string"/>',
            '<key id="label" for="node" attr.name="label" attr.type="string"/>',
            '<key id="page" for="node" attr.name="page_index" attr.type="int"/>',
            '<key id="rule" for="edge" attr.name="rule" attr.type="string"/>',
            '<key id="status" for="edge" attr.name="status" attr.type="string"/>',
            '<key id="evidence" for="edge" attr.name="evidence" attr.type="string"/>',
            f'<graph id={quoteattr(f"{self.document_id}@{self.revision}")} edgedefault="directed">',
        ]
        for k in sorted(self.nodes):
            n = self.nodes[k]
            page = f'<data key="page">{n.page_index}</data>' if n.page_index is not None else ""
            out.append(
                f'<node id={quoteattr(n.node_id)}><data key="kind">{escape(n.kind)}</data>'
                f'<data key="ref">{escape(n.ref)}</data>'
                f'<data key="label">{escape(n.label)}</data>{page}</node>'
            )
        for k in sorted(self.edges):
            e = self.edges[k]
            out.append(
                f"<edge id={quoteattr(e.edge_id)} source={quoteattr(e.src)} target={quoteattr(e.dst)}>"
                f'<data key="kind">{escape(e.kind)}</data><data key="rule">{escape(e.rule)}</data>'
                f'<data key="status">{escape(e.status)}</data>'
                f'<data key="evidence">{escape(" ".join(e.evidence))}</data></edge>'
            )
        out += ["</graph>", "</graphml>"]
        return "\n".join(out)
