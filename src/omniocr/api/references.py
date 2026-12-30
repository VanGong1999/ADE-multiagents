"""Workspace-isolated independent annotations, third-person adjudication and first-revision scoring."""

from collections import defaultdict
from typing import Annotated, Any

from fastapi import Body, FastAPI, Query, Response
from sqlalchemy import func

from omniocr.api.errors import ApiError, not_found
from omniocr.domain.ids import TenantScope, new_id
from omniocr.evaluation.references import Answers, Submission, disputed, evaluate, reference_values
from omniocr.identity.service import authorize
from omniocr.storage.db import Database
from omniocr.storage.models import Artifact, AuditEvent, ContractBallot, Document, RevisionRow
from omniocr.storage.repo import Repo


def _access(scope: TenantScope) -> None:
    for permission in ("jobs:read", "evidence:sensitive", "benchmarks:read"):
        authorize(scope, permission)


def _state(scope: TenantScope, rows: list[ContractBallot]) -> dict[str, Any]:
    submitted = any(row.principal_id == scope.principal_id for row in rows)
    score = rows[-1].score if rows else {}
    action = None
    if score:
        state = "resolved" if len(rows) == 3 else "agreed"
    elif len(rows) == 2:
        state = "disputed"
        if not submitted and scope.has("operator"):
            action = "resolve"
    else:
        state = "second" if rows else "first"
        if not submitted and scope.has("reviewer"):
            action = "label"
    return {"state": state, "action": action, "submitted": submitted, "score": score or None}


