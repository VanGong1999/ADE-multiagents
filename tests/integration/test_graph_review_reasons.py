"""FR-18.8/FR-22.5: graph reviewer rationales survive versioned edits and audit persistence."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from omniocr.relations.store import EditBody, GraphStore
from omniocr.storage.models import AuditEvent, GraphRevisionRow

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("operation,status", [("confirm", "confirmed"), ("reject", "rejected")])
def test_graph_status_edit_preserves_the_review_reason_and_history(app, synth, operation, status) -> None:
    result = app.submit(synth, f"review-reason-{operation}")
    app.ctx.runner().run_until_idle()
    store = GraphStore(app.ctx.db)
    initial = store.get(app.a.scope, result.document_id, 1)
    [src, dst] = [n["node_id"] for n in initial["graph"]["nodes"] if n["kind"] == "atom"][:2]
    store.edit(
        app.a.scope,
        result.document_id,
        1,
        initial["digest"],
        EditBody.model_validate(
            {
                "ops": [
                    {
                        "op": "connect",
                        "kind": "refers_to",
                        "src": src,
                        "dst": dst,
                        "reason": "Initial evidence reviewed",
                    }
                ]
            }
        ),
    )
    previous = store.get(app.a.scope, result.document_id, 1)
    [edge] = [
        e
        for e in previous["graph"]["edges"]
        if e["kind"] == "refers_to" and e["src"] == src and e["dst"] == dst
    ]
    reason = f"Reviewer checked source and chose {operation}"
    edited = store.edit(
        app.a.scope,
        result.document_id,
        1,
        previous["digest"],
        EditBody.model_validate({"ops": [{"op": operation, "edge_id": edge["edge_id"], "reason": reason}]}),
    )

    persisted = GraphStore(app.ctx.db).get(app.a.scope, result.document_id, 1)
    [updated] = [e for e in persisted["graph"]["edges"] if e["edge_id"] == edge["edge_id"]]
    assert updated["status"] == status
    assert updated["reasons"] == edge["reasons"] + [f"reviewer:{app.a.scope.principal_id}", reason]
    assert persisted["graph_revision"] == edited["graph_revision"] == 3
    assert persisted["parent_graph_revision"] == 2
    assert persisted["report"]["edit"]["ops"][0]["reason"] == reason
    assert edited["applied"][0]["reason"] == reason
    with app.ctx.db.tenant_session(app.a.scope) as s:
        old = s.execute(
            select(GraphRevisionRow).where(
                GraphRevisionRow.document_id == result.document_id,
                GraphRevisionRow.graph_revision == 2,
            )
        ).scalar_one()
        assert old.graph == previous["graph"]
        latest = s.execute(
            select(GraphRevisionRow).where(
                GraphRevisionRow.document_id == result.document_id,
                GraphRevisionRow.graph_revision == 3,
            )
        ).scalar_one()
        assert latest.created_by == app.a.scope.principal_id
        audit = s.execute(
            select(AuditEvent).where(
                AuditEvent.target == f"{result.document_id}@1/g3",
                AuditEvent.action == "graph.edit",
            )
        ).scalar_one()
        assert audit.actor == app.a.scope.principal_id
        assert audit.data["ops"][0]["reason"] == reason
