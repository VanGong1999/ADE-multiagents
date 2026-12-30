"""Graph revisions: build at commit, scoped reads, reviewed edits (FR-18.1, FR-18.7).

Graph revision 1 is built inside the finalize transaction from the committed document revision. A
reviewer edit (confirm / reject / connect) is applied to a copy of the current graph revision, re-checked
for invariants and consistency, and written as the next graph revision under the caller's If-Match
digest; a concurrent edit loses on the unique key and gets a conflict instead of overwriting. Reads apply
the same sensitive-kind redaction as evidence reads, dropping redacted atoms, their spans and every edge
that touches or cites them."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.ir import DocumentRevision
from omniocr.exports.projection import SENSITIVE_KINDS
from omniocr.identity.service import AuthError, authorize
from omniocr.intake.retention import document_live
from omniocr.relations import consistency
from omniocr.relations.builder import BUILDER_VERSION, build_graph
from omniocr.relations.graph import EDGE_REGISTRY, Graph, GraphError
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, Document, GraphRevisionRow, RevisionRow
from omniocr.storage.repo import Repo

MAX_OPS = 200
MAX_SUBGRAPH_NODES = 2_000
MAX_DEPTH = 4


class StoreError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 422) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.status = code, detail, status


class EdgeOp(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op: Literal["confirm", "reject", "connect"]
    edge_id: str | None = Field(default=None, max_length=40)
    kind: str | None = Field(default=None, max_length=32)
    src: str | None = Field(default=None, max_length=300)
    dst: str | None = Field(default=None, max_length=300)
    reason: str | None = Field(default=None, max_length=200)


class EditBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ops: list[EdgeOp] = Field(min_length=1, max_length=MAX_OPS)


def roles_of(fields: list[dict[str, Any]]) -> dict[str, str | None]:
    return {str(f.get("schema_path") or f["name"]): f.get("role") for f in fields}


def build_initial(
    s: Session,
    tenant_id: str,
    workspace_id: str,
    rev: DocumentRevision,
    fields: list[dict[str, Any]],
    actor: str,
) -> GraphRevisionRow:
    try:
        g, rep = build_graph(rev, tenant_id, fields, roles_of(fields))
        report = rep.to_json()
    except GraphError as exc:
        g = Graph(tenant_id, rev.document_id, rev.revision)
        report = {"builder": BUILDER_VERSION, "error": exc.code, "detail": exc.detail[:200]}
    row = GraphRevisionRow(
        id=new_id("grv"),
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        document_id=rev.document_id,
        revision=rev.revision,
        graph_revision=1,
        parent_graph_revision=None,
        builder=BUILDER_VERSION,
        digest=g.digest,
        graph=g.to_json(),
        report=report,
        created_by=actor[:40],
    )
    s.add(row)
    return row


def _hidden_atoms(ir: dict[str, Any], hidden_kinds: frozenset[str]) -> set[str]:
    atoms = [a for p in ir["document"]["pages"] for a in p["atoms"]]
    hidden = {a["atom_id"] for a in atoms if a["kind"] in hidden_kinds}
    grew = bool(hidden)
    while grew:
        grew = False
        for a in atoms:
            if a["atom_id"] not in hidden and a.get("parent_id") in hidden:
                hidden.add(a["atom_id"])
                grew = True
    return hidden


def redact_graph(g: Graph, hidden: set[str]) -> tuple[Graph, int]:
    if not hidden:
        return g, 0
    drop = {
        n.node_id
        for n in g.nodes.values()
        if (n.kind == "atom" and n.ref in hidden) or (n.kind == "span" and n.attrs.get("atom_id") in hidden)
    }
    out = Graph(g.tenant_id, g.document_id, g.revision)
    out.nodes = {k: v for k, v in g.nodes.items() if k not in drop}
    out.edges = {
        k: e
        for k, e in g.edges.items()
        if e.src not in drop and e.dst not in drop and not (set(e.evidence) & hidden)
    }
    return out, len(drop)


@dataclass
class Loaded:
    row: GraphRevisionRow
    graph: Graph
    hidden: set[str]
    atom_lens: dict[str, int]


class GraphStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def _hidden_kinds(self, scope: TenantScope) -> frozenset[str]:
        try:
            authorize(scope, "evidence:sensitive")
        except AuthError:
            return SENSITIVE_KINDS
        return frozenset()

    def _load(self, s: Session, scope: TenantScope, document_id: str, revision: int | None) -> Loaded:
        repo = Repo(s, scope)
        if repo.get(Document, document_id) is None or not document_live(s, scope.tenant_id, document_id):
            raise StoreError("NOT_FOUND", "document", 404)
        rq = repo.select(RevisionRow).where(RevisionRow.document_id == document_id)
        rq = (
            rq.where(RevisionRow.revision == revision)
            if revision
            else rq.order_by(RevisionRow.revision.desc()).limit(1)
        )
        rev = s.execute(rq).scalars().first()
        if rev is None:
            raise StoreError("NOT_FOUND", "revision", 404)
        row = (
            s.execute(
                repo.select(GraphRevisionRow)
                .where(GraphRevisionRow.document_id == document_id, GraphRevisionRow.revision == rev.revision)
                .order_by(GraphRevisionRow.graph_revision.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if row is None:
            raise StoreError("NOT_FOUND", "graph", 404)
        lens = {
            a["atom_id"]: len(a.get("text") or "") for p in rev.ir["document"]["pages"] for a in p["atoms"]
        }
        return Loaded(row, Graph.from_json(row.graph), _hidden_atoms(rev.ir, self._hidden_kinds(scope)), lens)

    def _view(self, ld: Loaded) -> dict[str, Any]:
        return {
            "document_id": ld.row.document_id,
            "revision": ld.row.revision,
            "graph_revision": ld.row.graph_revision,
            "parent_graph_revision": ld.row.parent_graph_revision,
            "builder": ld.row.builder,
            "digest": ld.row.digest,
        }

    def get(
        self, scope: TenantScope, document_id: str, revision: int | None, *, tables_only: bool = False
    ) -> dict[str, Any]:
        authorize(scope, "graph:read")
        with self.db.tenant_session(scope) as s:
            ld = self._load(s, scope, document_id, revision)
            if tables_only:
                # Match full-report visibility. Never expose hidden header paths
                # through a summary, or turn stale machine proposals into approvals.
                if ld.hidden:
                    return self._view(ld) | {"redacted": True}
                report = ld.row.report or {}
                status = {(e.src, e.dst): e.status for e in ld.graph.edges.values() if e.kind == "continues"}
                return self._view(ld) | {
                    "tables": report.get("tables", []),
                    "continuations": [
                        {**pair, "status": status.get(("atom:" + pair["src"], "atom:" + pair["dst"]))}
                        for pair in report.get("continuations", [])
                    ],
                }
            g, n = redact_graph(ld.graph, ld.hidden)
            out = self._view(ld) | {"redacted_nodes": n, "graph": g.to_json()}
            if not ld.hidden:
                out["report"] = ld.row.report
            else:
                out["report"] = {"redacted": True}
            return out

    def subgraph(
        self,
        scope: TenantScope,
        document_id: str,
        revision: int | None,
        center: str,
        depth: int,
        kinds: set[str] | None,
        limit: int,
    ) -> dict[str, Any]:
        authorize(scope, "graph:read")
        if depth > MAX_DEPTH or limit > MAX_SUBGRAPH_NODES:
            raise StoreError("LIMIT_EXCEEDED", f"depth<={MAX_DEPTH}, limit<={MAX_SUBGRAPH_NODES}")
        if kinds and not kinds <= set(EDGE_REGISTRY):
            raise StoreError("UNKNOWN_EDGE_KIND", ",".join(sorted(kinds - set(EDGE_REGISTRY))))
        with self.db.tenant_session(scope) as s:
            ld = self._load(s, scope, document_id, revision)
            g, n = redact_graph(ld.graph, ld.hidden)
            try:
                sub = g.subgraph(center, depth, kinds, limit)
            except GraphError as exc:
                raise StoreError(exc.code, exc.detail, 404 if exc.code == "UNKNOWN_NODE" else 422) from exc
            return self._view(ld) | {"redacted_nodes": n, "graph": sub.to_json()}

    def export(self, scope: TenantScope, document_id: str, revision: int | None, fmt: str) -> tuple[str, str]:
        authorize(scope, "graph:read")
        with self.db.tenant_session(scope) as s:
            ld = self._load(s, scope, document_id, revision)
            g, _ = redact_graph(ld.graph, ld.hidden)
        if fmt == "graphml":
            return g.to_graphml(), ld.row.digest
        return json.dumps(g.to_json(), ensure_ascii=False, sort_keys=True), ld.row.digest

    def edit(
        self, scope: TenantScope, document_id: str, revision: int | None, if_match: str | None, body: EditBody
    ) -> dict[str, Any]:
        authorize(scope, "graph:write")
        with self.db.tenant_session(scope) as s:
            ld = self._load(s, scope, document_id, revision)
            if if_match is None or if_match.strip('"') != ld.row.digest:
                raise StoreError("PRECONDITION_FAILED", "If-Match must carry the current graph digest", 412)
            g = Graph.from_json(ld.graph.to_json())
            visible, _ = redact_graph(g, ld.hidden)
            before = {
                (f.check, f.subject) for f in consistency.check(g, ld.atom_lens) if f.severity == "error"
            }
            applied = []
            for op in body.ops:
                try:
                    if op.op in ("confirm", "reject"):
                        if not op.edge_id or op.edge_id not in visible.edges:
                            raise StoreError("UNKNOWN_EDGE", op.edge_id or "", 404)
                        if g.edges[op.edge_id].status == "stale":
                            raise StoreError("STALE_EDGE", op.edge_id, 409)
                        status: Literal["confirmed", "rejected"] = (
                            "confirmed" if op.op == "confirm" else "rejected"
                        )
                        e = g.set_status(op.edge_id, status, f"reviewer:{scope.principal_id}")
                        if op.reason:
                            e = g.set_status(op.edge_id, status, op.reason)
                    else:
                        if not (op.kind and op.src and op.dst):
                            raise StoreError("INVALID_OP", "connect needs kind, src and dst")
                        if op.src not in visible.nodes or op.dst not in visible.nodes:
                            raise StoreError("UNKNOWN_NODE", f"{op.src} -> {op.dst}", 404)
                        e = g.add_edge(
                            op.kind,
                            op.src,
                            op.dst,
                            "reviewer",
                            status="confirmed",
                            reasons=(f"reviewer:{scope.principal_id}",) + ((op.reason,) if op.reason else ()),
                        )
                except GraphError as exc:
                    raise StoreError(exc.code, exc.detail) from exc
                applied.append({"op": op.op, "edge_id": e.edge_id, "status": e.status, "reason": op.reason})
            findings = consistency.check(g, ld.atom_lens)
            new_errors = [
                f.to_json() for f in findings if f.severity == "error" and (f.check, f.subject) not in before
            ]
            if new_errors:
                raise StoreError("GRAPH_INCONSISTENT", f"{len(new_errors)} new error findings")
            report = dict(ld.row.report or {})
            report["findings"] = [f.to_json() for f in findings][:500]
            report["edit"] = {"by": scope.principal_id, "ops": applied}
            row = GraphRevisionRow(
                id=new_id("grv"),
                tenant_id=scope.tenant_id,
                workspace_id=ld.row.workspace_id,
                document_id=document_id,
                revision=ld.row.revision,
                graph_revision=ld.row.graph_revision + 1,
                parent_graph_revision=ld.row.graph_revision,
                builder=ld.row.builder,
                digest=g.digest,
                graph=g.to_json(),
                report=report,
                created_by=scope.principal_id[:40],
            )
            s.add(row)
            s.add(
                AuditEvent(
                    id=new_id("aud"),
                    tenant_id=scope.tenant_id,
                    actor=scope.principal_id,
                    action="graph.edit",
                    target=f"{document_id}@{ld.row.revision}/g{row.graph_revision}",
                    data={"ops": applied},
                )
            )
            try:
                s.flush()
            except IntegrityError as exc:
                raise StoreError("CONFLICT", "graph changed concurrently", 409) from exc
            return {
                "document_id": document_id,
                "revision": row.revision,
                "graph_revision": row.graph_revision,
                "parent_graph_revision": row.parent_graph_revision,
                "digest": row.digest,
                "applied": applied,
                "findings": report["findings"],
            }