def _originals(repo: Repo, batch_id: str, after: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    # Collapse byte-identical uploads before pagination. Never cherry-pick a successful rerun.
    sources = (
        repo.select(Document)
        .with_only_columns(func.min(Document.id).label("owner"), func.count().label("copies"))
        .where(Document.batch_id == batch_id, Document.deleted_at.is_(None))
        .group_by(Document.sha256)
        .subquery()
    )
    stmt = (
        repo.select(Document)
        .join(sources, sources.c.owner == Document.id)
        .outerjoin(
            RevisionRow,
            (RevisionRow.tenant_id == Document.tenant_id)
            & (RevisionRow.workspace_id == Document.workspace_id)
            & (RevisionRow.document_id == Document.id)
            & (RevisionRow.revision == 1)
            & RevisionRow.purged_at.is_(None),
        )
        .add_columns(sources.c.copies, RevisionRow.id)
        .where(Document.id > after)
        .order_by(Document.id)
        .limit(limit + 1)
    )
    records = repo.s.execute(stmt).all()
    next_cursor = records[limit - 1][0].id if len(records) > limit else None
    return [
        {"document": doc, "copies": copies, "available": revision is not None}
        for doc, copies, revision in records[:limit]
    ], next_cursor


def _votes(repo: Repo, ids: list[str]) -> dict[str, list[ContractBallot]]:
    groups: dict[str, list[ContractBallot]] = defaultdict(list)
    for row in repo.s.scalars(
        repo.select(ContractBallot)
        .where(ContractBallot.document_id.in_(ids), ContractBallot.purged_at.is_(None))
        .order_by(ContractBallot.position)
    ):
        groups[row.document_id].append(row)
    return groups


def _source(
    repo: Repo, doc_id: str, write: bool = False
) -> tuple[Document, RevisionRow, list[str], list[ContractBallot]]:
    doc = repo.get_for_update(Document, doc_id) if write else repo.get(Document, doc_id)
    if not doc or doc.deleted_at or not doc.batch_id:
        raise not_found()
    earlier = repo.s.scalar(
        repo.select(Document)
        .with_only_columns(Document.id)
        .where(
            Document.batch_id == doc.batch_id,
            Document.sha256 == doc.sha256,
            Document.deleted_at.is_(None),
            Document.id < doc.id,
        )
        .limit(1)
    )
    if earlier:
        raise ApiError(409, "REFERENCE_DUPLICATE", "select the original in this batch")
    rev = repo.s.scalar(
        repo.select(RevisionRow).where(
            RevisionRow.document_id == doc.id, RevisionRow.revision == 1, RevisionRow.purged_at.is_(None)
        )
    )
    if not rev or rev.ir.get("split") or rev.ir["document"]["source_sha256"] != doc.sha256:
        raise ApiError(409, "REFERENCE_INCOMPLETE", "requires a complete first revision")
    pages = rev.ir["document"]["pages"]
    artifacts: dict[str, str] = {}
    for i, page in enumerate(pages):
        original = page.get("deskew") or {}
        if page.get("page_index") != i or not page.get("render_artifact_id"):
            raise ApiError(409, "REFERENCE_INCOMPLETE", "missing source pages")
        if original.get("original_artifact_id"):
            artifacts[original["original_artifact_id"]] = original["original_sha256"]
        else:
            artifacts[page["render_artifact_id"]] = page["render_sha256"]
    verified = {
        a.id: a.sha256
        for a in repo.s.scalars(
            repo.select(Artifact).where(
                Artifact.id.in_(artifacts),
                Artifact.job_id == rev.job_id,
                Artifact.kind.in_(["render", "render_original"]),
                Artifact.visible.is_(True),
                Artifact.tombstoned_at.is_(None),
                Artifact.purged_at.is_(None),
            )
        )
    }
    if not pages or len(artifacts) != len(pages) or len(pages) != doc.page_count or verified != artifacts:
        raise ApiError(409, "REFERENCE_INCOMPLETE", "source page coverage unavailable")
    votes = _votes(repo, [doc.id])[doc.id]
    if any(row.revision_sha256 != rev.ir_sha256 or row.position != i for i, row in enumerate(votes, 1)):
        raise ApiError(409, "REFERENCE_CHANGED", "source version changed")
    return doc, rev, list(artifacts), votes


def _audit(repo: Repo, action: str, target: str, data: dict[str, Any]) -> None:
    scope = repo.scope
    repo.add(
        AuditEvent(
            id=new_id("aud"),
            tenant_id=scope.tenant_id,
            actor=scope.principal_id,
            scope_workspace_id=scope.workspace_id,
            action=action,
            target=target,
            data=data,
        )
    )


def _record(repo: Repo, document_id: str, body: Submission) -> dict[str, Any]:
    scope = repo.scope
    authorize(scope, "reviews:write" if body.action == "label" else "reviews:assign")
    doc, rev, pages, votes = _source(repo, document_id, write=True)
    if rev.ir_sha256 != body.revision_sha256:
        raise ApiError(409, "REFERENCE_CHANGED", "source version changed")
    if sorted(body.inspected) != list(range(1, len(pages) + 1)) or any(
        a.page and a.page > len(pages) for a in body.answers.values()
    ):
        raise ApiError(422, "REFERENCE_PAGES", "inspect the full document and verify each page number")
    answers = {name: value.model_dump() for name, value in body.answers.items()}
    state = _state(scope, votes)
    prior = next((v for v in votes if v.principal_id == scope.principal_id), None)
    if prior and prior.answers == answers and (prior.position == 3) == (body.action == "resolve"):
        return {**state, "replayed": True}
    if state["action"] != body.action:
        raise ApiError(409, "REFERENCE_LOCKED", "submission already recorded or round closed")
    resolved: Answers | None = None
    if body.action == "resolve":
        if answers.keys() != disputed(votes[0].answers, votes[1].answers):
            raise ApiError(422, "REFERENCE_DISPUTES", "resolve only and all disputed fields")
        resolved = votes[0].answers | answers
    elif votes and not disputed(votes[0].answers, answers):
        resolved = answers
    ballot = ContractBallot(
        id=new_id("lbl"),
        tenant_id=scope.tenant_id,
        workspace_id=scope.workspace_id,
        principal_id=scope.principal_id,
        document_id=doc.id,
        revision=1,
        revision_sha256=rev.ir_sha256,
        position=len(votes) + 1,
        answers=answers,
        score=evaluate(resolved, rev.ir) if resolved else {},
    )
    repo.add(ballot)
    _audit(
        repo, "reference.submitted", doc.id, {"position": ballot.position, "revision": 1, "pages": len(pages)}
    )
    return {**_state(scope, [*votes, ballot]), "replayed": False}


def register(app: FastAPI, db: Database, Scope: Any) -> None:  # noqa: N803
    @app.get("/api/v1/batches/{batch_id}/references")
    def list_references(
        scope: Scope,
        batch_id: str,
        response: Response,
        after: Annotated[str, Query(max_length=40)] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        _access(scope)
        response.headers["Cache-Control"] = "private, no-store"
        with db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            records, cursor = _originals(repo, batch_id, after, limit)
            groups = _votes(repo, [r["document"].id for r in records])
            items = []
            for record in records:
                doc = record["document"]
                progress = _state(scope, groups[doc.id])
                if not record["available"]:
                    progress.update(state="unavailable", action=None)
                items.append({"id": doc.id, "filename": doc.filename, "copies": record["copies"], **progress})
            return {"items": items, "next": cursor, "revision": 1, "scope": "development"}

    @app.get("/api/v1/documents/{document_id}/reference")
    def reference(scope: Scope, document_id: str, response: Response) -> dict[str, Any]:
        _access(scope)
        response.headers["Cache-Control"] = "private, no-store"
        with db.tenant_session(scope) as s:
            doc, rev, pages, votes = _source(Repo(s, scope), document_id)
            state = _state(scope, votes)
            # Only an independent adjudicator sees the two proposals, limited to disputed fields.
            conflicts = {}
            if state["action"] == "resolve":
                first, second = votes
                conflicts = {
                    k: [first.answers[k], second.answers[k]] for k in disputed(first.answers, second.answers)
                }
            return {
                **state,
                "id": doc.id,
                "revision_sha256": rev.ir_sha256,
                "pages": pages,
                "conflicts": conflicts,
            }

    @app.post("/api/v1/documents/{document_id}/reference")
    def submit_reference(scope: Scope, document_id: str, body: Submission) -> dict[str, Any]:
        _access(scope)
        with db.tenant_session(scope) as s:
            return _record(Repo(s, scope), document_id, body)

    @app.post("/api/v1/batches/{batch_id}/references/export")
    def export_references(
        scope: Scope,
        batch_id: str,
        response: Response,
        selection: Annotated[list[str] | None, Body(min_length=1, max_length=100)] = None,
        after: Annotated[str, Query(max_length=40)] = "",
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> dict[str, Any]:
        _access(scope)
        authorize(scope, "exports:create")
        authorize(scope, "reviews:assign")
        response.headers["Cache-Control"] = "private, no-store"
        with db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            records, _ = _originals(repo, batch_id, after, limit)
            if not records:
                raise not_found()
            if selection is not None and selection != [r["document"].id for r in records]:
                raise ApiError(409, "REFERENCE_CHANGED", "refresh the selected group before export")
            groups = _votes(repo, [r["document"].id for r in records])
            labels = {}
            for record in records:
                doc = record["document"]
                rows = groups[doc.id]
                if not record["available"] or not rows or not rows[-1].score:
                    raise ApiError(409, "REFERENCE_PENDING", "complete this selection before export")
                answers = rows[0].answers | (rows[2].answers if len(rows) == 3 else {})
                if values := reference_values(answers):
                    labels[doc.sha256] = values
            if not labels:
                raise ApiError(409, "REFERENCE_EMPTY", "no readable fields in this selection")
            _audit(
                repo, "reference.exported", batch_id, {"documents": len(labels), "selection": len(records)}
            )
            return labels
