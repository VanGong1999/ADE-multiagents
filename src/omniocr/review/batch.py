"""Read-only batch inbox. Work eligibility is a hint. Each write rechecks the live item."""

from datetime import datetime
from typing import Any, Literal, get_args

from sqlalchemy import ColumnElement, and_, case, func, literal, or_, select, true

from omniocr.domain.amount import AMOUNT_ALERTS
from omniocr.domain.states import ReviewStatus
from omniocr.extraction.cny import HOLD_REASONS
from omniocr.extraction.invoice import INVOICE_ALERTS
from omniocr.extraction.receipts import HOLD as RECEIPT_HOLD
from omniocr.identity.service import AuthError, authorize
from omniocr.pipeline.queue import now
from omniocr.review.handoff import OPEN
from omniocr.storage.models import Document, Job, ReviewDecisionRow, ReviewItem, RevisionRow
from omniocr.storage.repo import Repo

Queue = Literal["pending", "available", "mine", "second", "arbitration", "resolved"]
Kind = Literal["missing", "amount", "conflict", "page", "field", "other"]
Focus = Literal[
    "amount",
    "sign_date",
    "contract_no",
    "parties",
    "signer",
    "invoice_no",
    "invoice_code",
    "issue_date",
    "pre_tax",
    "tax",
    "trader",
    "field_conflict",
    "format_issue",
    "ocr_numbers",
    "ocr_overlap",
    "quantity_overlap",
]
FORMAT_ISSUES = {
    "CNY_WORDS_ONLY",
    "CNY_CURRENCY_WRAP",
    "CNY_WORDS_WRAPPED",
    "CNY_AGREEMENT_SCOPE",
    "AMOUNT_FRAGMENTED_DIGITS",
    "AMOUNT_CLAUSE_CONTINUES",
    "AMOUNT_FORM_REVIEW",
    "DATE_SEPARATOR_MISSING",
    "DATE_MIXED_SEPARATORS",
    "DATE_STENCIL_REVIEW",
    "ALTERNATIVE_FORMAT",
    "AMBIGUOUS_NUMBER",
    "BOOLEAN_UNPARSEABLE",
    "CONSTRAINT_ENUM",
    "CONSTRAINT_LENGTH",
    "CONSTRAINT_MULTIPLE",
    "CONSTRAINT_PATTERN",
    "CONSTRAINT_RANGE",
    "CURRENCY_MARK_UNSUPPORTED",
    "CURRENCY_UNIT_MISMATCH",
    "DATE_INVALID",
    "DATE_PRECISION_MONTH",
    "DATE_ISOLATED_HEADING",
    "DATE_SEPARATOR_VARIANT",
    "DATE_UNPARSEABLE",
    "DIGITS_EXPECTED",
    "IDENTIFIER_FORMAT",
    "INTEGER_EXPECTED",
    "NUMBER_UNPARSEABLE",
    "QUALIFIED_NUMBER",
}
FOCUS_FIELDS = {
    "amount": ("amount", "total"),
    "sign_date": ("sign_date",),
    "contract_no": ("contract_no",),
    "parties": ("party_a", "party_b"),
    "signer": ("signer",),
    "invoice_no": ("invoice_no", "receipt_no"),
    "invoice_code": ("invoice_code",),
    "issue_date": ("issue_date",),
    "pre_tax": ("amount_ex_tax", "subtotal"),
    "tax": ("tax_amount", "tax_rate", "tax"),
    "trader": ("buyer_name", "seller_name", "merchant"),
}


def _field_target(names: tuple[str, ...]) -> ColumnElement[bool]:
    target = ReviewItem.target
    # Match scalar fields and namespaced record scalars only. An individual
    # line item's amount must never be counted as a document total.
    return or_(
        target.in_([f"field:{name}" for name in names]),
        target.regexp_match(r"^field:records\[[0-9]+\]\.(" + "|".join(names) + r")$"),
    )


def _source_conflict() -> ColumnElement[bool]:
    # The primary reason is always first; additional reasons describe page scope and grouping.
    return and_(
        ReviewItem.target.like("page:%"), ReviewItem.reason_codes[0].as_string() == "OCR_SOURCE_CONFLICT"
    )


def _has_reason(dialect: str, reasons: set[str]) -> ColumnElement[bool]:
    codes = (
        func.json_array_elements_text(ReviewItem.reason_codes).table_valued("value").render_derived()
        if dialect == "postgresql"
        else func.json_each(ReviewItem.reason_codes).table_valued("value")
    )
    return (
        select(1).select_from(codes).where(codes.c.value.in_(sorted(reasons))).correlate(ReviewItem).exists()
    )


def _field_reason(dialect: str, reasons: set[str]) -> ColumnElement[bool]:
    return and_(ReviewItem.target.like("field:%"), _has_reason(dialect, reasons))


def _amount_alert(dialect: str) -> ColumnElement[bool]:
    return _field_reason(dialect, {*HOLD_REASONS, *AMOUNT_ALERTS, *INVOICE_ALERTS, RECEIPT_HOLD})


def _pending_review() -> ColumnElement[bool]:
    return and_(ReviewItem.status.in_(OPEN), _current_review())


