"""Review handoff (FR-37.3, FR-38.5).

Every effect re-authorizes with the caller's current roles (keys re-read roles per request), re-checks the
document is live and the item is the latest one for the latest revision. A decision must carry the item's
ETag (``If-Match``), come from the assignee when the item is assigned, never from the job's submitter, and
cite an evidence receipt this principal obtained for this exact item version whose handles cover the
evidence the item is about. Decisions are append-only; a newer document revision makes the item and its
decisions stale instead of silently carrying them forward.

Recompute is minimal and explicit: a decision touches only its target field. Relation-graph edges incident
to that field become stale in a new graph revision, and exports rendered without the decision are
superseded (exports are keyed by the review sequence they include, so they are never reused). Nothing
else is recomputed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from omniocr.agent_runtime.retrieve import EvidenceQuery, handle, retrieve
from omniocr.domain.amount import AMOUNT_ALERTS
from omniocr.domain.evidence import EvidenceRef
from omniocr.domain.geometry import polygon_bbox, validate_polygon
from omniocr.domain.ids import TenantScope, new_id
from omniocr.domain.source_readings import line_sources, number_differences
from omniocr.domain.states import ReviewStatus
from omniocr.exports.projection import SENSITIVE_KINDS, redact
from omniocr.extraction.calculations import affected, prune_calculations
from omniocr.extraction.cny import HOLD_REASONS
from omniocr.extraction.contract_date import date_warning
from omniocr.extraction.contract_price import printed_total, tax_detail
from omniocr.extraction.contract_reference import number_warning
from omniocr.extraction.grounding import fold_brackets
from omniocr.extraction.invoice import INVOICE_ALERTS
from omniocr.extraction.normalize import clipped_amount
from omniocr.extraction.receipts import HOLD as RECEIPT_HOLD
from omniocr.identity.service import AuthError, authorize
from omniocr.intake.retention import document_live
from omniocr.pipeline.queue import now
from omniocr.relations.graph import Graph
from omniocr.repair.amount import DECIMAL, inserted_mark, invoice_total_candidate, leading_digit_candidate
from omniocr.repair.contract_format import FORMAT_ERRORS, alternate_format
from omniocr.repair.name import alternate_name
from omniocr.repair.written import verified_reading
from omniocr.review.amount_pair import amount_pair, band_agrees, selected_amount
from omniocr.review.clues import (
    attach_price_hints,
    compare_price_line,
    located_price_check,
    missing_field_clues,
)
from omniocr.review.contract_numbers import number_sources
from omniocr.review.gross_selection import corroborated, gross_selection, selected_gross
from omniocr.review.signing import attach_signing_spans, signing_hold
from omniocr.review.source_rows import source_rows
from omniocr.storage.artifacts import ArtifactIntegrityError, ArtifactStore
from omniocr.storage.db import Database
from omniocr.storage.models import (
    Artifact,
    AuditEvent,
    CandidateRow,
    Document,
    EvidenceReceiptRow,
    ExportRow,
    GraphRevisionRow,
    Invocation,
    Job,
    Principal,
    ReviewDecisionRow,
    ReviewItem,
    RevisionRow,
)
from omniocr.storage.repo import Repo

OPEN = (
    ReviewStatus.OPEN.value,
    ReviewStatus.IN_PROGRESS.value,
    ReviewStatus.CLAIMED.value,
    ReviewStatus.AWAITING_SECOND_REVIEW.value,
)
NEIGHBOUR_PAGES = 1
EFFECTIVE_STAGES = ("final", "approval", "arbitration")
MAX_EXPORT = 500
CRITICAL_CODES = {
    "CRITICAL_FIELD_REQUIRES_REVIEW",
    *AMOUNT_ALERTS,
    *HOLD_REASONS,
    *INVOICE_ALERTS,
    RECEIPT_HOLD,
}


def claim_ttl() -> timedelta:
    return timedelta(seconds=float(os.environ.get("OMNIOCR_REVIEW_CLAIM_TTL_S", "900")))


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def holder(item: ReviewItem, at: datetime) -> str | None:
    """Who may act on the item now: an operator assignment, or an unexpired claim."""
    if item.status == ReviewStatus.CLAIMED.value:
        if item.claim_expires_at is None or _aware(item.claim_expires_at) <= at:
            return None
        return item.assigned_to
    if item.status == ReviewStatus.AWAITING_SECOND_REVIEW.value:
        return None
    return item.assigned_to


def needs_second_review(item: ReviewItem, field: dict[str, Any] | None = None) -> bool:
    return bool((field or {}).get("critical") or CRITICAL_CODES & set(item.reason_codes or []))


def conflict_parties(s: Session, item: ReviewItem) -> frozenset[str]:
    """After a two-person disagreement the next decision is arbitration by a third person; this returns
    the people who may not arbitrate (proposer and dissenter), or an empty set when no conflict is open."""
    rows = (
        s.query(ReviewDecisionRow)
        .filter(
            ReviewDecisionRow.tenant_id == item.tenant_id,
            ReviewDecisionRow.review_item_id == item.id,
            ReviewDecisionRow.revision == item.revision,
        )
        .order_by(ReviewDecisionRow.item_version.desc())
        .limit(2)
        .all()
    )
    if not rows or rows[0].stage != "disagreement":
        return frozenset()
    return frozenset(d.decided_by for d in rows if d.stage in ("disagreement", "proposal"))


class ReviewError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 409) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.status = status


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "correct", "reject"]
    receipt_id: str = Field(min_length=1, max_length=40)
    value: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=500)


class AssignBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principal_id: str | None = Field(default=None, max_length=40)


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: EvidenceQuery
    previous_receipt_id: str | None = Field(default=None, min_length=1, max_length=40)
    gap_index: int | None = Field(default=None, ge=0, le=100000, strict=True)
    revision: int | None = Field(default=None, ge=1)
    review_item_id: str | None = Field(default=None, max_length=40)


def etag(item: ReviewItem) -> str:
    return f"{item.version}.{item.revision}"


def _hidden(scope: TenantScope) -> frozenset[str]:
    try:
        authorize(scope, "evidence:sensitive")
    except AuthError:
        return SENSITIVE_KINDS
    return frozenset()


def _quantity_lines(item: ReviewItem, bundle: dict[str, Any]) -> dict[str, str]:
    """Resolve only the two observed lines inside the cited quantity cell, never the entire OCR row."""
    if (
        "INVOICE_QUANTITY_OVERLAP" not in item.reason_codes
        or not item.atom_id
        or not (item.target or "").endswith("].quantity")
    ):
        return {}
    for page in bundle["document"]["pages"]:
        atoms = {a["atom_id"]: a for a in page["atoms"]}
        anchor = atoms.get(item.atom_id)
        if not anchor:
            continue
        line = atoms.get(anchor.get("parent_id")) if anchor["kind"] == "word" else anchor
        if not line or line["kind"] != "line" or line.get("attributes", {}).get("split_by") != "word_boxes":
            return {}
        cell = atoms.get(line.get("parent_id"))
        if (
            not cell
            or cell["kind"] != "cell"
            or not line.get("text")
            or cell.get("attributes", {}).get("measured_integer") != line["text"]
        ):
            return {}
        pair = [a for a in atoms.values() if a["kind"] == "line" and a.get("parent_id") == cell["atom_id"]]
        if len(pair) != 2 or any(
            not a.get("text") or not a.get("polygon") or a.get("localization") != "native" for a in pair
        ):
            return {}
        # Attribute the visible segments using their original line references.
        # A spanning candidate also contains neighbouring cells. Do not return its text.
        refs = {
            c["candidate_id"]: c["engine_id"]
            for c in bundle["document"].get("candidates", [])
            if c.get("page_index") == page["page_index"] and c.get("granularity") == "line"
        }
        engines: dict[str, str] = {}
        for a in pair:
            source = a.get("candidate_ids") or []
            engine = refs.get(source[0]) if source else None
            if not engine or engine != ("E09" if a is line else "E04"):
                return {}
            engines[a["atom_id"]] = engine
        return engines
    return {}


def _name_words(bundle: dict[str, Any], item: ReviewItem, hit: dict[str, Any]) -> list[dict[str, Any]]:
    """Only magnify existing words fully inside this visible citation. Supply no alternative text."""
    field = next((f for f in bundle["fields"] if f["name"] == _field_name(item.target)), None)
    if not field or "LOW_SCORE_NAME" not in field["reasons"] or hit["atom_id"] != item.atom_id:
        return []
    ref = next(
        (
            e
            for e in field["evidence"]
            if e["atom_id"] == item.atom_id and e["page_index"] == hit["page_index"]
        ),
        None,
    )
    if not ref or not ref.get("text_span"):
        return []
    lo, hi = ref["text_span"]
    words = []
    for page in bundle["document"]["pages"]:
        if page["page_index"] != hit["page_index"]:
            continue
        for w in page["atoms"]:
            if (
                w["kind"] != "word"
                or not w.get("polygon")
                or not w.get("text_span")
                or not (
                    w.get("attributes", {}).get("weak_word_v1") is True
                    or (
                        field["name"] == "signer" and w.get("attributes", {}).get("weak_name_word_v2") is True
                    )
                )
                or item.atom_id not in (w["atom_id"], w["parent_id"])
            ):
                continue
            start, end = w["text_span"]
            if (
                lo <= start < end <= hi
                and w["text"] in hit["text"]
                and bundle["document"]["text"][start:end] == w["text"]
            ):
                words.append({"text": w["text"], "polygon": w["polygon"]})
                if len(words) == 12:
                    break
        break
    return words


def _line_reread(
    s: Session,
    scope: TenantScope,
    item: ReviewItem,
    bundle: dict[str, Any],
    kind: Literal["amount", "name", "format"],
) -> dict[str, Any] | None:
    """Only a matching, still-live candidate for this job and the selected source line."""
    if not item.atom_id or _hidden(scope):
        return None
    if kind == "amount" and not AMOUNT_ALERTS.intersection(item.reason_codes):
        return None
    if kind == "format" and not FORMAT_ERRORS.get(_field_name(item.target) or "", set()).intersection(
        item.reason_codes
    ):
        return None
    if kind == "name" and "LOW_SCORE_NAME" not in item.reason_codes:
        return None
    for page in bundle["document"]["pages"]:
        atoms = {a["atom_id"]: a for a in page["atoms"]}
        atom = atoms.get(item.atom_id)
        if not atom:
            continue
        line = atom if atom["kind"] == "line" else atoms.get(atom["parent_id"])
        if (
            not line
            or not line.get("candidate_ids")
            or (
                kind == "amount"
                and not any(
                    line.get("attributes", {}).get(k) for k in ("amount_digit_alert", "amount_prefix_alert")
                )
            )
        ):
            return None
        job_id = item.job_id
        source = bundle
        if bundle.get("split"):
            # A split retains the original OCR line. Only that live candidate's own
            # revision may supply a reread, even after repeated re-segmentation.
            origin = (
                s.query(RevisionRow)
                .join(CandidateRow, CandidateRow.job_id == RevisionRow.job_id)
                .filter(
                    RevisionRow.tenant_id == scope.tenant_id,
                    RevisionRow.workspace_id == item.workspace_id,
                    RevisionRow.document_id == item.document_id,
                    RevisionRow.revision < item.revision,
                    RevisionRow.purged_at.is_(None),
                    CandidateRow.tenant_id == scope.tenant_id,
                    CandidateRow.id == line["candidate_ids"][0],
                    CandidateRow.page_index == page["page_index"],
                    CandidateRow.engine_id == "E09",
                    CandidateRow.purged_at.is_(None),
                )
                .one_or_none()
            )
            if not origin or not origin.job_id:
                return None
            source = origin.ir
            job_id = origin.job_id
            index = str(page["page_index"])
            if not source["page_artifacts"].get(index) or source["page_artifacts"][index] != bundle[
                "page_artifacts"
            ].get(index):
                return None
        for ref in source.get("repair", {}).get(f"{kind}_rereads", []):
            if (
                ref["page_index"] != page["page_index"]
                or ref["source_candidate_id"] not in line["candidate_ids"][:1]
            ):
                continue
            row = (
                s.query(CandidateRow)
                .filter_by(
                    tenant_id=scope.tenant_id,
                    job_id=job_id,
                    id=ref["candidate_id"],
                    page_index=page["page_index"],
                    engine_id="E09",
                    purged_at=None,
                )
                .one_or_none()
            )
            if row is None:
                return None
            c = row.data
            if (
                not c.get("polygon")
                or c.get("granularity") != "line"
                or c.get("repair_accepted") is not False
            ):
                return None
            if kind in ("name", "format"):
                field = next((f for f in bundle["fields"] if f["name"] == _field_name(item.target)), None)
                if (
                    not field
                    or (kind == "name" and "LOW_SCORE_NAME" not in field["reasons"])
                    or not field["raw"]
                    or not line.get("polygon")
                    or not line.get("text_span")
                    or line["atom_id"] != item.atom_id
                    or len(line["candidate_ids"]) != 1
                    or len(field["evidence"]) != 1
                ):
                    return None
                end = line["text_span"][1]
                start = end - len(field["raw"])
                ref = field["evidence"][0]
                if (
                    ref["atom_id"] != item.atom_id
                    or list(ref.get("text_span") or []) != [start, end]
                    or bundle["document"]["text"][start:end] != field["raw"]
                ):
                    return None
                ranges = [
                    [w["text_span"][0] - start, w["text_span"][1] - start]
                    for w in page["atoms"]
                    if w["kind"] == "word"
                    and w.get("parent_id") == item.atom_id
                    and w.get("polygon")
                    and w.get("text_span")
                    and (w["attributes"].get("weak_word_v1") or w["attributes"].get("weak_name_word_v2"))
                ]

                def box(points: list[list[float]]) -> tuple[float, float, float, float]:
                    x, y = zip(*points, strict=True)
                    return min(x), min(y), max(x), max(y)

                if kind == "format":
                    if ref["page_index"] != page["page_index"] or ref["artifact_id"] != bundle[
                        "page_artifacts"
                    ].get(str(page["page_index"])):
                        return None
                    hint = alternate_format(
                        field, line["text"], c["text"], box(line["polygon"]), box(c["polygon"])
                    )
                    return (
                        {**hint, "engine": row.engine_id, "candidate_id": row.id, "polygon": c["polygon"]}
                        if hint
                        else None
                    )
                change = alternate_name(
                    field["name"], line["text"], c["text"], ranges, box(line["polygon"]), box(c["polygon"])
                )
                if not change:
                    return None
                return {
                    "engine": row.engine_id,
                    "candidate_id": row.id,
                    "original": field["raw"],
                    "value": change[0],
                    "index": change[1],
                    "polygon": c["polygon"],
                }
            summary_checked = not leading_digit_candidate(line["text"], c["text"])
            if summary_checked and not invoice_total_candidate(
                line["text"],
                c["text"],
                (
                    (a["text"], bool(a.get("polygon") and a.get("candidate_ids")))
                    for a in page["atoms"]
                    if a["kind"] == "line"
                ),
            ):
                return None
            return {
                **({"summary_checked": True} if summary_checked else {}),
                **({"inserted_mark": mark} if (mark := inserted_mark(line["text"])) else {}),
                "engine": row.engine_id,
                "candidate_id": row.id,
                "raw": c["text"],
                "value": c["text"].replace(",", ""),
                "polygon": c["polygon"],
            }
    return None


def _reread_digest(kind: str, base: str, proposal: dict[str, Any]) -> str:
    payload = json.dumps([f"{kind}_reread_v1", base, proposal], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _written_reread(
    s: Session, scope: TenantScope, item: ReviewItem, bundle: dict[str, Any], field: dict[str, Any]
) -> dict[str, Any] | None:
    """Bind only an unaccepted candidate for the exact cited line and current review."""
    words = field["cny_check"]
    if (
        words.get("continuation")
        or "ending_raw" in words
        or words["status"] != "unreadable"
        or words["computed"] is not None
        or _hidden(scope)
    ):
        return None
    ev = words["citation"]
    page_index = ev["page_index"]
    page = next((p for p in bundle["document"]["pages"] if p["page_index"] == page_index), None)
    if not page or ev["artifact_id"] != bundle.get("page_artifacts", {}).get(str(page_index)):
        return None
    atoms = {a["atom_id"]: a for a in page["atoms"]}
    atom = atoms.get(ev["atom_id"])
    if not atom:
        return None
    line = atom if atom["kind"] == "line" else atoms.get(atom.get("parent_id"))
    if not line or line["kind"] != "line" or not line.get("polygon") or not line.get("candidate_ids"):
        return None
    source = line["candidate_ids"][0]
    refs = [
        r
        for r in bundle.get("repair", {}).get("written_rereads", [])
        if r["page_index"] == page_index and r["source_candidate_id"] == source
    ]
    if len(refs) != 1:
        return None
    candidate = refs[0]["candidate_id"]
    rows = {
        row.id: row.data
        for row in s.query(CandidateRow)
        .filter_by(
            tenant_id=scope.tenant_id,
            job_id=item.job_id,
            page_index=page_index,
            engine_id="E09",
            purged_at=None,
        )
        .filter(CandidateRow.id.in_([source, candidate]))
    }
    if not rows.get(source) or rows[source]["text"] != line["text"] or candidate not in rows:
        return None
    data = rows[candidate]
    xs, ys = zip(*line["polygon"], strict=True)
    reading = verified_reading(line["text"], (min(xs), min(ys), max(xs), max(ys)), data)
    if not reading or data.get("repair_accepted") is not False:
        return None
    raw, computed = reading
    digits = (field.get("raw") or "").strip().removeprefix("￥").removeprefix("¥").strip()
    status = "unreadable"
    if DECIMAL.fullmatch(digits):
        status = "match" if Decimal(computed) == Decimal(digits.replace(",", "")) else "mismatch"
    return dict(
        method=data["engine_version"],
        candidate_id=candidate,
        raw=raw,
        computed=computed,
        status=status,
        polygon=data["polygon"],
    )


def _printed_tax(bundle: dict[str, Any], item: ReviewItem) -> tuple[dict[str, str], str] | None:
    """Bind the displayed arithmetic to a single original line and its exact gross span."""
    if item.target != "field:amount" or bundle.get("split") or not item.atom_id:
        return None
    field = next((f for f in bundle["fields"] if f["name"] == "amount"), None)
    if not field or field.get("unit") != "CNY" or not field.get("evidence"):
        return None
    ref = field["evidence"][0]
    if ref["atom_id"] != item.atom_id:
        return None
    for page in bundle["document"]["pages"]:
        if page["page_index"] != ref["page_index"]:
            continue
        for atom in page["atoms"]:
            if atom["atom_id"] != item.atom_id or atom["kind"] != "line" or not atom.get("text_span"):
                continue
            text = atom["text"]
            form = printed_total(fold_brackets(text))
            if not form or not form.breakdown or text[slice(*form.digits)] != field["raw"]:
                return None
            if [atom["text_span"][0] + p for p in form.digits] != list(ref.get("text_span") or []):
                return None
            if detail := tax_detail(form.breakdown, form.number):
                payload = json.dumps(["printed_tax_v1", ref, text, detail], sort_keys=True)
                return {**detail, "gross": field["raw"]}, hashlib.sha256(payload.encode()).hexdigest()
    return None


def _cny_digest(digest: str, field: dict[str, Any], visual: dict[str, Any] | None) -> str:
    if visual:
        digest = hashlib.sha256(
            json.dumps(["visual_cny_v1", digest, visual], sort_keys=True).encode()
        ).hexdigest()
    payload = json.dumps(
        ["cny_words_v1", digest, field["raw"], field["evidence"], field["cny_check"]], sort_keys=True
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _source_box(candidate: dict[str, Any]) -> dict[str, Any]:
    """Only expose measured line coordinates. Never infer them from the selected atom."""
    polygon = candidate.get("polygon")
    if candidate.get("localization") != "native" or not polygon:
        return {}
    try:
        validate_polygon(polygon)
        if polygon_bbox(polygon).area:
            return {"polygon": polygon}
    except (TypeError, ValueError):
        pass
    return {}


def _source_receipt(
    doc: dict[str, Any],
    handles: list[str],
    required: set[str],
    retrieval_digest: str,
    *,
    warnings: dict[str, str] | None = None,
) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    """Bind the actual visible readings to the retrieval, without storing OCR text in receipts."""
    selected = set(handles)
    lines = {
        key: atom
        for page in doc["pages"]
        for atom in page["atoms"]
        if atom["kind"] == "line"
        and (key := handle(doc["document_id"], doc["revision"], atom["atom_id"])) in selected
    }
    sources, spanning = line_sources(doc, list(lines.values()))
    readings = {}
    digest = hashlib.sha256()
    digest.update(json.dumps(["source_readings_v1", retrieval_digest, sorted(required), handles]).encode())
    for key in handles:
        if key not in lines:
            continue
        line = lines[key]
        refs = sources[line["atom_id"]]
        differences = number_differences(
            [(c["engine_id"], c["text"]) for c in refs if c["candidate_id"] not in spanning]
        )
        observed = [
            {
                "engine": c["engine_id"],
                "text": c["text"],
                **({"scope": "multiple_regions"} if c["candidate_id"] in spanning else {}),
                **_source_box(c),
                **(
                    {"number_spans": differences[c["engine_id"]]}
                    if c["candidate_id"] not in spanning and c["engine_id"] in differences
                    else {}
                ),
            }
            for c in refs
        ]
        issue = line.get("attributes", {}).get("ocr_overlap")
        if issue in ("number", "text") and any(c["candidate_id"] in spanning for c in refs):
            digest.update(json.dumps(["ocr_overlap", key, issue]).encode())
            if warnings is not None:
                warnings[key] = issue
        readings[key] = observed
        digest.update(
            json.dumps(
                [
                    key,
                    line["page_index"],
                    line.get("text"),
                    line.get("polygon"),
                    [c["candidate_id"] for c in refs],
                    observed,
                ],
                ensure_ascii=False,
            ).encode()
        )
    return digest.hexdigest(), readings


def _band_lines(
    s: Session,
    scope: TenantScope,
    item: ReviewItem,
    region: dict[str, Any],
    *,
    polygons: list[Any] | None = None,
) -> list[str] | None:

    idx = region["page_index"]
    ids = region["candidate_ids"]
    engine = region.get("engine") or "E02"
    if engine not in {"E02", "E10"}:
        return None
    if not 1 <= len(ids) <= 32 or len(set(ids)) != len(ids):
        return None
    rows = (
        s.query(CandidateRow)
        .filter_by(
            tenant_id=scope.tenant_id, job_id=item.job_id, engine_id=engine, page_index=idx, purged_at=None
        )
        .filter(CandidateRow.id.in_(ids))
        .all()
    )
    if len(rows) != len(ids) or len({r.attempt_id for r in rows}) != 1:
        return None
    by_id = {r.id: r.data for r in rows}
    if engine == "E10":
        from omniocr.repair.mobile_band import digest

        if item.target not in ("field:amount", "field:sign_date") or any(
            row.data.get("attempt_id") != row.attempt_id or row.data.get("repair_accepted") is not False
            for row in rows
        ):
            return None
        proof = digest(region, [by_id[key] for key in ids], signing=item.target == "field:sign_date")
        if not proof or proof != region["digest"]:
            return None
        if polygons is not None:
            polygons.extend(by_id[key]["polygon"] for key in ids)
        return [by_id[key]["text"] for key in ids]
    if any(
        c.get("repair_accepted") is not False or c.get("granularity") != "line" or c.get("polygon")
        for c in by_id.values()
    ):
        return None
    return [by_id[key]["text"] for key in ids]


def _verified_band(
    s: Session,
    scope: TenantScope,
    item: ReviewItem,
    region: dict[str, Any],
    *,
    polygons: list[Any] | None = None,
) -> tuple[dict[str, str], list[str], bool] | None:
    from omniocr.repair.price_band import reading_digest, regional_reading

    if polygons is None:
        polygons = []
    lines = _band_lines(s, scope, item, region, polygons=polygons)
    if not lines:
        return None
    if region.get("engine") == "E10":
        from omniocr.repair.mobile_band import price_reading

        return (
            (local, lines, False)
            if (local := price_reading(lines, polygons, agreement="CNY_AGREEMENT_SCOPE" in item.reason_codes))
            else None
        )
    legacy = region["digest"] not in {reading_digest(lines), reading_digest(lines, previous=True)}
    if legacy and reading_digest(lines, legacy=True) != region["digest"]:
        return None
    if not (pair := regional_reading(lines, legacy=legacy)):
        return None
    return pair, lines, legacy


def _price_bands(
    s: Session, scope: TenantScope, item: ReviewItem, bundle: dict[str, Any], hits: list[dict[str, Any]]
) -> str | None:
    """Only reveal the pair beside an observed anchor. A band is not a value location."""

    if _hidden(scope) or item.target != "field:amount" or bundle.get("split"):
        return None
    observed = []
    for region in bundle.get("repair", {}).get("price_bands", [])[:8]:
        idx = region["page_index"]
        anchors = {region["atom_id"]}
        if item.atom_id:
            anchors.update(
                a["atom_id"]
                for page in bundle["document"]["pages"]
                if page["page_index"] == idx
                for a in page["atoms"]
                if a["kind"] == "word"
                and a.get("parent_id") == region["atom_id"]
                and a["atom_id"] == item.atom_id
            )
        hit = next(
            (
                h
                for h in hits
                if h["atom_id"] in anchors
                and h["page_index"] == idx
                and h["kind"] in ("line", "word")
                and h.get("polygon")
            ),
            None,
        )
        if not hit or not bundle["page_artifacts"].get(str(idx)):
            continue
        polygons: list[Any] = []
        verified = _verified_band(s, scope, item, region, polygons=polygons)
        if verified is None:
            continue
        pair, lines, legacy = verified
        x, y, r, b = region["roi"]
        if region.get("engine") == "E10" and not all(
            x <= px <= r and y <= py <= b for px, py in hit["polygon"]
        ):
            continue
        hit["price_band"] = {
            **pair,
            "engine": region.get("engine") or "E02",
            "region": [[x, y], [r, y], [r, b], [x, b]],
        }
        if polygons and pair.get("digits"):
            from omniocr.repair.mobile_band import crop_markers, numeric_lines

            if positions := numeric_lines(lines, pair["digits"], polygons):
                hit["price_band"]["markers"] = crop_markers(region, polygons, positions)
        if region.get("engine") == "E10" and pair["status"] != "match":
            for other in hits:
                if other.get("price_hint", {}).get("label_atom") == region["atom_id"]:
                    other.pop("price_hint", None)
        if pair.get("role") == "gross":
            first = compare_price_line(bundle["document"], hits, region, pair["digits"], lines, legacy=legacy)
            if first:
                hit["price_band"]["first_read"] = first
            if (
                pair["status"] != "match"
                or pair.get("tax_status") == "mismatch"
                or (
                    first
                    and (
                        first["status"] != "match"
                        or first.get("words_status") == "mismatch"
                        or first.get("uncertain_marker")
                        or first.get("section_status")
                    )
                )
            ):
                for other in hits:
                    if other.get("price_hint", {}).get("label_atom") == region["atom_id"] or (
                        first and other["atom_id"] == first["atom_id"]
                    ):
                        other.pop("price_hint", None)
        # The selected page line can be E10 even when E09 saw a different
        # number. A matching mobile reread cannot silence that disagreement.
        if polygons and (not hit["price_band"].get("first_read") or pair["status"] == "match"):
            from omniocr.review.gross_readings import compare_gross

            comparison = compare_gross(bundle["document"], hits, region, lines, polygons)
            if comparison:
                matrix, binding = comparison
                band = hit["price_band"]
                # Keep the simpler display for existing first reads. Only a fully
                # aligned, independently corroborated number may gain a draft.
                if corroborated(matrix, band, lines) and matrix["atom_id"] != hit["atom_id"]:
                    band["corroborated_atom"] = matrix["atom_id"]
                elif (
                    band.get("first_read")
                    and matrix["status"] != "different"
                    and not re.fullmatch(r"[0-9]{1,6}\n[0-9]{2,11}(?:[.．][0-9]{2})?", band.get("digits", ""))
                ):
                    comparison = None
            if comparison:
                from omniocr.repair.mobile_band import crop_markers

                matrix, binding = comparison
                hit["price_band"]["comparison_rows"] = matrix
                # A comparison is not authority to populate a numeric shortcut.
                for other in hits:
                    if other.get("price_hint", {}).get("label_atom") == region["atom_id"]:
                        other.pop("price_hint", None)
                if "markers" not in hit["price_band"]:
                    hit["price_band"]["markers"] = crop_markers(region, polygons, [matrix["crop_line"]])
                observed.append(["gross-observed-v1", binding])
        observed.append([hit["handle"], region, hit["price_band"]])
    if not observed:
        return None
    return hashlib.sha256(json.dumps(observed, sort_keys=True).encode()).hexdigest()


def _date_bands(
    s: Session, scope: TenantScope, item: ReviewItem, bundle: dict[str, Any], hits: list[dict[str, Any]]
) -> str | None:
    from omniocr.repair.date_band import date_cue, reading_digest, regional_date

    if _hidden(scope) or item.target != "field:sign_date" or bundle.get("split"):
        return None
    shown = []
    for region in bundle.get("repair", {}).get("date_bands", [])[:8]:
        idx = region["page_index"]
        hit = next(
            (
                h
                for h in hits
                if h["page_index"] == idx
                and h["atom_id"] == region["atom_id"]
                and h["kind"] == "line"
                and h.get("polygon")
                and date_cue(h["text"])
            ),
            None,
        )
        if not hit or not bundle["page_artifacts"].get(str(idx)):
            continue
        polygons: list[Any] = []
        lines = _band_lines(s, scope, item, region, polygons=polygons)
        if not lines or (region.get("engine") != "E10" and reading_digest(lines, region) != region["digest"]):
            continue
        x, y, r, b = region["roi"]
        if not (
            x == 0
            and 0 <= y < b <= y + 640
            and all(x <= px <= r and y <= py <= b for px, py in hit["polygon"])
        ):
            continue
        pair = regional_date(lines)
        first = regional_date([hit["text"]])
        if pair["status"] == "day" and first["status"] == "day":
            pair["comparison"] = "match" if first["normalized"] == pair["normalized"] else "mismatch"
        hit["date_band"] = {
            **pair,
            "engine": region.get("engine") or "E02",
            "region": [[x, y], [r, y], [r, b], [x, b]],
        }
        if pair["status"] in ("multiple", "day", "month", "image"):
            from omniocr.repair.mobile_band import crop_markers, date_options

            options = date_options(lines)
            if options and polygons:
                positions = list(dict.fromkeys(o["line"] for o in options))
                hit["date_band"]["markers"] = crop_markers(region, polygons, positions)
            if options and pair["status"] in ("multiple", "image"):
                hit["date_band"]["options"] = options
        shown.append([hit["handle"], region, hit["date_band"]])
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest() if shown else None


def _bound_receipt(repo: Repo, scope: TenantScope, item: ReviewItem, receipt_id: str) -> EvidenceReceiptRow:
    receipt = repo.get(EvidenceReceiptRow, receipt_id)
    if (
        receipt is None
        or receipt.document_id != item.document_id
        or receipt.revision != item.revision
        or receipt.purged_at is not None
        or receipt.principal_id != scope.principal_id
        or receipt.review_item_id != item.id
        or receipt.item_version != item.version
    ):
        raise ReviewError("EVIDENCE_NOT_OBSERVED", "receipt is missing, foreign or for an older version")
    return receipt


def _cost_scope_hold(field: dict[str, Any], bundle: dict[str, Any], hits: list[dict[str, Any]]) -> bool:
    """A reread can veto acceptance, never replace the page value or add an independent vote."""
    if "CNY_COST_SCOPE" not in field.get("reasons", []):
        return False
    regions = bundle.get("repair", {}).get("price_bands", [])
    if not regions:
        return False
    citation = field["cny_check"]["citation"]
    anchor = citation["atom_id"]
    if (
        len(regions) != 1
        or regions[0].get("atom_id") != anchor
        or regions[0].get("page_index") != citation["page_index"]
    ):
        return True
    band = next((hit.get("price_band") for hit in hits if hit["atom_id"] == anchor), None)
    if (
        not band
        or band.get("engine") != "E10"
        or band.get("role") != "gross"
        or band.get("status") != "match"
    ):
        return True
    matrix = band.get("comparison_rows") or {}
    first = band.get("first_read") or {}
    return bool(
        band.get("computed") != field.get("normalized")
        or band.get("tax_status") == "mismatch"
        or matrix.get("status", "same_digits") != "same_digits"
        or any(row.get("words_conflict") or row.get("marker_unclear") for row in matrix.get("readings", []))
        or first.get("status", "match") != "match"
        or first.get("uncertain_marker")
        or first.get("words_status") == "mismatch"
        or first.get("section_status")
    )


def _verify_bands(
    s: Session, scope: TenantScope, item: ReviewItem, bundle: dict[str, Any], receipt: EvidenceReceiptRow
) -> list[dict[str, Any]]:
    """Rebuild only the regional readings actually shown beside the observed sources."""
    signing = item.target == "field:sign_date"
    expected = receipt.coverage.get("date_band_digest" if signing else "price_band_digest")
    if not expected:
        return []
    wanted = set(receipt.handles)
    sources = {}
    for page in bundle["document"]["pages"]:
        for atom in page["atoms"]:
            key = handle(item.document_id, item.revision, atom["atom_id"])
            if key in wanted:
                sources[key] = {
                    "handle": key,
                    "atom_id": atom["atom_id"],
                    "text": atom["text"],
                    "kind": atom["kind"],
                    "page_index": page["page_index"],
                    "polygon": atom.get("polygon"),
                }
    hits = [sources[key] for key in receipt.handles if key in sources]
    resolve = _date_bands if signing else _price_bands
    if resolve(s, scope, item, bundle, hits) != expected:
        raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload the regional comparison")
    return hits


def _missing_source(field: dict[str, Any]) -> bool:
    # A derived amount is not a transcription of a value in the document.
    if (field.get("provenance") or {}).get("kind") == "derived" and not field.get("evidence"):
        return True
    # Unsupported proposals have no usable evidence either. Require the same
    # explicit line/region selection as a field with no proposal at all.
    return field.get("disposition") == "missing" or (
        field.get("disposition") == "unsupported" and not field.get("evidence")
    )


def _field_name(target: str | None) -> str | None:
    return target.split(":", 1)[1] if target and target.startswith("field:") else None


def _gap_region(bundle: dict[str, Any], page: int, index: int) -> dict[str, Any] | None:
    """Only existing verification gaps on a readable render. Never accept client geometry."""
    key = str(page)
    artifact = bundle.get("page_artifacts", {}).get(key)
    report = bundle["verification"].get("coverage", {}).get(key, {})
    boxes = report.get("gap_regions", [])
    if not artifact or not 0 <= index < len(boxes):
        return None
    x, y, right, bottom = boxes[index]
    if not (0 <= x < right and 0 <= y < bottom):
        return None
    return {
        "page_index": page,
        "gap_index": index,
        "artifact_id": artifact,
        "coordinate_space": "original_render_px",
        "polygon": [[x, y], [right, y], [right, bottom], [x, bottom]],
    }


def _coverage_page(item: ReviewItem | None) -> int | None:
    if (
        item
        and item.target
        and item.target.startswith("page:")
        and any(code.startswith("COVERAGE_GAP:") for code in item.reason_codes)
    ):
        index = item.target[5:]
        if not index.isdecimal():
            raise ReviewError("EVIDENCE_NOT_OBSERVED", "invalid page")
        return int(index)
    return None


def _page_source(repo: Repo, bundle: dict[str, Any], page: int) -> dict[str, Any]:
    """Resolve the immutable image and verify that observed gap geometry remains current."""
    key = str(page)
    artifact = bundle.get("page_artifacts", {}).get(key)
    ref = repo.get(Artifact, artifact) if artifact else None
    doc = bundle["document"]
    frame = next((p for p in doc["pages"] if p["page_index"] == page), None)
    boxes = bundle["verification"].get("coverage", {}).get(key, {}).get("gap_regions", [])
    if (
        not ref
        or not ref.visible
        or ref.tombstoned_at
        or ref.purged_at
        or not frame
        or not boxes
        or frame.get("render_artifact_id") != ref.id
        or frame.get("render_sha256") != ref.sha256
    ):
        raise ReviewError("EVIDENCE_NOT_OBSERVED", "page evidence unavailable")
    source = json.dumps(
        [doc["document_id"], doc["revision"], page, ref.id, ref.sha256, boxes], sort_keys=True
    )
    return {
        "page_index": page,
        "artifact_id": ref.id,
        "count": len(boxes),
        "source_digest": hashlib.sha256(source.encode()).hexdigest(),
    }


def _page_regions(
    repo: Repo, bundle: dict[str, Any], item: ReviewItem, page: int, request: EvidenceRequest
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    source = _page_source(repo, bundle, page)
    offset = 0
    if request.previous_receipt_id:
        prior = repo.get(EvidenceReceiptRow, request.previous_receipt_id)
        view = prior.coverage.get("page_view") if prior else None
        if (
            not prior
            or prior.purged_at
            or prior.review_item_id != item.id
            or prior.revision != item.revision
            or prior.document_id != item.document_id
            or prior.item_version != item.version
            or prior.principal_id != repo.scope.principal_id
            or not view
            or view.get("source_digest") != source["source_digest"]
            or not 0 < view["end"] < source["count"]
        ):
            raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload coverage regions")
        offset = view["end"]
    end = min(source["count"], offset + request.query.limit)
    regions = []
    for index in range(offset, end):
        region = _gap_region(bundle, page, index)
        if not region:
            raise ReviewError("EVIDENCE_NOT_OBSERVED", "unavailable coverage region")
        regions.append(region)
    return {**source, "offset": offset, "end": end}, regions


def _gap_digest(doc: dict[str, Any], region: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(
            ["review_gap_v1", doc["document_id"], doc["revision"], doc["source_sha256"], region],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def _selected_gap(receipt: EvidenceReceiptRow | None, bundle: dict[str, Any]) -> dict[str, Any] | None:
    if not receipt or receipt.purged_at or receipt.handles:
        return None
    ref = receipt.coverage.get("selected_gap")
    if not ref:
        return None
    region = _gap_region(bundle, ref["page_index"], ref["gap_index"])
    if region and _gap_digest(bundle["document"], region) == receipt.digest:
        return region
    return None


def _selected_line(receipt: EvidenceReceiptRow | None) -> str | None:
    if not receipt or receipt.purged_at or not receipt.coverage.get("complete"):
        return None
    refs = receipt.coverage.get("required", [])
    if len(refs) != 1 or receipt.handles != [handle(receipt.document_id, receipt.revision, refs[0])]:
        return None
    return str(refs[0])


def _line_citation(bundle: dict[str, Any], line: dict[str, Any], value: str) -> list[dict[str, Any]]:
    """Only quote a unique literal span. Manual transcriptions may differ from OCR."""
    text = line.get("text") or ""
    span = line.get("text_span")
    doc = bundle["document"]
    artifact = bundle["page_artifacts"].get(str(line["page_index"]))
    if not artifact or not span or not value or text.count(value) != 1:
        return []
    offset = text.index(value)
    if clipped_amount(text, offset, offset + len(value)):
        return []
    # A substring of a longer amount or identifier cannot ground a different value.
    left = text[offset - 1 : offset] if offset else ""
    right = text[offset + len(value) : offset + len(value) + 1]
    if any(ch and (ch.isalnum() or ch in ".,，．-/_") for ch in (left, right)):
        return []
    start = span[0] + offset
    end = start + len(value)
    if end > span[1] or doc["text"][start:end] != value:
        return []
    ref = EvidenceRef(
        document_id=doc["document_id"],
        revision=doc["revision"],
        page_index=line["page_index"],
        atom_id=line["atom_id"],
        source_sha256=doc["source_sha256"],
        candidate_id=None,
        artifact_id=artifact,
        transform_chain_id=None,
        text_span=(start, end),
        text_stream_id=doc["text_stream_id"],
        polygon=line["polygon"],
        granularity="line",
        localization=line["localization"],
        error_bound_px=line.get("error_bound_px"),
    )
    return [ref.model_dump(mode="json")]


def _wrapped_refs(
    bundle: dict[str, Any],
    receipt: EvidenceReceiptRow,
    value: str | None,
    allowed: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Rebuild an exact two-line selection. Never quote a joined string as a literal."""
    ids = receipt.coverage.get("required", [])
    if receipt.purged_at or not receipt.coverage.get("complete") or len(ids) != 2 or bundle.get("split"):
        return []
    check = retrieve(bundle, EvidenceQuery(required=ids), allowed_pages=allowed)
    if check.digest != receipt.digest or check.handles() != receipt.handles or len(check.hits) != 2:
        return []
    hits = [h.to_json() for h in check.hits]
    attach_price_hints(bundle, hits)
    pair = hits[0].get("wrapped_digits")
    if (
        not pair
        or pair["status"] != "agree"
        or pair["computed"] != value
        or pair["tail_atom"] != hits[1]["atom_id"]
    ):
        return []
    lines = {
        a["atom_id"]: a
        for page in bundle["document"]["pages"]
        if page["page_index"] == hits[0]["page_index"]
        for a in page["atoms"]
        if a["atom_id"] in ids
    }
    refs = [
        ref
        for hit, part in zip(hits, ("head", "tail"), strict=True)
        if hit["atom_id"] in lines
        for ref in _line_citation(bundle, lines[hit["atom_id"]], pair[part])
    ]
    return refs if len(refs) == 2 else []


