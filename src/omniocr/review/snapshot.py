"""Optimistic batch preview checks. Never include review content or identities."""

import hashlib
import json

from sqlalchemy import func

from omniocr.storage.current import current_results
from omniocr.storage.models import Job, ReviewItem
from omniocr.storage.repo import Repo


def review_snapshot(
    job_id: str, revision: int, current: tuple[str, int] | None, count: int, versions: int
) -> str:
    # Items are retained for the revision and versions only increase, including on first proposals.
    payload = json.dumps([job_id, revision, current, count, versions])
    return hashlib.sha256(payload.encode()).hexdigest()


def reviews_match(repo: Repo, jobs: dict[str, Job], expected: dict[str, str]) -> bool:
    refs = current_results(repo, {job.document_id for job in jobs.values()})
    rows = repo.s.execute(
        repo.select(ReviewItem)
        .with_only_columns(
            ReviewItem.job_id, ReviewItem.revision, func.count(ReviewItem.id), func.sum(ReviewItem.version)
        )
        .where(ReviewItem.job_id.in_(list(jobs)))
        .group_by(ReviewItem.job_id, ReviewItem.revision)
    )
    counts = {(jid, rev): (count, versions) for jid, rev, count, versions in rows}
    return all(
        job.result_revision is not None
        and expected[jid]
        == review_snapshot(
            jid,
            job.result_revision,
            refs.get(job.document_id),
            *counts.get((jid, job.result_revision), (0, 0)),
        )
        for jid, job in jobs.items()
    )
