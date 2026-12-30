"""FR-14.6 data plane: bidirectional field ↔ source lookups over a pinned revision.

field → evidence: every cited reference is re-verified (FR-14.5) and returned with its cited geometry,
or an explicit ``no_box`` hint. point → atoms: atoms and retained candidates containing a source
pixel, finest granularity first, plus the fields that cite them. All reads go through the shared
ACL redaction, so hidden blocks are unreachable from either direction.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from omniocr.api.errors import not_found
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.ids import TenantScope
from omniocr.domain.ir import DocumentRevision
from omniocr.exports.projection import SENSITIVE_KINDS, redact
from omniocr.grounding.atoms import GRAN_RANK
from omniocr.grounding.verify import PageArtifact, VerificationContext, verify
from omniocr.identity.service import AuthError, authorize
from omniocr.intake.retention import document_live
from omniocr.storage.models import Artifact, Document, Job, PageRow, RevisionRow
from omniocr.storage.repo import Repo


def hidden_kinds(scope: TenantScope) -> frozenset[str]:
    try:
        authorize(scope, "evidence:sensitive")
    except AuthError:
        return SENSITIVE_KINDS
    return frozenset()


def authorize_artifact(repo: Repo, scope: TenantScope, art: Artifact) -> None:
    """Unredacted bytes require sensitive access, except for a verified visible page."""
    hidden = hidden_kinds(scope)
    if not hidden:
        return
    if art.kind == "render" and art.job_id:
        job = repo.get(Job, art.job_id)
        if job:
            rows = repo.select(RevisionRow).where(RevisionRow.document_id == job.document_id)
            matched = False
            for row in repo.s.scalars(rows):
                for page in row.ir.get("document", {}).get("pages", []):
                    if page.get("render_artifact_id") != art.id:
                        continue
                    if any(atom["kind"] in hidden for atom in page["atoms"]):
                        authorize(scope, "evidence:sensitive")
                    matched = True
            if matched:
                return
    authorize(scope, "evidence:sensitive")


def load_revision(s: Session, scope: TenantScope, document_id: str, revision: int | None) -> RevisionRow:
    repo = Repo(s, scope)
    if repo.get(Document, document_id) is None or not document_live(s, scope.tenant_id, document_id):
        raise not_found()
    stmt = repo.select(RevisionRow).where(RevisionRow.document_id == document_id)
    stmt = (
        stmt.where(RevisionRow.revision == revision)
        if revision
        else stmt.order_by(RevisionRow.revision.desc()).limit(1)
    )
    row = s.execute(stmt).scalars().first()
    if row is None:
        raise not_found()
    return row


def page_count(s: Session, scope: TenantScope, row: RevisionRow) -> int:
    n = s.execute(
        Repo(s, scope).select(PageRow).with_only_columns(func.count()).where(PageRow.job_id == row.job_id)
    ).scalar()
    return int(n or 0) or len(row.ir["document"]["pages"])


def scoped_bundle(scope: TenantScope, row: RevisionRow) -> tuple[dict[str, Any], list[str]]:
    return redact(row.ir, hidden_kinds(scope))


def field_evidence(scope: TenantScope, row: RevisionRow, name: str) -> dict[str, Any]:
    bundle, warnings = scoped_bundle(scope, row)
    field = next((f for f in bundle["fields"] if f["name"] == name), None)
    if field is None:
        raise not_found()
    rev = DocumentRevision.model_validate(bundle["document"])
    pages = {p.page_index: p for p in rev.pages}
    ctx = VerificationContext(
        caller_tenant_id=scope.tenant_id,
        revision_tenant_id=row.tenant_id,
        revision=rev,
        page_artifacts={
            i: PageArtifact(p.render_artifact_id, p.render_sha256)
            for i, p in pages.items()
            if p.render_artifact_id
        },
        transforms={},
    )
    out = []
    for ev in field["evidence"]:
        ref = EvidenceRef.model_validate(ev)
        res = verify(ref, ctx)
        polygon = ref.polygon if res.ok and ref.localization != "unavailable" else None
        page = pages.get(ref.page_index)
        out.append(
            {
                "atom_id": ref.atom_id,
                "page_index": ref.page_index,
                "page_number": ref.page_index + 1,
                "verified": res.ok,
                "reason": res.reason,
                "text": res.text,
                "granularity": ref.granularity,
                "localization": ref.localization if polygon else "unavailable",
                "polygon": polygon,
                "error_bound_px": ref.error_bound_px if polygon else None,
                "hint": None if polygon else "no_box",
                "image": None
                if page is None
                else {
                    "artifact_id": page.render_artifact_id,
                    "width_px": page.width_px,
                    "height_px": page.height_px,
                    "coordinate_space": "original_render_px",
                },
            }
        )
    return {
        "document_id": row.document_id,
        "revision": row.revision,
        "field": name,
        "value": field.get("normalized"),
        "raw": field.get("raw"),
        "disposition": field.get("disposition"),
        "reasons": field.get("reasons", []),
        "evidence": out,
        "warnings": warnings,
    }


def _contains(poly: list[list[float]] | None, x: float, y: float) -> bool:
    if not poly:
        return False
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def locate(scope: TenantScope, row: RevisionRow, page_index: int, x: float, y: float) -> dict[str, Any]:
    bundle, warnings = scoped_bundle(scope, row)
    page = next((p for p in bundle["document"]["pages"] if p["page_index"] == page_index), None)
    if page is None:
        raise not_found()
    hits = [a for a in page["atoms"] if _contains(a.get("polygon"), x, y)]
    hits.sort(key=lambda a: -GRAN_RANK.get(a["granularity"], 0))
    ids = {a["atom_id"] for a in hits}
    cands = [
        {
            "candidate_id": c["candidate_id"],
            "engine_id": c["engine_id"],
            "text": c["text"],
            "granularity": c["granularity"],
            "localization": c["localization"],
        }
        for c in bundle["document"].get("candidates", [])
        if c["page_index"] == page_index and _contains(c.get("polygon"), x, y)
    ]
    fields = sorted(
        {
            f["name"]
            for f in bundle["fields"]
            for ev in f["evidence"]
            if ev["atom_id"] in ids
            and ev.get("page_index") == page_index
            and ev.get("localization") != "unavailable"
            and _contains(ev.get("polygon"), x, y)
        }
    )
    unlocalized = sum(1 for a in page["atoms"] if a["kind"] == "line" and not a.get("polygon"))
    return {
        "document_id": row.document_id,
        "revision": row.revision,
        "page_index": page_index,
        "point": [x, y],
        "coordinate_space": "original_render_px",
        "atoms": [
            {
                "atom_id": a["atom_id"],
                "kind": a["kind"],
                "granularity": a["granularity"],
                "localization": a["localization"],
                "text": a.get("text", ""),
                "polygon": a.get("polygon"),
            }
            for a in hits
        ],
        "candidates": cands,
        "fields": fields,
        "unlocalized_lines_on_page": unlocalized,
        "warnings": warnings,
    }


_PREVIEW_ALERTS = (
    "DERIVATION_INVALIDATED",
    "DERIVATION_WITHHELD",
    "DERIVATION_MISMATCH",
    "CNY_WORDS_MISMATCH",
    "FIELD_CONFLICT",
    "RECEIPT_HOLD",
    "INVOICE_REFERENCE",
    "INVOICE_NET_MISMATCH",
    "INVOICE_ROWS_INCOMPLETE",
    "CNY_TAX_MISMATCH",
    "CNY_WORDS_UNREADABLE",
    "AMOUNT_DIGIT_COUNT_MISMATCH",
    "AMOUNT_PREFIX_AMBIGUOUS",
)


def preview_fields(fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Bound the response after ACL projection and optional human decisions.

    Preserve original indices even when a long table is omitted before the totals.
    """
    cells = []
    for index, field in enumerate(fields):
        if field.get("item") is not None:
            continue
        hidden = "REDACTED_BY_ACL" in field.get("reasons", [])
        raw = None if hidden else field.get("raw")
        normalized = None if hidden else field.get("normalized")
        review = {} if hidden else field.get("review") or {}
        region = review.get("visual_region")
        sources = [] if hidden else field.get("evidence", [])
        page = region["page_index"] if region else sources[0]["page_index"] if sources else None
        alerts = (
            [] if hidden or review else [code for code in _PREVIEW_ALERTS if code in field.get("reasons", [])]
        )
        cells.append(
            {
                "index": index,
                "path": field.get("path") or field["name"],
                "raw": raw[:256] if raw is not None else None,
                "normalized": normalized[:256] if normalized is not None else None,
                "truncated": any(value and len(value) > 256 for value in (raw, normalized)),
                "critical": field["critical"],
                "disposition": field["disposition"],
                "decision": review.get("decision"),
                "alert": alerts[0] if alerts else None,
                "alerts": alerts,
                "hidden": hidden,
                "page": page,
            }
        )
        if len(cells) == 128:
            break
    return {"fields": cells, "omitted": len(fields) - len(cells)}
