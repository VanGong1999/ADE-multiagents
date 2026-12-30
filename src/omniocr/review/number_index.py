"""On-demand batch upgrade. Only derived metadata is written, one current document at a time."""

import hashlib
import json
from typing import Any

from sqlalchemy import String, cast, func

from omniocr.domain.source_readings import line_sources, number_differences
from omniocr.identity.service import authorize
from omniocr.review.batch import _current_review, _source_conflict
from omniocr.storage.models import Document, Job, ReviewItem, RevisionRow
from omniocr.storage.repo import Repo

MAX_SAVED_CHARS = 32 * 1024 * 1024


def _matches(bundle: dict[str, Any]) -> dict[tuple[str, str], str]:
    doc = bundle["document"]
    lines = [a for page in doc["pages"] for a in page["atoms"] if a["kind"] == "line"]
    sources, spanning = line_sources(doc, lines)
    result = {}
    for group in bundle.get("verification", {}).get("reviews", []):
        if "OCR_SOURCE_CONFLICT" not in group.get("reasons", []):
            continue
        anchor = (group["target"], group.get("atom_id"))
        keys = group.get("source_atoms")
        if not keys or any(not sources.get(key) for key in keys):
            result[anchor] = "unavailable"
            continue
        changed = any(
            number_differences(
                [(c["engine_id"], c["text"]) for c in sources[key] if c["candidate_id"] not in spanning]
            )
            for key in keys
        )
        result[anchor] = "match" if changed else "checked"
    return result


def index_document_numbers(repo: Repo, batch_id: str, document_id: str) -> dict[str, Any]:
    """No reruns, review claims, decisions, or access to removed or superseded sources."""
    for permission in ("jobs:read", "reviews:read", "reviews:write", "evidence:sensitive"):
        authorize(repo.scope, permission)
    r = ReviewItem
    rev = RevisionRow
    eligible = (
        repo.select(r)
        .join(Document, Document.id == r.document_id)
        .join(Job, Job.id == r.job_id)
        .join(rev, (rev.job_id == r.job_id) & (rev.revision == r.revision))
        .where(
            _source_conflict(),
            r.number_index.is_(None),
            _current_review(),
            Document.batch_id == batch_id,
            Document.deleted_at.is_(None),
            rev.purged_at.is_(None),
            rev.document_id == r.document_id,
            Job.document_id == r.document_id,
            *(model.tenant_id == r.tenant_id for model in (Document, Job, rev)),
            *(model.workspace_id == r.workspace_id for model in (Document, Job, rev)),
        )
    )
    groups = repo.all(eligible.where(r.document_id == document_id))
    if groups:
        first = groups[0]
        saved = repo.s.scalar(
            repo.select(rev).where(
                rev.document_id == document_id,
                rev.job_id == first.job_id,
                rev.revision == first.revision,
                rev.purged_at.is_(None),
                func.length(cast(rev.ir, String)) <= MAX_SAVED_CHARS,
            )
        )
        matches = {}
        if saved:
            digest = hashlib.sha256(
                json.dumps(saved.ir, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
            if digest == saved.ir_sha256:
                try:
                    matches = _matches(saved.ir)
                except (KeyError, TypeError, AttributeError, ValueError):
                    # Unsupported historical shapes require manual review, not a clean result.
                    matches = {}
        for item in groups:
            item.number_index = matches.get((item.target or "", item.atom_id or ""), "unavailable")
        repo.s.flush()
    next_document = repo.s.scalar(eligible.with_only_columns(func.min(r.document_id)))
    return {
        "processed_groups": len(groups),
        "matched_groups": sum(g.number_index == "match" for g in groups),
        "unavailable_groups": sum(g.number_index == "unavailable" for g in groups),
        "next_document": next_document,
    }