def _corrected_evidence(field: dict[str, Any], value: str | None) -> list[dict[str, Any]]:
    """Match only stored citations. A typed value does not identify a page by itself."""
    if not value:
        return []
    review = field["review"]
    if value == review["source_normalized"]:
        return list(review["source_evidence"])
    matches = [a for a in field.get("alternatives", []) if a.get("value") == value]
    if len(matches) != 1:
        return []
    # Older results flagged only the field, so the role of each alternative is unknown.
    if matches[0].get("invoice_reference", "INVOICE_REFERENCE" in field.get("reasons", [])):
        return []
    citation = matches[0].get("citation")
    if not citation or citation.get("atom_id") != matches[0].get("atom_id"):
        return []
    return [citation]


def apply_decisions(
    bundle: dict[str, Any], decisions: list[ReviewDecisionRow], *, session: Session | None = None
) -> dict[str, Any]:
    """Overlay of human decisions on a revision bundle, for exports; the stored revision is untouched."""
    out = {**bundle, "fields": copy.deepcopy(bundle.get("fields", []))}
    fields = {f["name"]: f for f in out.get("fields", [])}
    corrections = [
        d
        for d in decisions
        if d.decision == "correct"
        and d.stage in EFFECTIVE_STAGES
        and _missing_source(fields.get(_field_name(d.target) or "", {}))
    ]
    receipts: dict[str, EvidenceReceiptRow] = {}
    lines: dict[str, dict[str, Any]] = {}
    if corrections and session is not None:
        receipts = {
            r.id: r
            for r in session.query(EvidenceReceiptRow)
            .filter(
                EvidenceReceiptRow.tenant_id == corrections[0].tenant_id,
                EvidenceReceiptRow.workspace_id == corrections[0].workspace_id,
                EvidenceReceiptRow.document_id == corrections[0].document_id,
                EvidenceReceiptRow.revision == corrections[0].revision,
                EvidenceReceiptRow.id.in_([d.receipt_id for d in corrections]),
            )
            .all()
        }
        lines = {
            a["atom_id"]: a for p in bundle["document"]["pages"] for a in p["atoms"] if a["kind"] == "line"
        }
    correction_ids = {d.id for d in corrections}
    for d in sorted(decisions, key=lambda d: (d.created_at, d.id)):
        if d.stage not in EFFECTIVE_STAGES:
            continue
        f = fields.get(_field_name(d.target) or "")
        if f is None:
            continue
        selected_line = None
        selected_pair = None
        gross = None
        pair_refs: list[dict[str, Any]] = []
        legacy = False
        region = None
        if d.id in correction_ids and session is not None:
            source = receipts.get(d.receipt_id)
            if source and source.coverage.get("selection_version") in (2, 3):
                if (
                    source.principal_id != d.decided_by
                    or source.review_item_id != d.review_item_id
                    or d.target != "field:amount"
                ):
                    continue
                if source.coverage["selection_version"] == 3:
                    gross = selected_gross(bundle, source, d.value)
                    if not gross:
                        continue
                else:
                    selected_pair = selected_amount(bundle, source, d.value)
                    if not selected_pair:
                        continue
            region = _selected_gap(source, bundle)
            legacy = bool(source and not source.purged_at and not source.coverage.get("selection_version"))
            selected_line = lines.get(_selected_line(source) or "")
            if source and source.coverage.get("wrapped_selection"):
                if source.coverage.get("selection_version") != 1 or d.target != "field:amount":
                    continue
                pair_refs = _wrapped_refs(bundle, source, d.value)
                if not pair_refs:
                    continue
            if (
                not legacy
                and selected_pair is None
                and gross is None
                and not pair_refs
                and region is None
                and (
                    selected_line is None
                    or not bundle["page_artifacts"].get(str(selected_line["page_index"]))
                )
            ):
                # Do not expose a human transcription when its source is no longer visible.
                continue
        original = f.get("review") or {}
        f["review"] = {
            "decision_id": d.id,
            "decision": d.decision,
            "by": d.decided_by,
            "source_raw": original.get("source_raw", f.get("raw")),
            "source_normalized": original.get("source_normalized", f.get("normalized")),
        }
        if d.decision in {"correct", "reject"}:
            review = f["review"]
            for key in ("evidence", "provenance", "p_correct", "derivation"):
                if key in f or f"source_{key}" in original:
                    review[f"source_{key}"] = original.get(f"source_{key}", f.get(key))
            review.setdefault("source_evidence", [])
            f.pop("derivation", None)
            f["p_correct"] = None
            f["provenance"] = {"kind": "human_review"}
            f["evidence"] = _corrected_evidence(f, d.value) if d.decision == "correct" else []
        if d.decision == "correct":
            if pair_refs:
                f["evidence"] = pair_refs
            if region:
                f["review"]["visual_region"] = region
            if gross:
                f["review"]["gross_selection"] = gross.view
                f["review"]["gross_clause"] = gross.clause
                f["evidence"] = [gross.citation]
            if selected_pair:
                f["review"]["amount_pair"] = {**selected_pair.view, "words_citation": selected_pair.words}
                f["evidence"] = selected_pair.figures
            if selected_line is not None and not legacy:
                f["evidence"] = _line_citation(bundle, selected_line, d.value)
                if not f["evidence"]:
                    page = selected_line["page_index"]
                    f["review"]["visual_region"] = {
                        "page_index": page,
                        "atom_id": selected_line["atom_id"],
                        "polygon": selected_line["polygon"],
                        "artifact_id": bundle["page_artifacts"][str(page)],
                        "coordinate_space": "original_render_px",
                    }
            f["raw"] = f["normalized"] = d.value
            f["disposition"] = "accepted"
            f["reasons"] = sorted({*f.get("reasons", []), "REVIEW_CORRECTED"})
        elif d.decision == "reject":
            f["raw"] = f["normalized"] = None
            f["disposition"] = "missing"
            f["reasons"] = sorted({*f.get("reasons", []), "REVIEW_REJECTED"})
        else:
            f["disposition"] = "accepted"
            f["reasons"] = sorted({*f.get("reasons", []), "REVIEW_ACCEPTED"})
    prune_calculations(out["fields"])
    return out