def _current_review() -> ColumnElement[bool]:
    latest = (
        select(func.max(RevisionRow.revision))
        .where(
            RevisionRow.document_id == ReviewItem.document_id, RevisionRow.tenant_id == ReviewItem.tenant_id
        )
        .correlate(ReviewItem)
        .scalar_subquery()
    )
    return ReviewItem.revision == latest


def batch_queue(
    repo: Repo,
    batch_id: str,
    queue: Queue,
    kind: Kind | None,
    document_id: str | None,
    limit: int,
    after: tuple[datetime, str] | None,
    focus: Focus | None = None,
    *,
    by_file: bool = False,
    after_document: str | None = None,
) -> dict[str, Any]:
    scope = repo.scope
    authorize(scope, "jobs:read")
    authorize(scope, "reviews:read")
    at = now()
    try:
        authorize(scope, "reviews:write")
        writable = True
    except AuthError:
        writable = False
    r = ReviewItem
    d = ReviewDecisionRow
    decision = (
        repo.select(d)
        .with_only_columns(d.id)
        .where(d.review_item_id == r.id, d.document_id == r.document_id, d.revision == r.revision)
        .correlate(r)
    )
    # A proposal followed by a disagreement is terminal for both actors. Only a third
    # reviewer can close the item. Final decisions cannot re-open within this revision.
    second = r.status == ReviewStatus.AWAITING_SECOND_REVIEW.value
    arbitration = decision.where(d.stage == "disagreement").exists()
    participated = decision.where(
        d.stage.in_(("proposal", "disagreement")), d.decided_by == scope.principal_id
    ).exists()
    expired = and_(
        r.status == ReviewStatus.CLAIMED.value, or_(r.claim_expires_at.is_(None), r.claim_expires_at <= at)
    )
    active = r.status.in_(OPEN)
    stage = case((~active, "resolved"), (second, "second"), (arbitration, "arbitration"), else_="initial")
    access = case(
        (~active, "resolved"),
        (literal(not writable), "read_only"),
        (Job.created_by == scope.principal_id, "submitter"),
        (and_(or_(second, arbitration), participated), "independent"),
        (second, "available"),
        (and_(expired, r.assigned_to == scope.principal_id), "reclaim"),
        (expired, "available"),
        (r.assigned_to == scope.principal_id, "mine"),
        (r.assigned_to.is_not(None), "other"),
        else_="available",
    )
    category = case(
        (_amount_alert(repo.s.get_bind().dialect.name), "amount"),
        (_source_conflict(), "conflict"),
        (_field_reason(repo.s.get_bind().dialect.name, {"FIELD_NOT_FOUND"}), "missing"),
        (r.target.like("page:%"), "page"),
        (r.target.like("field:%"), "field"),
        else_="other",
    )
    field_group = case(
        *((_field_target(names), key) for key, names in FOCUS_FIELDS.items()),
        else_=None,
    )
    # Existing groups can have a derived match without changing the original reasons.
    unindexed = and_(_source_conflict(), r.number_index.is_(None))
    # Restrict to the latest published revision, even when a newer job has failed.
    # Do not deserialize IR, OCR text, reviewer notes or decisions in this listing.
    dialect = repo.s.get_bind().dialect.name
    items = (
        repo.select(r)
        .with_only_columns(
            r.id,
            r.document_id,
            r.created_at,
            r.job_id,
            r.revision,
            r.atom_id,
            r.target,
            r.reason_codes,
            r.status,
            Document.filename,
            stage.label("stage"),
            access.label("access"),
            category.label("kind"),
            r.number_index,
            unindexed.label("unindexed"),
            field_group.label("field_group"),
            _field_reason(repo.s.get_bind().dialect.name, FORMAT_ISSUES).label("format_issue"),
            _field_reason(dialect, {"INVOICE_QUANTITY_OVERLAP"}).label("quantity_overlap"),
            _field_reason(dialect, {"FIELD_CONFLICT"}).label("field_conflict"),
            and_(
                _source_conflict(),
                or_(
                    r.number_index == "match",
                    _has_reason(dialect, {"OCR_NUMBER_CONFLICT", "OCR_OVERLAPPING_NUMBER"}),
                ),
            ).label("ocr_numbers"),
            and_(
                _source_conflict(), _has_reason(dialect, {"OCR_OVERLAPPING_ROW", "OCR_OVERLAPPING_NUMBER"})
            ).label("ocr_overlap"),
        )
        .join(
            Document,
            and_(
                Document.id == r.document_id,
                Document.tenant_id == r.tenant_id,
                Document.workspace_id == r.workspace_id,
            ),
        )
        .join(
            Job,
            and_(
                Job.id == r.job_id,
                Job.document_id == r.document_id,
                Job.tenant_id == r.tenant_id,
                Job.workspace_id == r.workspace_id,
            ),
        )
        .join(
            RevisionRow,
            and_(
                RevisionRow.job_id == r.job_id,
                RevisionRow.revision == r.revision,
                RevisionRow.document_id == r.document_id,
                RevisionRow.tenant_id == r.tenant_id,
                RevisionRow.workspace_id == r.workspace_id,
            ),
        )
        .where(
            Document.batch_id == batch_id,
            Document.deleted_at.is_(None),
            RevisionRow.purged_at.is_(None),
            _current_review(),
        )
        .cte()
    )
    c = items.c
    pending = c.stage != "resolved"
    scopes = {
        "pending": pending,
        "available": c.access.in_(("mine", "available", "reclaim")),
        "mine": c.access == "mine",
        "second": c.stage == "second",
        "arbitration": c.stage == "arbitration",
        "resolved": c.stage == "resolved",
    }
    matches = scopes[queue]
    focus_tests = {key: c.field_group == key for key in FOCUS_FIELDS}
    focus_tests.update(
        field_conflict=c.field_conflict,
        format_issue=c.format_issue,
        ocr_numbers=c.ocr_numbers,
        ocr_overlap=c.ocr_overlap,
        quantity_overlap=c.quantity_overlap,
    )
    if by_file:
        # Group before pagination. Count reviews, never sum overlapping dimensions.
        summary = (
            select(
                c.document_id,
                c.filename,
                c.revision,
                func.count().label("total"),
                *(func.count().filter(c.kind == key).label(f"kind_{key}") for key in get_args(Kind)),
                *(func.count().filter(test).label(f"focus_{key}") for key, test in focus_tests.items()),
                func.count().over().label("file_count"),
                func.sum(func.count()).over().label("review_count"),
            )
            .where(matches)
            .group_by(c.document_id, c.filename, c.revision)
            .subquery()
        )
        query = select(summary).order_by(summary.c.document_id).limit(limit + 1)
        if after_document:
            query = query.where(summary.c.document_id > after_document)
        files = repo.s.execute(query).mappings().all()
        return {
            "batch_id": batch_id,
            "queue": queue,
            "file_count": files[0]["file_count"] if files else None if after_document else 0,
            "review_count": int(files[0]["review_count"]) if files else None if after_document else 0,
            "files": [
                {
                    "document_id": row["document_id"],
                    "filename": row["filename"],
                    "revision": row["revision"],
                    "total": row["total"],
                    "kinds": {k: row[f"kind_{k}"] for k in get_args(Kind)},
                    "focuses": {k: row[f"focus_{k}"] for k in focus_tests},
                }
                for row in files[:limit]
            ],
            "next_document": files[limit - 1]["document_id"] if len(files) > limit else None,
        }
    if document_id is not None:
        matches = and_(matches, c.document_id == document_id)
    facets = {key: and_(matches, test) for key, test in focus_tests.items()}
    if focus is not None:
        matches = facets[focus]
    kinds = {k: and_(matches, c.kind == k) for k in get_args(Kind)}
    if kind is not None:
        matches = kinds[kind]
    # Counters and the visible page must observe a single database snapshot, even
    # if another reviewer submits while navigating. Empty pages still carry totals.
    stats = select(
        func.count(c.document_id.distinct()).filter(pending).label("files"),
        func.count(c.document_id.distinct()).filter(c.unindexed).label("index_pending"),
        func.min(c.document_id).filter(c.unindexed).label("index_next"),
        func.count().filter(c.number_index == "unavailable").label("index_unavailable"),
        *(func.count().filter(test).label(k) for k, test in scopes.items()),
        *(func.count().filter(test).label(f"focus_{k}") for k, test in facets.items()),
        *(func.count().filter(test).label(f"kind_{k}") for k, test in kinds.items()),
        func.count().filter(matches).label("matched"),
    ).subquery()
    part = select(items).where(matches)
    if after:
        timestamp, row_id = after
        part = part.where(or_(c.created_at > timestamp, and_(c.created_at == timestamp, c.id > row_id)))
    page = part.order_by(c.created_at, c.id).limit(limit + 1).subquery()
    result = (
        repo.s.execute(
            select(stats, page)
            .select_from(stats.outerjoin(page, true()))
            .order_by(page.c.created_at, page.c.id)
        )
        .mappings()
        .all()
    )
    first = result[0]
    keys = page.c.keys()
    rows = [
        {
            k: row[k]
            for k in keys
            if k
            not in (
                "created_at",
                "unindexed",
                "number_index",
                "field_group",
                "field_conflict",
                "format_issue",
                "ocr_numbers",
                "ocr_overlap",
                "quantity_overlap",
            )
        }
        for row in result[:limit]
        if row["id"]
    ]
    for row, source in zip(rows, result, strict=False):
        if source["number_index"] == "match" and "OCR_NUMBER_CONFLICT" not in row["reason_codes"]:
            row["indexed_number_conflict"] = True
    return dict(
        batch_id=batch_id,
        number_index={
            "pending_files": first["index_pending"],
            "next_document": first["index_next"],
            "unavailable_groups": first["index_unavailable"],
        },
        counts={k: first[k] for k in ("files", *scopes)},
        focuses={k: first[f"focus_{k}"] for k in facets},
        kinds={k: first[f"kind_{k}"] for k in kinds},
        matched=first["matched"],
        reviews=rows,
        after=(result[limit - 1]["created_at"], result[limit - 1]["id"]) if len(result) > limit else None,
    )
