"""Assemble the in-document relation graph for one revision (FR-18).

Containment mirrors the IR parent links; tables contribute header and continuation edges; key-value,
cross-reference and entity edges come from their matchers; extracted fields are attached by their
evidence atoms. Every edge is ``proposed`` - only a reviewer confirms. The report carries what was not
turned into an edge (unmatched keys, ambiguous pairs, unresolved references, rejected continuations,
name collisions) together with the consistency findings, so nothing is dropped silently."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omniocr.domain.ir import DocumentRevision
from omniocr.relations import consistency
from omniocr.relations.continuation import find_continuations
from omniocr.relations.entities import find_entities
from omniocr.relations.graph import Graph, GraphError, Node, node_id
from omniocr.relations.kv import match
from omniocr.relations.table_header import resolve_all
from omniocr.relations.xref import resolve_xrefs

BUILDER_VERSION = "relations@2"


@dataclass
class BuildReport:
    tables: list[dict[str, Any]] = field(default_factory=list)
    continuations: list[dict[str, Any]] = field(default_factory=list)
    unmatched_keys: list[str] = field(default_factory=list)
    ambiguous_pairs: list[dict[str, Any]] = field(default_factory=list)
    unresolved_refs: list[dict[str, Any]] = field(default_factory=list)
    name_collisions: list[list[str]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    findings: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "builder": BUILDER_VERSION,
            "tables": self.tables,
            "continuations": self.continuations,
            "unmatched_keys": self.unmatched_keys,
            "ambiguous_pairs": self.ambiguous_pairs,
            "unresolved_refs": self.unresolved_refs,
            "name_collisions": self.name_collisions,
            "skipped": self.skipped[:200],
            "findings": self.findings[:500],
        }


def _span(g: Graph, atom_id: str, page: int, start: int, end: int, text: str) -> str:
    return g.add_node(
        Node(
            node_id("span", f"{atom_id}#{start}-{end}"),
            "span",
            f"{atom_id}#{start}-{end}",
            page,
            text[:80],
            {"atom_id": atom_id, "start": start, "end": end},
        )
    ).node_id


def build_graph(
    rev: DocumentRevision,
    tenant_id: str,
    fields: list[dict[str, Any]] | None = None,
    roles: dict[str, str | None] | None = None,
    kv_labels: set[str] | None = None,
    kv_many: set[str] | None = None,
    collection: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[Graph, BuildReport]:
    g = Graph(tenant_id, rev.document_id, rev.revision)
    rep = BuildReport()
    atoms = rev.atom_index()

    def edge(kind: str, src: str, dst: str, rule: str, **kw: Any) -> None:
        try:
            g.add_edge(kind, src, dst, rule, **kw)
        except GraphError as exc:
            rep.skipped.append({"code": exc.code, "detail": exc.detail})

    for p in rev.pages:
        g.add_node(
            Node(
                node_id("page", str(p.page_index)),
                "page",
                str(p.page_index),
                p.page_index,
                p.printed_label or "",
                {"printed_label": p.printed_label},
            )
        )
    for a in atoms.values():
        attrs: dict[str, Any] = {"atom_kind": a.kind}
        if a.kind in ("cell", "table"):
            attrs.update(
                {k: a.attributes.get(k) for k in ("row", "col", "row_span", "col_span", "rows", "cols")}
            )
            attrs["table"] = a.parent_id if a.kind == "cell" else a.atom_id
        g.add_node(Node(node_id("atom", a.atom_id), "atom", a.atom_id, a.page_index, a.text[:80], attrs))
    for a in sorted(atoms.values(), key=lambda x: (x.page_index, x.reading_order)):
        parent = node_id("atom", a.parent_id) if a.parent_id in atoms else node_id("page", str(a.page_index))
        edge("contains", parent, node_id("atom", a.atom_id), "ir_parent")

    models = resolve_all(rev.pages)
    for m in models:
        rep.tables.append(m.to_json())
        for c in m.cells.values():
            if c.role != "header" or not c.text.strip():
                continue
            for d in m.cells.values():
                if (
                    d.role == "data"
                    and c.col <= d.col
                    and d.col + d.col_span <= c.col + c.col_span
                    and d.row >= m.header_rows
                ):
                    edge(
                        "header_of",
                        node_id("atom", c.atom_id),
                        node_id("atom", d.atom_id),
                        "table_header",
                        evidence=(c.atom_id, d.atom_id),
                        features={"unit": d.unit, "path": list(d.header_path)},
                    )
    for dec in find_continuations(rev, models):
        rep.continuations.append(
            {
                "src": dec.src,
                "dst": dec.dst,
                "linked": dec.linked,
                "features": dec.features,
                "reasons": dec.reasons,
            }
        )
        if dec.linked:
            edge(
                "continues",
                node_id("atom", dec.src),
                node_id("atom", dec.dst),
                "table_continuation",
                evidence=(dec.src, dec.dst),
                features=dec.features,
            )

    kv = match(rev, kv_labels, kv_many)
    for pair in kv.pairs:
        ka, va = atoms[pair.key_atom], atoms[pair.value_atom]
        ks = _span(g, ka.atom_id, ka.page_index, *pair.key_span, pair.key_text)
        vs = _span(g, va.atom_id, va.page_index, *pair.value_span, pair.value_text)
        edge(
            "key_value",
            ks,
            vs,
            pair.rule,
            evidence=(ka.atom_id, va.atom_id),
            features={"cost": pair.cost, "key": pair.key_text},
        )
    rep.unmatched_keys = kv.unmatched_keys
    rep.ambiguous_pairs = kv.ambiguous

    labels = {p.page_index: p.printed_label for p in rev.pages if p.printed_label}
    xr = resolve_xrefs(rev, collection, labels)
    seen_keys: set[str] = set()
    for s in xr.sections:
        if s.key in seen_keys:
            rep.skipped.append({"code": "DUPLICATE_SECTION_KEY", "detail": f"{s.key} at {s.atom_id}"})
            continue
        seen_keys.add(s.key)
        sid = g.add_node(
            Node(
                node_id("section", s.key),
                "section",
                s.key,
                s.page_index,
                s.title[:80],
                {"atom_id": s.atom_id, "level": s.level},
            )
        ).node_id
        edge("contains", node_id("page", str(s.page_index)), sid, "section_heading", evidence=(s.atom_id,))
    fn_used: set[str] = set()
    for r in xr.references:
        a = atoms[r.atom_id]
        if r.status != "resolved" and r.kind != "external":
            rep.unresolved_refs.append(
                {"atom_id": r.atom_id, "key": r.key, "status": r.status, "targets": list(r.targets)}
            )
            continue
        src = _span(g, a.atom_id, a.page_index, *r.span, a.text[r.span[0] : r.span[1]])
        if r.kind == "section":
            edge("refers_to", src, node_id("section", r.key), "xref_section", evidence=(a.atom_id,))
        elif r.kind == "page":
            edge(
                "refers_to",
                src,
                node_id("page", r.targets[0]),
                "xref_page",
                evidence=(a.atom_id,),
                reasons=r.reasons,
            )
        elif r.kind == "footnote":
            fn = r.targets[0]
            if fn in fn_used:
                continue
            fn_used.add(fn)
            edge("footnote_of", node_id("atom", fn), src, "footnote_mark", evidence=(fn, a.atom_id))
        else:
            ext = g.add_node(
                Node(
                    node_id("external", r.key),
                    "external",
                    r.key,
                    None,
                    r.key,
                    {"status": r.status, "targets": list(r.targets)},
                )
            ).node_id
            edge(
                "refers_to",
                src,
                ext,
                "xref_external",
                evidence=(a.atom_id,),
                reasons=r.reasons + (r.status.upper(),),
            )

    for f in fields or []:
        if not f.get("evidence"):
            continue
        fid = g.add_node(
            Node(
                node_id("field", f["name"]),
                "field",
                f["name"],
                None,
                f["name"],
                {"normalized": f.get("normalized"), "disposition": f.get("disposition")},
            )
        ).node_id
        for ev in f.get("evidence") or []:
            if node_id("atom", ev["atom_id"]) in g.nodes:
                edge(
                    "evidence_of",
                    node_id("atom", ev["atom_id"]),
                    fid,
                    "field_evidence",
                    evidence=(ev["atom_id"],),
                )
    ents = find_entities(rev, fields or [], roles or {})
    for mnt in ents.mentions:
        eid = g.add_node(
            Node(
                node_id("entity", mnt.mention_id),
                "entity",
                mnt.mention_id,
                None,
                mnt.text[:80],
                {"entity_kind": mnt.kind, "identifier": mnt.identifier, "role": mnt.role},
            )
        ).node_id
        src = node_id("field", mnt.field_path) if mnt.field_path else node_id("atom", mnt.atom_ids[0])
        edge("mention_of", src, eid, "entity_mention", evidence=mnt.atom_ids)
    for a_id, b_id, basis in ents.same_as:
        edge("same_as", node_id("entity", a_id), node_id("entity", b_id), basis)
    rep.name_collisions = [list(x) for x in ents.name_collisions]

    lens = {a.atom_id: len(a.text) for a in atoms.values()}
    rep.findings = [f.to_json() for f in consistency.check(g, lens)]
    return g, rep