def revision_decisions(
    s: Session, tenant_id: str, document_id: str, revision: int
) -> list[ReviewDecisionRow]:
    return list(
        s.query(ReviewDecisionRow)
        .filter(
            ReviewDecisionRow.tenant_id == tenant_id,
            ReviewDecisionRow.document_id == document_id,
            ReviewDecisionRow.revision == revision,
            ReviewDecisionRow.stage.in_(EFFECTIVE_STAGES),
        )
        .order_by(ReviewDecisionRow.created_at, ReviewDecisionRow.id)
        .all()
    )


class ReviewService:
    def __init__(self, db: Database, store: ArtifactStore | None = None) -> None:
        self.db = db
        self.store = store

    def band_image(self, scope: TenantScope, item_id: str, receipt_id: str, page: int) -> bytes:
        """Only serve the actual OCR input associated with a visible regional comparison."""
        from omniocr.observability.replay import verify_raster_receipt

        authorize(scope, "jobs:read")
        authorize(scope, "evidence:read")
        authorize(scope, "evidence:sensitive")
        unavailable = ReviewError("EVIDENCE_NOT_OBSERVED", "reload the regional comparison")
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            item, latest = self._item(s, scope, item_id)
            self._check_open(item, latest)
            who = holder(item, now())
            if who and who != scope.principal_id:
                raise ReviewError("NOT_ASSIGNED", "item is assigned to another reviewer", 403)
            receipt = _bound_receipt(repo, scope, item, receipt_id)
            rev = self._revision(s, scope, item.document_id, item.revision)
            hits = _verify_bands(s, scope, item, rev.ir, receipt)
            kind = "date_band" if item.target == "field:sign_date" else "price_band"
            regions = [
                r
                for r in rev.ir.get("repair", {}).get(kind + "s", [])[:8]
                if r.get("engine") == "E10" and r["page_index"] == page
            ]
            if (
                self.store is None
                or len(regions) != 1
                or not any(h["page_index"] == page and h.get(kind, {}).get("engine") == "E10" for h in hits)
            ):
                raise unavailable
            region = regions[0]
            inv = repo.get(Invocation, region["invocation_id"])
            doc = repo.get(Document, item.document_id)
            first = repo.get(CandidateRow, region["candidate_ids"][0])
            if (
                not inv
                or not doc
                or not first
                or inv.job_id != item.job_id
                or inv.state != "succeeded"
                or inv.provider != "E10"
                or inv.tool != "ocr.recognize_roi"
                or not inv.result_artifact_id
                or len(inv.materialized or []) != 1
            ):
                raise unavailable
            try:
                meta, raw = self.store.read(repo, inv.result_artifact_id, include_hidden=True)
                if meta.job_id != item.job_id or meta.kind != "engine_result":
                    raise unavailable
                result = json.loads(raw)
                tile, data = self.store.read(repo, inv.materialized[0], include_hidden=True)
                raster = verify_raster_receipt(repo, inv, result, tile)
                projection = result["coordinate_mapping"]
                if (
                    not raster
                    or raster.page != page
                    or raster.dpi != 400
                    or raster.source != doc.sha256
                    or raster.roi != tuple(region["roi"])
                    or projection["base_roi"] != region["roi"]
                    or projection["roi_to_base"]
                    != [[0.5, 0, region["roi"][0]], [0, 0.5, region["roi"][1]], [0, 0, 1]]
                    or projection["domain"] != [0, 0, raster.width, raster.height]
                    or projection["version"] != "pdf-roi-v1"
                    or projection["base_dpi"] != 200
                    or projection["dpi"] != 400
                    or projection["page_index"] != page
                    or projection["source_artifact_id"] != doc.source_artifact_id
                    or projection["source_sha256"] != doc.sha256
                    or result["raw_artifact_id"] != first.data["raw_artifact_id"]
                ):
                    raise unavailable
                return data
            except (OSError, ArtifactIntegrityError, KeyError, ValueError, TypeError, AttributeError) as exc:
                raise unavailable from exc

    # ------------------------------------------------------------ loading

    def _item(
        self, s: Session, scope: TenantScope, item_id: str, *, writing: bool = False
    ) -> tuple[ReviewItem, int]:
        repo = Repo(s, scope)
        if writing:
            # Take the same document lock as stage_finalize before reading the
            # current revision. Load the review only after any earlier writer
            # commits so the ORM cannot reuse a stale item or ETag.
            document_id = s.scalar(
                repo.select(ReviewItem)
                .with_only_columns(ReviewItem.document_id)
                .where(ReviewItem.id == item_id)
            )
            if not document_id or repo.get_for_update(Document, document_id) is None:
                raise ReviewError("NOT_FOUND", "review item", 404)
            item = repo.get_for_update(ReviewItem, item_id)
            if item is None or item.document_id != document_id:
                raise ReviewError("NOT_FOUND", "review item", 404)
        else:
            item = repo.get(ReviewItem, item_id)
        if item is None or not document_live(s, scope.tenant_id, item.document_id):
            raise ReviewError("NOT_FOUND", "review item", 404)
        latest = s.execute(
            repo.select(RevisionRow)
            .with_only_columns(func.max(RevisionRow.revision))
            .where(RevisionRow.document_id == item.document_id)
        ).scalar()
        return item, int(latest or item.revision)

    def _revision(
        self, s: Session, scope: TenantScope, document_id: str, revision: int | None
    ) -> RevisionRow:
        repo = Repo(s, scope)
        if repo.get(Document, document_id) is None or not document_live(s, scope.tenant_id, document_id):
            raise ReviewError("NOT_FOUND", "document", 404)
        q = repo.select(RevisionRow).where(RevisionRow.document_id == document_id)
        q = q.where(RevisionRow.revision == revision) if revision else q.order_by(RevisionRow.revision.desc())
        row = s.execute(q.limit(1)).scalars().first()
        if row is None:
            raise ReviewError("NOT_FOUND", "revision", 404)
        return row

    @staticmethod
    def _successor(repo: Repo, item: ReviewItem, latest: int, schema_digest: str | None) -> dict[str, str]:
        """Navigation only. A field, claim or receipt never carries over to a new revision."""
        if item.revision >= latest:
            return {}
        current = repo.s.execute(
            repo.select(RevisionRow)
            .with_only_columns(
                RevisionRow.job_id,
                RevisionRow.ir["extraction"]["schema_pin"]["digest"].as_string(),
            )
            .where(
                RevisionRow.document_id == item.document_id,
                RevisionRow.revision == latest,
                RevisionRow.purged_at.is_(None),
            )
        ).one_or_none()
        if not current or not current.job_id:
            return {}
        link = {"latest_job_id": current.job_id}
        name = _field_name(item.target)
        # Array positions and OCR atom IDs can change between revisions.
        if not (name and "[" not in name and schema_digest and current[1] == schema_digest):
            return link
        matches = repo.s.scalars(
            repo.select(ReviewItem)
            .with_only_columns(ReviewItem.id)
            .where(
                ReviewItem.document_id == item.document_id,
                ReviewItem.job_id == current.job_id,
                ReviewItem.revision == latest,
                ReviewItem.target == item.target,
            )
            .limit(2)
        ).all()
        if len(matches) == 1:
            link["latest_review_id"] = matches[0]
        return link

    def _view(self, s: Session, scope: TenantScope, item: ReviewItem, latest: int) -> dict[str, Any]:
        decisions = (
            s.query(ReviewDecisionRow)
            .filter(
                ReviewDecisionRow.tenant_id == item.tenant_id, ReviewDecisionRow.review_item_id == item.id
            )
            .order_by(ReviewDecisionRow.item_version)
            .all()
        )
        source_field = None
        clues: list[dict[str, Any]] = []
        scan = None
        name = _field_name(item.target)
        original: dict[str, Any] = {}
        show_value = True
        schema_digest = None
        if name is not None:
            row = self._revision(s, scope, item.document_id, item.revision)
            schema_digest = ((row.ir.get("extraction") or {}).get("schema_pin") or {}).get("digest")
            bundle, _ = redact(row.ir, _hidden(scope))
            field = next((f for f in bundle["fields"] if f["name"] == name), None)
            original = next((f for f in row.ir["fields"] if f["name"] == name), {})
            show_value = (
                field is not None
                and "REDACTED_BY_ACL" not in field.get("reasons", [])
                and len(field.get("alternatives", [])) == len(original.get("alternatives", []))
            )
            if (
                _missing_source(original)
                and _hidden(scope)
                and row.ir.get("page_artifacts") != bundle.get("page_artifacts")
            ):
                # The original field has no citation with which to authorize a handwritten value.
                show_value = False
            if field is not None and show_value:
                source_field = {key: field.get(key) for key in ("raw", "normalized", "unit")}
                if (
                    _missing_source(original)
                    and item.revision == latest
                    and item.status in OPEN
                    and not _hidden(scope)
                ):
                    try:
                        authorize(scope, "evidence:read")
                    except AuthError:
                        pass
                    else:
                        clues, scan = missing_field_clues(bundle, name)
        stale = item.revision < latest
        parties = conflict_parties(s, item) if item.status in OPEN else frozenset()
        return {
            "id": item.id,
            "job_id": item.job_id,
            "document_id": item.document_id,
            "revision": item.revision,
            "latest_revision": latest,
            **self._successor(Repo(s, scope), item, latest, schema_digest),
            "source_field": source_field,
            "field_type": original.get("type") if show_value else None,
            **({"page_clues": clues} if clues else {}),
            **({"source_scan": scan} if scan else {}),
            "target": item.target,
            "atom_id": item.atom_id,
            "reason_codes": item.reason_codes,
            "status": "stale" if stale and item.status in OPEN else item.status,
            "assigned_to": item.assigned_to,
            "claim_expires_at": _aware(item.claim_expires_at).isoformat() if item.claim_expires_at else None,
            "requires_second_review": needs_second_review(item, original),
            "missing_source": _missing_source(original),
            "requires_arbitration": bool(parties),
            "conflict_parties": sorted(parties),
            "version": item.version,
            "etag": etag(item),
            "decisions": [
                {
                    "id": d.id,
                    "decision": d.decision,
                    "target": d.target,
                    "value": d.value if show_value else None,
                    **(
                        {"note": d.note}
                        if d.note and show_value and (scope.has("reviewer") or scope.has("admin"))
                        else {}
                    ),
                    "decided_by": d.decided_by,
                    "stage": d.stage,
                    "revision": d.revision,
                    "item_version": d.item_version,
                    "effective": d.revision == latest and d.stage in EFFECTIVE_STAGES,
                    "stale_reason": None if d.revision == latest else "REVISION_SUPERSEDED",
                    "invalidated": d.invalidated,
                }
                for d in decisions
            ],
        }

    def _check_open(self, item: ReviewItem, latest: int) -> None:
        if item.status not in OPEN:
            raise ReviewError("REVIEW_CLOSED", item.status)
        if item.revision < latest:
            raise ReviewError("REVISION_SUPERSEDED", f"item is for revision {item.revision}, latest {latest}")

    def _required_atoms(
        self, item: ReviewItem, bundle: dict[str, Any], *, include_alternatives: bool = True
    ) -> list[str]:
        need = [item.atom_id] if item.atom_id else []
        if include_alternatives:
            need.extend(_quantity_lines(item, bundle))
        if "OCR_SOURCE_CONFLICT" in item.reason_codes:
            for row in bundle.get("verification", {}).get("reviews", []):
                if (
                    row.get("target") == item.target
                    and row.get("atom_id") == item.atom_id
                    and "OCR_SOURCE_CONFLICT" in row["reasons"]
                ):
                    need.extend(row.get("source_atoms") or [])
                    break
        name = _field_name(item.target)
        if name:
            f = next((f for f in bundle.get("fields", []) if f["name"] == name), None)
            need += [ev["atom_id"] for ev in (f or {}).get("evidence", [])]
            if f and (words := f.get("cny_check")):
                need.append(words["citation"]["atom_id"])
                if tail := words.get("continuation"):
                    need.append(tail["citation"]["atom_id"])
                if marker := words.get("tax_marker"):
                    need.append(marker["citation"]["atom_id"])
                if header := words.get("header"):
                    need.append(header["citation"]["atom_id"])
                if "ending_citation" in words:
                    need.append(words["ending_citation"]["atom_id"])
            if include_alternatives and "FIELD_CONFLICT" in item.reason_codes:
                need += [a["atom_id"] for a in (f or {}).get("alternatives", [])]
        return sorted(set(need))

    def _item_pages(self, item: ReviewItem, bundle: dict[str, Any]) -> set[int] | None:
        name = _field_name(item.target)
        if name and (split := bundle.get("split")):
            for part in split["ranges"]:
                if name.startswith(f"records[{part['index']}].") and part["template"]:
                    return set(range(part["start"], part["end"]))
            return set()
        if (item.target or "").startswith("page:"):
            index = (item.target or "").removeprefix("page:")
            return {int(index)} if index.isdecimal() else set()
        atoms = {a["atom_id"]: a for p in bundle["document"]["pages"] for a in p["atoms"]}
        pages = {
            int(atoms[a]["page_index"])
            for a in self._required_atoms(item, bundle, include_alternatives=False)
            if a in atoms
        }
        if not pages:
            return None  # an item without located evidence is scoped to the whole revision
        return {p + d for p in pages for d in range(-NEIGHBOUR_PAGES, NEIGHBOUR_PAGES + 1) if p + d >= 0}

    # ------------------------------------------------------------ reads

    def export_corrections(
        self, scope: TenantScope, cursor: str | None = None, limit: int = 200
    ) -> dict[str, Any]:
        """FR-19.7 annotation feed: effective human decisions on the latest live revision, oldest first.
        Each row says whether two people stood behind it (approval or third-person arbitration); purged
        decisions and deleted documents are never exported. Keyset cursor: ``<iso time>|<decision id>``."""
        authorize(scope, "reviews:export")
        if not 1 <= limit <= MAX_EXPORT:
            raise ReviewError("INVALID_LIMIT", f"1..{MAX_EXPORT}", 422)
        after: tuple[datetime, str] | None = None
        if cursor:
            try:
                ts, _, last = cursor.partition("|")
                after = (_aware(datetime.fromisoformat(ts)), last)
            except ValueError as exc:
                raise ReviewError("INVALID_CURSOR", "expected <iso time>|<id>", 422) from exc
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            base = (
                repo.select(ReviewDecisionRow)
                .where(ReviewDecisionRow.stage.in_(EFFECTIVE_STAGES), ReviewDecisionRow.purged_at.is_(None))
                .order_by(ReviewDecisionRow.created_at, ReviewDecisionRow.id)
            )
            latest: dict[str, int] = {}
            docs: dict[str, Document | None] = {}
            out: list[dict[str, Any]] = []
            while len(out) < limit:
                q = base
                if after is not None:
                    q = q.where(
                        or_(
                            ReviewDecisionRow.created_at > after[0],
                            and_(ReviewDecisionRow.created_at == after[0], ReviewDecisionRow.id > after[1]),
                        )
                    )
                batch = list(s.execute(q.limit(MAX_EXPORT)).scalars())
                for d in batch:
                    after = (_aware(d.created_at), d.id)
                    if d.document_id not in docs:
                        live = document_live(s, scope.tenant_id, d.document_id)
                        docs[d.document_id] = repo.get(Document, d.document_id) if live else None
                        latest[d.document_id] = int(
                            s.execute(
                                repo.select(RevisionRow)
                                .with_only_columns(func.max(RevisionRow.revision))
                                .where(RevisionRow.document_id == d.document_id)
                            ).scalar()
                            or 0
                        )
                    doc = docs[d.document_id]
                    if doc is None or d.revision != latest[d.document_id]:
                        continue
                    out.append(
                        {
                            "decision_id": d.id,
                            "document_id": d.document_id,
                            "document_sha256": doc.sha256,
                            "revision": d.revision,
                            "target": d.target,
                            "decision": d.decision,
                            "value": d.value,
                            "stage": d.stage,
                            "two_person": d.stage in ("approval", "arbitration"),
                            "decided_by": d.decided_by,
                            "decided_at": after[0].isoformat(),
                        }
                    )
                    if len(out) == limit:
                        break
                if len(batch) < MAX_EXPORT:
                    break
            nxt = f"{out[-1]['decided_at']}|{out[-1]['decision_id']}" if len(out) == limit else None
            self._export_audit(s, scope, len(out))
            return {"corrections": out, "next_cursor": nxt}

    def _export_audit(self, s: Session, scope: TenantScope, n: int) -> None:
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=scope.tenant_id,
                actor=scope.principal_id,
                action="review.corrections_export",
                target=scope.workspace_id or "",
                data={"rows": n},
            )
        )

    def get(self, scope: TenantScope, item_id: str) -> dict[str, Any]:
        authorize(scope, "reviews:read")
        with self.db.tenant_session(scope) as s:
            item, latest = self._item(s, scope, item_id)
            return self._view(s, scope, item, latest)

    def query_evidence(self, scope: TenantScope, document_id: str, req: EvidenceRequest) -> dict[str, Any]:
        authorize(scope, "evidence:read")
        with self.db.tenant_session(scope) as s:
            item: ReviewItem | None = None
            revision = req.revision
            if req.review_item_id:
                item, latest = self._item(s, scope, req.review_item_id)
                if item.document_id != document_id:
                    raise ReviewError("NOT_FOUND", "review item", 404)
                self._check_open(item, latest)
                who = holder(item, now())
                if who and who != scope.principal_id:
                    raise ReviewError("NOT_ASSIGNED", "item is assigned to another reviewer", 403)
                if revision is not None and revision != item.revision:
                    raise ReviewError("REVISION_MISMATCH", "evidence must come from the item's revision")
                revision = item.revision
            row = self._revision(s, scope, document_id, revision)
            bundle, warnings = redact(row.ir, _hidden(scope))
            pages = self._item_pages(item, bundle) if item else None
            query = req.query
            coverage_page = _coverage_page(item)
            if req.previous_receipt_id and coverage_page is None:
                raise ReviewError("INVALID_QUERY", "only page coverage supports continuation", 422)
            if coverage_page is not None and query.pages is not None and query.pages != [coverage_page]:
                raise ReviewError("EVIDENCE_NOT_OBSERVED", "coverage belongs to a different page")
            date_hold = None
            party_numbers = {}
            candidates = []
            source_conflict = bool(item and "OCR_SOURCE_CONFLICT" in item.reason_codes)
            source_atoms = set(self._required_atoms(item, bundle)) if item and source_conflict else set()
            cny_field = None
            if item and _field_name(item.target) in query.fields:
                cny_field = next(
                    (
                        f
                        for f in bundle["fields"]
                        if f["name"] == _field_name(item.target) and f.get("cny_check")
                    ),
                    None,
                )
            cny_atoms = {cny_field["cny_check"]["citation"]["atom_id"]} if cny_field else set()
            clause_header = cny_field["cny_check"].get("header") if cny_field else None
            clause_tail = cny_field["cny_check"].get("continuation") if cny_field else None
            tax_marker = cny_field["cny_check"].get("tax_marker") if cny_field else None
            if tax_marker:
                cny_atoms.add(tax_marker["citation"]["atom_id"])
            if clause_tail:
                cny_atoms.add(clause_tail["citation"]["atom_id"])
            if clause_header:
                cny_atoms.add(clause_header["citation"]["atom_id"])
            # A malformed value may point at a payment heading. Fetch the exact review-only
            # band alongside it, within the existing page scope and without changing field citations.
            band_atoms = set()
            located_check = None
            verified_anchors: set[str] = set()
            if (
                item
                and item.target == "field:amount"
                and "amount" in query.fields
                and {
                    "NUMBER_UNPARSEABLE",
                    "CNY_COST_SCOPE",
                    "CNY_VARIANT_WORDS",
                    "CNY_SERVICE_SCOPE",
                    "CNY_AGREEMENT_SCOPE",
                }.intersection(item.reason_codes)
                and not _hidden(scope)
                and not bundle.get("split")
            ):
                for band in bundle.get("repair", {}).get("price_bands", [])[:8]:
                    idx = band["page_index"]
                    if pages is not None and idx not in pages:
                        continue
                    band_atoms.add(band["atom_id"])
                    if not bundle["page_artifacts"].get(str(idx)):
                        continue
                    verified = _verified_band(s, scope, item, band)
                    if verified is None:
                        continue
                    verified_anchors.add(band["atom_id"])
                    pair, lines, legacy = verified
                    if pair.get("role") == "gross":
                        first = compare_price_line(
                            bundle["document"], None, band, pair["digits"], lines, legacy=legacy
                        )
                        if first:
                            band_atoms.add(first["atom_id"])
                if item.atom_id and "NUMBER_UNPARSEABLE" in item.reason_codes:
                    located_check = located_price_check(bundle, item.atom_id, verified_anchors, pages)
                    if located_check:
                        band_atoms.update(located_check[:2])
            if (
                item
                and item.atom_id
                and item.target == "field:sign_date"
                and "sign_date" in query.fields
                and not _hidden(scope)
                and not bundle.get("split")
            ):
                band_atoms.update(
                    b["atom_id"]
                    for b in bundle.get("repair", {}).get("date_bands", [])[:8]
                    if pages is None or b["page_index"] in pages
                )
            if cny_field and "ending_citation" in cny_field["cny_check"]:
                cny_atoms.add(cny_field["cny_check"]["ending_citation"]["atom_id"])
            quantity_lines = (
                _quantity_lines(item, bundle)
                if item and _field_name(item.target) in query.fields and not _hidden(scope)
                else {}
            )
            if source_atoms or cny_atoms or quantity_lines or band_atoms:
                required = sorted(
                    set(query.required) | source_atoms | cny_atoms | set(quantity_lines) | band_atoms
                )
                if quantity_lines and item and item.atom_id:
                    required = sorted(set(required) | {item.atom_id})
                if len(required) > 50:
                    raise ReviewError("INVALID_QUERY", "too many required evidence references", 422)
                query = query.model_copy(update={"required": required})
            if item and "FIELD_CONFLICT" in item.reason_codes and _field_name(item.target) in query.fields:
                field = next((f for f in bundle["fields"] if f["name"] == _field_name(item.target)), None)
                candidates = (field or {}).get("alternatives", [])
                if field:
                    party_numbers = number_sources(bundle, field)
                extra = {a["atom_id"] for a in candidates}
                if extra and pages is not None:
                    # Only the cited atoms on distant pages are in scope, not their neighbours.
                    document = bundle["document"]
                    scoped_pages = []
                    for page in document["pages"]:
                        if page["page_index"] in pages:
                            scoped_pages.append(page)
                        else:
                            cited = [a for a in page["atoms"] if a["atom_id"] in extra]
                            if cited:
                                scoped_pages.append({**page, "atoms": cited})
                    bundle = {**bundle, "document": {**document, "pages": scoped_pages}}
                    pages = None
                required = sorted(set(query.required) | set(self._required_atoms(item, bundle)))
                if len(required) > 50:
                    raise ReviewError("INVALID_QUERY", "too many required evidence references", 422)
                query = query.model_copy(update={"required": required})
            unlocated = bool(
                item
                and not item.atom_id
                and any(
                    f["name"] == _field_name(item.target) and _missing_source(f)
                    for f in row.ir.get("fields", [])
                )
            )
            # Browsing an explicit page is available only for an unlocated field.
            browse = bool(
                item
                and unlocated
                and not item.atom_id
                and query.pages
                and len(query.pages) == 1
                and query.fields == [_field_name(item.target)]
                and not (query.text or query.atoms or query.tables or query.required)
            )
            regions = []
            regions_truncated = False
            selected_gap = None
            if browse and query.pages and (pages is None or query.pages[0] in pages):
                page_index = query.pages[0]
                if req.gap_index is not None:
                    selected_gap = _gap_region(bundle, page_index, req.gap_index)
                    if selected_gap:
                        regions.append(selected_gap)
                else:
                    boxes = (
                        bundle["verification"]
                        .get("coverage", {})
                        .get(str(page_index), {})
                        .get("gap_regions", [])
                    )
                    regions_truncated = len(boxes) > query.limit
                    regions = [
                        region
                        for i in range(min(len(boxes), query.limit))
                        if (region := _gap_region(bundle, page_index, i))
                    ]
            if req.gap_index is not None and not selected_gap:
                raise ReviewError("EVIDENCE_NOT_OBSERVED", "unavailable verification gap")
            r = retrieve(bundle, query, allowed_pages=pages, browse_lines=browse and not selected_gap)
            observed = {h.atom_id for h in r.hits}
            hits = [h.to_json() for h in r.hits]
            field_key = (_field_name(item.target) or "").split(".")[-1] if item else None
            for hit in hits:
                if hit["atom_id"] in quantity_lines:
                    hit["quantity_engine"] = quantity_lines[hit["atom_id"]]
                if field_key == "contract_no" and number_warning(hit["text"]):
                    hit["number_warning"] = True
                if field_key == "sign_date" and date_warning(hit["text"]):
                    hit["date_warning"] = True
                number = party_numbers.get(hit["atom_id"])
                if number and number["label"] in hit["text"] and number["raw"] in hit["text"]:
                    hit["contract_number"] = number
            band_digest = None
            chosen_pair = None
            chosen_gross = None
            pair_request = False
            if item and item.target == "field:amount" and unlocated and not _hidden(scope):
                drafts = bool(query.atoms and query.adjacent)
                pair_request = (
                    len(query.required) == 2
                    and query == EvidenceQuery(required=query.required)
                    and not bundle.get("split")
                )
                attach_price_hints(bundle, hits, drafts=drafts or pair_request)
                if drafts or pair_request:
                    band_digest = _price_bands(s, scope, item, bundle, hits)
                anchors = [h for h in hits if h.get("price_band", {}).get("corroborated_atom")]
                if len(anchors) == 1 and not source_conflict:
                    anchor = anchors[0]
                    gross_ids = [anchor["atom_id"], anchor["price_band"]["corroborated_atom"]]
                    draft = gross_selection(bundle, gross_ids, band_digest)
                    if draft and draft.view["value"] == anchor["price_band"]["computed"]:
                        anchor["gross_draft"] = draft.view
                        if (
                            pair_request
                            and r.coverage["complete"]
                            and query.required == gross_ids == [h.atom_id for h in r.hits]
                        ):
                            chosen_gross = draft
                # Only a fresh request for the two exact rows can pin a correction.
                # A surrounding-text lookup remains a navigation receipt.
                checks = [hit for hit in hits if hit.get("split_check", {}).get("status") == "match"]
                if len(checks) == 1 and not source_conflict and not chosen_gross:
                    start = checks[0]
                    ids = [start["atom_id"], start["split_check"]["next_atom"]]
                    proof = amount_pair(bundle, ids, band_digest)
                    if proof and band_agrees(start.get("price_band"), proof):
                        start["split_check"]["selectable"] = True
                        if (
                            pair_request
                            and r.coverage["complete"]
                            and query.required == ids == [h.atom_id for h in r.hits]
                        ):
                            chosen_pair = proof
            elif (
                item
                and item.atom_id in observed
                and "amount" in query.fields
                and {
                    "NUMBER_UNPARSEABLE",
                    "CNY_COST_SCOPE",
                    "CNY_VARIANT_WORDS",
                    "CNY_SERVICE_SCOPE",
                    "CNY_AGREEMENT_SCOPE",
                }.intersection(item.reason_codes)
            ):
                band_digest = _price_bands(s, scope, item, bundle, hits)
                if located_check and r.coverage["complete"]:
                    head, tail, row_check = located_check
                    if head in observed and tail in observed:
                        next(h for h in hits if h["atom_id"] == head)["split_check"] = row_check
            digest = r.digest
            coverage = dict(r.coverage)
            if (
                item
                and item.target == "field:sign_date"
                and (
                    (unlocated and query.atoms and query.adjacent)
                    or (item.atom_id in observed and "sign_date" in query.fields)
                )
            ) and (date_digest := _date_bands(s, scope, item, bundle, hits)):
                coverage["date_band_digest"] = date_digest
            if band_digest:
                coverage["price_band_digest"] = band_digest
            page_view = None
            if coverage_page is not None and item:
                page_view, regions = _page_regions(Repo(s, scope), bundle, item, coverage_page, req)
                regions_truncated = page_view["end"] < page_view["count"]
                coverage["page_view"] = page_view
                coverage["complete"] = coverage["complete"] and not regions_truncated
                digest = hashlib.sha256(
                    json.dumps(
                        ["page-coverage-v1", digest, page_view, regions, req.previous_receipt_id],
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
            if chosen_pair:
                coverage["selection_version"] = 2
                digest = chosen_pair.digest
            elif chosen_gross:
                coverage["selection_version"] = 3
                digest = chosen_gross.digest
            elif item and (query.required or selected_gap):
                coverage["selection_version"] = 1
            if selected_gap:
                coverage["selected_gap"] = {"page_index": page_index, "gap_index": req.gap_index}
                digest = _gap_digest(bundle["document"], selected_gap)
            if source_conflict:
                overlaps: dict[str, str] = {}
                digest, readings = _source_receipt(
                    bundle["document"], r.handles(), source_atoms, r.digest, warnings=overlaps
                )
                coverage["retrieval_digest"] = r.digest
                for hit in hits:
                    hit["review_required"] = hit["atom_id"] in source_atoms
                    hit["readings"] = readings.get(hit["handle"], [])
                    if hit["handle"] in overlaps:
                        hit["ocr_overlap"] = overlaps[hit["handle"]]
            if item and item.atom_id in observed and _field_name(item.target) in query.fields:
                if item.target == "field:sign_date" and not _hidden(scope):
                    attach_signing_spans(bundle, hits)
                    date_field: dict[str, Any] = next(
                        (f for f in bundle["fields"] if f["name"] == "sign_date"), {}
                    )
                    date_hold = signing_hold(date_field, bundle, hits)
                if not _hidden(scope) and (tax := _printed_tax(bundle, item)):
                    for hit in hits:
                        if hit["atom_id"] == item.atom_id and hit["kind"] == "line":
                            hit["printed_tax"], coverage["printed_tax_digest"] = tax
                if "LOW_SCORE_NAME" in item.reason_codes and not _hidden(scope):
                    for hit in hits:
                        if hit["atom_id"] == item.atom_id and (words := _name_words(bundle, item, hit)):
                            hit["name_words"] = words
                kind: Literal["amount", "name", "format"] = (
                    "format"
                    if FORMAT_ERRORS.get(_field_name(item.target) or "", set()).intersection(
                        item.reason_codes
                    )
                    and not AMOUNT_ALERTS.intersection(item.reason_codes)
                    else "name"
                    if "LOW_SCORE_NAME" in item.reason_codes
                    else "amount"
                )
                proposal = _line_reread(s, scope, item, bundle, kind)
                if proposal:
                    coverage[f"{kind}_retrieval_digest"] = digest
                    digest = _reread_digest(kind, digest, proposal)
                    for hit in hits:
                        if hit["atom_id"] == item.atom_id:
                            hit[f"{kind}_reread"] = proposal
            comparison = None
            if cny_field and item and item.atom_id in observed and cny_atoms <= observed:
                words = cny_field["cny_check"]
                visual = _written_reread(s, scope, item, bundle, cny_field)
                coverage["cny_digest"] = _cny_digest(digest, cny_field, visual)
                comparison = {
                    "status": words["status"],
                    "raw": words["raw"],
                    "computed": words["computed"],
                    **({"visual": visual} if visual else {}),
                    **({"header_atom": clause_header["citation"]["atom_id"]} if clause_header else {}),
                    **(
                        {"tax_marker": {"raw": tax_marker["raw"], "atom": tax_marker["citation"]["atom_id"]}}
                        if tax_marker
                        else {}
                    ),
                    "words_atom": words["citation"]["atom_id"],
                    **(
                        {
                            "continuation": {
                                "raw": clause_tail["raw"],
                                "atom": clause_tail["citation"]["atom_id"],
                            }
                        }
                        if clause_tail
                        else {}
                    ),
                    **({"ending_raw": words["ending_raw"]} if "ending_raw" in words else {}),
                    **(
                        {"ending_atom": words["ending_citation"]["atom_id"]}
                        if "ending_citation" in words
                        else {}
                    ),
                    "digits_atom": item.atom_id,
                }
            receipt = EvidenceReceiptRow(
                id=new_id("rcp"),
                tenant_id=scope.tenant_id,
                workspace_id=scope.workspace_id,
                principal_id=scope.principal_id[:40],
                document_id=document_id,
                revision=row.revision,
                review_item_id=item.id if item else None,
                item_version=item.version if item else None,
                digest=digest,
                handles=r.handles(),
                coverage=coverage,
            )
            if pair_request and hits and coverage.get("selection_version") == 1 and not source_conflict:
                wrapped = hits[0].get("wrapped_digits")
                if wrapped and _wrapped_refs(bundle, receipt, wrapped.get("computed"), pages):
                    coverage["wrapped_selection"] = True
            Repo(s, scope).add(receipt)
            return {
                "receipt_id": receipt.id,
                "digest": digest,
                "document_id": document_id,
                "revision": row.revision,
                "review_item_id": receipt.review_item_id,
                "pages": r.pages,
                "hits": hits,
                **(
                    {"source_rows": groups}
                    if source_conflict and (groups := source_rows(bundle["document"], hits))
                    else {}
                ),
                **({"wrapped_selection": True} if coverage.get("wrapped_selection") else {}),
                **({"cny_check": comparison} if comparison else {}),
                **({"amount_pair": chosen_pair.view} if chosen_pair else {}),
                **({"gross_selection": chosen_gross.view} if chosen_gross else {}),
                **(
                    {"cost_scope_hold": True}
                    if cny_field and _cost_scope_hold(cny_field, bundle, hits)
                    else {}
                ),
                **({"signing_hold": date_hold} if date_hold else {}),
                **({"regions": regions} if regions else {}),
                **({"page_view": page_view} if page_view else {}),
                "alternatives": [
                    {k: alt[k] for k in ("atom_id", "value", "raw", "invoice_reference") if k in alt}
                    for alt in candidates
                    if alt["atom_id"] in observed
                ],
                "coverage": {**r.coverage, "complete": coverage["complete"]},
                "truncated": r.truncated or regions_truncated,
                "problems": r.problems,
                "warnings": warnings,
            }

    # ------------------------------------------------------------ effects

    def assign(
        self, scope: TenantScope, item_id: str, if_match: str | None, body: AssignBody
    ) -> dict[str, Any]:
        authorize(scope, "reviews:assign")
        with self.db.tenant_session(scope) as s:
            item, latest = self._item(s, scope, item_id, writing=True)
            self._check_open(item, latest)
            if if_match is None or if_match.strip('"') != etag(item):
                raise ReviewError("PRECONDITION_FAILED", "If-Match must carry the current item ETag", 412)
            if item.status == ReviewStatus.AWAITING_SECOND_REVIEW.value:
                raise ReviewError("AWAITING_SECOND_REVIEW", "a pending proposal requires independent review")
            if body.principal_id is not None:
                pr = Repo(s, scope).get(Principal, body.principal_id)
                if pr is None or pr.disabled or "reviewer" not in (pr.roles or []):
                    raise ReviewError("ASSIGNEE_NOT_REVIEWER", body.principal_id, 422)
                if body.principal_id in conflict_parties(s, item):
                    raise ReviewError("ARBITER_NOT_INDEPENDENT", "cannot assign arbitration to a party", 403)
            item.assigned_to = body.principal_id
            item.claim_expires_at = None
            item.status = ReviewStatus.IN_PROGRESS.value if body.principal_id else ReviewStatus.OPEN.value
            item.version += 1
            self._audit(s, scope, "review.assign", item, {"assigned_to": body.principal_id})
            s.flush()
            return self._view(s, scope, item, latest)

    def claim(self, scope: TenantScope, item_id: str, if_match: str | None) -> dict[str, Any]:
        authorize(scope, "reviews:write")
        with self.db.tenant_session(scope) as s:
            item, latest = self._item(s, scope, item_id, writing=True)
            self._check_open(item, latest)
            if if_match is None or if_match.strip('"') != etag(item):
                raise ReviewError("PRECONDITION_FAILED", "If-Match must carry the current item ETag", 412)
            if item.status == ReviewStatus.AWAITING_SECOND_REVIEW.value:
                raise ReviewError("AWAITING_SECOND_REVIEW", "second review items are not claimed", 409)
            if scope.principal_id[:40] in conflict_parties(s, item):
                raise ReviewError(
                    "ARBITER_NOT_INDEPENDENT", "a party to the disagreement cannot arbitrate", 403
                )
            at = now()
            who = holder(item, at)
            if who and who != scope.principal_id:
                raise ReviewError("CLAIMED_BY_OTHER", "item is held by another reviewer", 409)
            previous = item.assigned_to if item.status == ReviewStatus.CLAIMED.value else None
            item.assigned_to = scope.principal_id[:40]
            item.status = ReviewStatus.CLAIMED.value
            item.claim_expires_at = at + claim_ttl()
            item.version += 1
            self._audit(
                s, scope, "review.claim", item, {"expired_claim_of": previous if previous != who else None}
            )
            s.flush()
            return self._view(s, scope, item, latest)

    def release(self, scope: TenantScope, item_id: str, if_match: str | None) -> dict[str, Any]:
        authorize(scope, "reviews:write")
        with self.db.tenant_session(scope) as s:
            item, latest = self._item(s, scope, item_id, writing=True)
            self._check_open(item, latest)
            if if_match is None or if_match.strip('"') != etag(item):
                raise ReviewError("PRECONDITION_FAILED", "If-Match must carry the current item ETag", 412)
            if item.status != ReviewStatus.CLAIMED.value or item.assigned_to != scope.principal_id:
                raise ReviewError("NOT_CLAIMANT", "only the current claimant can release", 403)
            item.assigned_to, item.claim_expires_at = None, None
            item.status = ReviewStatus.OPEN.value
            item.version += 1
            self._audit(s, scope, "review.release", item, {})
            s.flush()
            return self._view(s, scope, item, latest)

    def decide(
        self,
        scope: TenantScope,
        item_id: str,
        if_match: str | None,
        body: DecisionBody,
        request_key: str | None = None,
    ) -> dict[str, Any]:
        authorize(scope, "reviews:write")
        if request_key is not None and not 1 <= len(request_key) <= 80:
            raise ReviewError("INVALID_IDEMPOTENCY_KEY", "1..80 characters", 422)
        with self.db.tenant_session(scope) as s:
            repo = Repo(s, scope)
            item, latest = self._item(s, scope, item_id, writing=True)
            if request_key is not None:
                prior = (
                    s.query(ReviewDecisionRow)
                    .filter(
                        ReviewDecisionRow.tenant_id == scope.tenant_id,
                        ReviewDecisionRow.review_item_id == item.id,
                        ReviewDecisionRow.decided_by == scope.principal_id[:40],
                        ReviewDecisionRow.request_key == request_key,
                    )
                    .first()
                )
                if prior is not None:
                    if (
                        prior.decision != body.decision
                        or prior.value != body.value
                        or prior.note != body.note
                        or prior.receipt_id != body.receipt_id
                    ):
                        raise ReviewError("IDEMPOTENCY_CONFLICT", "key reused with a different decision", 409)
                    return self._view(s, scope, item, latest) | {"replayed": True}
            self._check_open(item, latest)
            if if_match is None or if_match.strip('"') != etag(item):
                raise ReviewError("PRECONDITION_FAILED", "If-Match must carry the current item ETag", 412)
            at = now()
            if (
                item.status == ReviewStatus.CLAIMED.value
                and item.assigned_to == scope.principal_id
                and holder(item, at) is None
            ):
                raise ReviewError("CLAIM_EXPIRED", "claim again before deciding", 409)
            who = holder(item, at)
            if who and who != scope.principal_id:
                raise ReviewError("NOT_ASSIGNED", "item is assigned to another reviewer", 403)
            job = repo.get(Job, item.job_id)
            if job is not None and job.created_by == scope.principal_id:
                raise ReviewError("SELF_REVIEW", "the submitter cannot decide their own job's review", 403)
            name = _field_name(item.target)
            if body.decision == "correct" and (name is None or not (body.value or "").strip()):
                raise ReviewError("INVALID_DECISION", "correct needs a field target and a value", 422)
            if body.decision != "correct" and body.value is not None:
                raise ReviewError("INVALID_DECISION", "only correct carries a value", 422)
            rev = self._revision(s, scope, item.document_id, item.revision)
            receipt = _bound_receipt(repo, scope, item, body.receipt_id)
            original: dict[str, Any] = next((f for f in rev.ir["fields"] if f["name"] == name), {})
            missing_source = _missing_source(original)
            verified_hits = _verify_bands(s, scope, item, rev.ir, receipt)
            for kind in ("amount", "name", "format"):
                if reread_base := receipt.coverage.get(f"{kind}_retrieval_digest"):
                    reread = _line_reread(s, scope, item, rev.ir, kind)
                    if not reread or _reread_digest(kind, reread_base, reread) != receipt.digest:
                        raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload the comparison")
            if displayed := receipt.coverage.get("printed_tax_digest"):
                current = None if _hidden(scope) else _printed_tax(rev.ir, item)
                if not current or current[1] != displayed:
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload the printed tax comparison")
            cny_digest = (
                _cny_digest(receipt.digest, original, _written_reread(s, scope, item, rev.ir, original))
                if original.get("cny_check")
                else None
            )
            if receipt.coverage.get("cny_digest") != cny_digest:
                raise ReviewError("EVIDENCE_NOT_OBSERVED", "load both written and numeric amounts")
            if body.decision == "accept" and signing_hold(original, rev.ir, verified_hits):
                raise ReviewError(
                    "INVALID_DECISION",
                    "verify the contract signing date against the original and correct or reject",
                    422,
                )
            if body.decision == "accept" and _cost_scope_hold(original, rev.ir, verified_hits):
                raise ReviewError(
                    "INVALID_DECISION",
                    "verify the regional price against the page and correct or reject",
                    422,
                )
            if body.decision == "accept" and (
                HOLD_REASONS | {*AMOUNT_ALERTS, *INVOICE_ALERTS, RECEIPT_HOLD}
            ).intersection(original.get("reasons", [])):
                raise ReviewError(
                    "INVALID_DECISION", "verify the amount against the image and correct or reject", 422
                )
            if (
                name is not None
                and body.decision == "accept"
                and (missing_source or original.get("normalized") is None)
            ):
                raise ReviewError("INVALID_DECISION", "cannot accept an absent value", 422)
            if body.decision == "accept" and any(
                code.startswith("CONSTRAINT_") for code in original.get("reasons", [])
            ):
                raise ReviewError("INVALID_DECISION", "field violates template constraints", 422)
            if original.get("type") == "date" and body.decision == "correct":
                # Corrections are exported verbatim as normalized values. Check month
                # precision without adding a day to the persisted decision.
                value = body.value or ""
                probe = value + "-01" if len(value) == 7 else value
                try:
                    if date.fromisoformat(probe).isoformat() != probe:
                        raise ValueError
                except ValueError as exc:
                    raise ReviewError(
                        "INVALID_DECISION", "use a valid YYYY-MM or YYYY-MM-DD date", 422
                    ) from exc
            if missing_source and body.decision == "correct":
                visible, _ = redact(rev.ir, _hidden(scope))
                selection = receipt.coverage.get("selection_version")
                if selection not in (1, 2, 3) or (
                    selection != 1 and receipt.coverage.get("wrapped_selection")
                ):
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "select a source line or image region")
                selected_gap = _selected_gap(receipt, visible)
                allowed = self._item_pages(item, visible)
                if selected_gap and allowed is not None and selected_gap["page_index"] not in allowed:
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "source outside record")
                if selection == 3:
                    if (
                        name != "amount"
                        or _hidden(scope)
                        or item.atom_id
                        or selected_gap
                        or len(verified_hits) != 2
                        or verified_hits[0].get("price_band", {}).get("corroborated_atom")
                        != verified_hits[1]["atom_id"]
                        or verified_hits[0].get("price_band", {}).get("computed") != body.value
                        or not selected_gross(visible, receipt, body.value, pages=allowed)
                    ):
                        raise ReviewError(
                            "EVIDENCE_NOT_OBSERVED", "reload the page and regional amount readings"
                        )
                elif selection == 2:
                    if (
                        name != "amount"
                        or _hidden(scope)
                        or item.atom_id
                        or selected_gap
                        or not selected_amount(visible, receipt, body.value, pages=allowed)
                    ):
                        raise ReviewError(
                            "EVIDENCE_NOT_OBSERVED",
                            "reload both printed fragments and use the verified figure",
                        )
                elif receipt.coverage.get("wrapped_selection"):
                    if (
                        item.target != "field:amount"
                        or _hidden(scope)
                        or not _wrapped_refs(visible, receipt, body.value, allowed)
                    ):
                        raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload both amount lines")
                elif selected_gap is None:
                    selected = _selected_line(receipt)
                    if not selected:
                        raise ReviewError(
                            "EVIDENCE_NOT_OBSERVED", "select one source line for the correction"
                        )
                    check = retrieve(
                        visible,
                        EvidenceQuery(required=[selected]),
                        allowed_pages=self._item_pages(item, visible),
                    )
                    if (
                        check.digest != receipt.digest
                        or receipt.handles != check.handles()
                        or len(check.hits) != 1
                        or check.hits[0].kind != "line"
                        or not check.hits[0].polygon
                        or not visible["page_artifacts"].get(str(check.hits[0].page_index))
                    ):
                        raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload the selected source line")
            if (page_index := _coverage_page(item)) is not None:
                visible, _ = redact(rev.ir, _hidden(scope))
                source = _page_source(repo, visible, page_index)
                view = receipt.coverage.get("page_view")
                if (
                    not view
                    or any(view.get(k) != v for k, v in source.items())
                    or view["end"] != source["count"]
                    or not receipt.coverage["complete"]
                ):
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "load all page regions")
            seen = set(receipt.handles)
            required_atoms = self._required_atoms(item, rev.ir)
            missing = [a for a in required_atoms if handle(item.document_id, item.revision, a) not in seen]
            if "OCR_SOURCE_CONFLICT" in item.reason_codes:
                base = receipt.coverage.get("retrieval_digest")
                if not seen or not base:
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "reload source comparison")
                visible, _ = redact(rev.ir, _hidden(scope))
                digest, readings = _source_receipt(
                    visible["document"], receipt.handles, set(required_atoms), base
                )
                if digest != receipt.digest or not readings:
                    raise ReviewError("EVIDENCE_NOT_OBSERVED", "source readings changed or unavailable")
            if missing:
                raise ReviewError("EVIDENCE_NOT_OBSERVED", "receipt does not cover " + ",".join(missing[:10]))
            decision_id = new_id("rvd")
            if item.status == ReviewStatus.AWAITING_SECOND_REVIEW.value:
                proposal = (
                    s.query(ReviewDecisionRow)
                    .filter(
                        ReviewDecisionRow.tenant_id == scope.tenant_id,
                        ReviewDecisionRow.review_item_id == item.id,
                        ReviewDecisionRow.stage == "proposal",
                    )
                    .order_by(ReviewDecisionRow.item_version.desc())
                    .first()
                )
                if proposal is None:
                    raise ReviewError("PROPOSAL_MISSING", item.id, 409)
                if proposal.decided_by == scope.principal_id[:40]:
                    raise ReviewError("SECOND_REVIEWER_REQUIRED", "the proposer cannot approve", 403)
                agree = proposal.decision == body.decision and proposal.value == body.value
                if agree and missing_source and body.decision == "correct":
                    first_receipt = repo.get(EvidenceReceiptRow, proposal.receipt_id)
                    agree = bool(
                        first_receipt
                        and not first_receipt.purged_at
                        and first_receipt.digest == receipt.digest
                        and first_receipt.handles == receipt.handles
                    )
                stage = "approval" if agree else "disagreement"
            elif parties := conflict_parties(s, item):
                if scope.principal_id[:40] in parties:
                    raise ReviewError(
                        "ARBITER_NOT_INDEPENDENT", "a party to the disagreement cannot arbitrate", 403
                    )
                stage = "arbitration"
            else:
                stage = "proposal" if needs_second_review(item, original) else "final"
            invalidated = (
                self._invalidate(s, scope, item, name, body.decision, decision_id, rev.ir["fields"])
                if stage in EFFECTIVE_STAGES
                else {"fields": [], "exports": [], "graph_edges": [], "pending": stage}
            )
            repo.add(
                ReviewDecisionRow(
                    id=decision_id,
                    tenant_id=scope.tenant_id,
                    workspace_id=scope.workspace_id,
                    review_item_id=item.id,
                    document_id=item.document_id,
                    revision=item.revision,
                    item_version=item.version,
                    decision=body.decision,
                    target=item.target,
                    value=body.value,
                    note=body.note,
                    decided_by=scope.principal_id[:40],
                    receipt_id=receipt.id,
                    invalidated=invalidated,
                    stage=stage,
                    request_key=request_key,
                )
            )
            item.status = {
                "final": ReviewStatus.RESOLVED.value,
                "approval": ReviewStatus.RESOLVED.value,
                "arbitration": ReviewStatus.RESOLVED.value,
                "proposal": ReviewStatus.AWAITING_SECOND_REVIEW.value,
                "disagreement": ReviewStatus.OPEN.value,
            }[stage]
            item.assigned_to, item.claim_expires_at = None, None
            item.version += 1
            self._audit(
                s,
                scope,
                f"review.{stage}",
                item,
                {"decision": body.decision, "id": decision_id, "stage": stage},
            )
            try:
                s.flush()
            except IntegrityError as exc:
                raise ReviewError("CONFLICT", "item decided concurrently") from exc
            return self._view(s, scope, item, latest)

    def _invalidate(
        self,
        s: Session,
        scope: TenantScope,
        item: ReviewItem,
        field_name: str | None,
        decision: str,
        decision_id: str,
        fields: list[dict[str, Any]],
    ) -> dict[str, Any]:
        repo = Repo(s, scope)
        exports = [
            e.id
            for e in s.execute(
                repo.select(ExportRow).where(
                    ExportRow.document_id == item.document_id, ExportRow.revision == item.revision
                )
            ).scalars()
        ]
        out: dict[str, Any] = {"fields": [field_name] if field_name else [], "exports": sorted(exports)}
        out["graph_edges"] = []
        if field_name is None or decision == "accept":
            return out
        dependents = affected(fields, {field_name}) - {field_name}
        out["fields"].extend(sorted(dependents))
        row = (
            s.execute(
                repo.select(GraphRevisionRow)
                .where(
                    GraphRevisionRow.document_id == item.document_id,
                    GraphRevisionRow.revision == item.revision,
                )
                .order_by(GraphRevisionRow.graph_revision.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        if row is None:
            return out
        g = Graph.from_json(row.graph)
        nodes = {f"field:{path}" for path in out["fields"]}
        stale = []
        for e in list(g.edges.values()):
            if e.status != "stale" and (e.src in nodes or e.dst in nodes):
                g.set_status(e.edge_id, "stale", f"REVIEW_DECISION:{decision_id}")
                stale.append(e.edge_id)
        if not stale:
            return out
        report = dict(row.report or {})
        report["edit"] = {"by": scope.principal_id, "review_decision": decision_id, "stale": stale}
        s.add(
            GraphRevisionRow(
                id=new_id("grv"),
                tenant_id=scope.tenant_id,
                workspace_id=row.workspace_id,
                document_id=row.document_id,
                revision=row.revision,
                graph_revision=row.graph_revision + 1,
                parent_graph_revision=row.graph_revision,
                builder=row.builder,
                digest=g.digest,
                graph=g.to_json(),
                report=report,
                created_by=scope.principal_id[:40],
            )
        )
        out["graph_edges"] = sorted(stale)
        out["graph_revision"] = row.graph_revision + 1
        return out

    def _audit(
        self, s: Session, scope: TenantScope, action: str, item: ReviewItem, data: dict[str, Any]
    ) -> None:
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=scope.tenant_id,
                actor=scope.principal_id,
                action=action,
                target=f"{item.id}@{item.document_id}/{item.revision}",
                data=data,
            )
        )
