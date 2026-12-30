"""Read only immutable references when comparing visible jobs with their document's current result."""

from sqlalchemy import func, select

from omniocr.storage.models import Job, JobEvent, RevisionRow
from omniocr.storage.repo import Repo


def current_results(repo: Repo, document_ids: set[str]) -> dict[str, tuple[str, int]]:
    if not document_ids:
        return {}
    latest = (
        repo.select(RevisionRow)
        .with_only_columns(RevisionRow.document_id, func.max(RevisionRow.revision).label("number"))
        .where(RevisionRow.document_id.in_(document_ids))
        .group_by(RevisionRow.document_id)
        .subquery()
    )
    rows = repo.s.execute(
        repo.select(RevisionRow)
        .with_only_columns(RevisionRow.document_id, RevisionRow.job_id, RevisionRow.revision)
        .join(
            latest,
            (latest.c.document_id == RevisionRow.document_id) & (latest.c.number == RevisionRow.revision),
        )
        .where(RevisionRow.purged_at.is_(None))
    )
    return {doc: (jid, n) for doc, jid, n in rows if jid}


def latest_selection(repo: Repo, jobs: list[Job]) -> bool:
    """A new pending attempt or an out-of-order commit invalidates a latest-only selection."""
    ids = {job.document_id for job in jobs}
    if len(ids) != len(jobs):
        return False
    refs = current_results(repo, ids)
    if any(refs.get(j.document_id) != (j.id, j.result_revision) for j in jobs):
        return False
    ranked = (
        repo.select(Job)
        .with_only_columns(
            Job.id,
            func.row_number()
            .over(partition_by=Job.document_id, order_by=(Job.created_at.desc(), Job.id.desc()))
            .label("rank"),
        )
        .where(Job.document_id.in_(ids))
        .subquery()
    )
    return set(repo.s.scalars(select(ranked.c.id).where(ranked.c.rank == 1))) == {j.id for j in jobs}


def rerun_bases(repo: Repo, jobs: list[Job]) -> dict[str, dict[str, int | str]]:
    """Resolve a rerun to its actual parent, which need not be the preceding revision."""
    children = {j.id: j for j in jobs if j.result_revision and j.status in ("succeeded", "partial")}
    if not children:
        return {}
    target = JobEvent.payload["code"].as_string()
    rows = repo.s.execute(
        repo.select(Job)
        .with_only_columns(target, Job.document_id, Job.result_revision, Job.status)
        .select_from(Job)
        .join(JobEvent, (JobEvent.tenant_id == Job.tenant_id) & (JobEvent.job_id == Job.id))
        .join(
            RevisionRow,
            (RevisionRow.tenant_id == Job.tenant_id)
            & (RevisionRow.workspace_id == Job.workspace_id)
            & (RevisionRow.document_id == Job.document_id)
            & (RevisionRow.job_id == Job.id)
            & (RevisionRow.revision == Job.result_revision),
        )
        .where(
            Job.document_id.in_({j.document_id for j in children.values()}),
            Job.status.in_(("succeeded", "partial")),
            RevisionRow.purged_at.is_(None),
            JobEvent.kind == "job.rerun",
            target.in_(list(children)),
        )
    )
    result: dict[str, dict[str, int | str]] = {}
    ambiguous = set()
    for jid, doc, revision, status in rows:
        child = children[jid]
        if child.document_id != doc or not child.result_revision or not 0 < revision < child.result_revision:
            continue
        if jid in result:
            ambiguous.add(jid)
        result[jid] = {"revision": revision, "status": status}
    return {jid: v for jid, v in result.items() if jid not in ambiguous}
