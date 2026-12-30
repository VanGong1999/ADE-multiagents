"""Review handoff API (FR-37.3 scoped evidence reads, FR-38.5 versioned decisions, FR-22.5 claims)."""

from typing import Annotated, Any

from fastapi import FastAPI, Header, Query, Response

from omniocr.api.errors import ApiError
from omniocr.review.handoff import AssignBody, DecisionBody, EvidenceRequest, ReviewError, ReviewService

IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _err(exc: ReviewError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail or exc.code)


def register(app: FastAPI, svc: ReviewService, Scope: Any) -> None:  # noqa: N803 - dependency alias
    @app.get("/api/v1/review-corrections")
    def export_corrections(
        scope: Scope,
        cursor: Annotated[str | None, Query(max_length=120)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> dict[str, Any]:
        try:
            return svc.export_corrections(scope, cursor, limit)
        except ReviewError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/reviews/{item_id}")
    def get_review(scope: Scope, item_id: str, response: Response) -> dict[str, Any]:
        try:
            out = svc.get(scope, item_id)
        except ReviewError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.get(
        "/api/v1/reviews/{item_id}/receipts/{receipt_id}/bands/{page_index}",
        response_class=Response,
        responses={200: {"content": {"image/png": {}}}},
    )
    def band_image(scope: Scope, item_id: str, receipt_id: str, page_index: int) -> Response:
        try:
            data = svc.band_image(scope, item_id, receipt_id, page_index)
        except ReviewError as exc:
            raise _err(exc) from exc
        return Response(
            content=data,
            media_type="image/png",
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.post("/api/v1/reviews/{item_id}/assignment")
    def assign_review(
        scope: Scope, item_id: str, body: AssignBody, response: Response, if_match: IfMatch = None
    ) -> dict[str, Any]:
        try:
            out = svc.assign(scope, item_id, if_match, body)
        except ReviewError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/api/v1/reviews/{item_id}/claim")
    def claim_review(
        scope: Scope, item_id: str, response: Response, if_match: IfMatch = None
    ) -> dict[str, Any]:
        try:
            out = svc.claim(scope, item_id, if_match)
        except ReviewError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/api/v1/reviews/{item_id}/release")
    def release_review(
        scope: Scope, item_id: str, response: Response, if_match: IfMatch = None
    ) -> dict[str, Any]:
        try:
            out = svc.release(scope, item_id, if_match)
        except ReviewError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/api/v1/reviews/{item_id}/decisions", status_code=201)
    def decide_review(
        scope: Scope,
        item_id: str,
        body: DecisionBody,
        response: Response,
        if_match: IfMatch = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        try:
            out = svc.decide(scope, item_id, if_match, body, idempotency_key)
        except ReviewError as exc:
            raise _err(exc) from exc
        if out.get("replayed"):
            response.status_code = 200
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/api/v1/documents/{document_id}/evidence/query")
    def query_evidence(scope: Scope, document_id: str, body: EvidenceRequest) -> dict[str, Any]:
        try:
            return svc.query_evidence(scope, document_id, body)
        except ReviewError as exc:
            raise _err(exc) from exc
