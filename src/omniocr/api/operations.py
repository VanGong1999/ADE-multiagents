"""Operation endpoints (FR-09), capabilities (FR-28.4) and usage manifests (FR-32.4)."""

import base64
import json
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from omniocr.api.errors import ApiError
from omniocr.intake.service import IdempotencyConflict
from omniocr.operations.service import OperationsService, OpError
from omniocr.operations.splits import SplitRequest


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ParseBody(_Body):
    options: dict[str, Any] | None = None


class VerifyBody(_Body):
    revision: int | None = Field(default=None, ge=1)
    fields: list[Annotated[str, Field(max_length=200)]] | None = Field(default=None, max_length=500)


class ExtractBody(_Body):
    page_index: int | None = Field(default=None, ge=0, strict=True)
    revision: int | None = Field(default=None, ge=1)
    schema_: dict[str, Any] = Field(alias="schema")


class ClassifyBody(_Body):
    revision: int | None = Field(default=None, ge=1)
    templates: list[Annotated[str, Field(max_length=64)]] | None = Field(default=None, max_length=50)


class EvaluateBody(_Body):
    revision: int | None = Field(default=None, ge=1)
    ground_truth: dict[Annotated[str, Field(max_length=200)], str | None] | None = Field(
        default=None, max_length=2000
    )


def _err(exc: OpError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail or exc.code)


def encode_cursor(created_at: datetime, row_id: str) -> str:
    raw = json.dumps({"t": created_at.isoformat(), "i": row_id}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    try:
        body = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        t, i = datetime.fromisoformat(body["t"]), body["i"]
        if not isinstance(i, str) or len(i) > 40:
            raise ValueError(i)
    except (ValueError, KeyError, TypeError) as exc:
        raise ApiError(400, "INVALID_CURSOR", "cursor is malformed; restart from the first page") from exc
    return t, i


def register(app: FastAPI, svc: OperationsService, Scope: Any) -> None:  # noqa: N803 - dependency alias
    Rev = Annotated[int | None, Query(ge=1)]

    @app.get("/api/v1/capabilities")
    def capabilities(scope: Scope) -> dict[str, Any]:
        return svc.capabilities(scope)

    @app.get("/api/v1/jobs/{job_id}/usage")
    def usage(scope: Scope, job_id: str) -> dict[str, Any]:
        try:
            return svc.usage(scope, job_id)
        except OpError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/documents/{document_id}/inspect")
    def inspect(scope: Scope, document_id: str, revision: Rev = None) -> dict[str, Any]:
        try:
            return svc.inspect(scope, document_id, revision)
        except OpError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/documents/{document_id}/parse", status_code=202)
    def parse(
        scope: Scope,
        document_id: str,
        body: ParseBody,
        response: Response,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        try:
            out = svc.parse(scope, document_id, idempotency_key, body.options)
        except OpError as exc:
            raise _err(exc) from exc
        if out["replayed"]:
            response.status_code = 200
        response.headers["Location"] = out["status_url"]
        return out

    @app.post("/api/v1/documents/{document_id}/verify")
    def verify(scope: Scope, document_id: str, body: VerifyBody) -> dict[str, Any]:
        try:
            return svc.verify(scope, document_id, body.revision, body.fields)
        except OpError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/documents/{document_id}/extract")
    def extract(scope: Scope, document_id: str, body: ExtractBody) -> dict[str, Any]:
        try:
            return svc.extract(scope, document_id, body.revision, body.schema_, page_index=body.page_index)
        except OpError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/documents/{document_id}/split", status_code=202)
    def split(
        scope: Scope,
        document_id: str,
        body: SplitRequest,
        response: Response,
        idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=200)],
    ) -> dict[str, Any]:
        try:
            job = svc.ctx.intake.reprocess(scope, document_id, idempotency_key, split=body)
        except IdempotencyConflict as exc:
            if str(exc) == "STALE_SPLIT":
                raise ApiError(409, "STALE_SPLIT", "refresh the document before splitting") from exc
            raise
        response.headers["Location"] = f"/api/v1/jobs/{job.job_id}"
        if job.replayed:
            response.status_code = 200
        return {
            "job_id": job.job_id,
            "document_id": job.document_id,
            "replayed": job.replayed,
            "source_revision": body.revision,
        }

    @app.post("/api/v1/documents/{document_id}/classify")
    def classify(scope: Scope, document_id: str, body: ClassifyBody) -> dict[str, Any]:
        try:
            return svc.classify(scope, document_id, body.revision, body.templates)
        except OpError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/documents/{document_id}/graph/views/{view}")
    def graph_view(
        scope: Scope, document_id: str, view: Literal["physical", "logical"], revision: Rev = None
    ) -> dict[str, Any]:
        try:
            return svc.graph_view(scope, document_id, revision, view)
        except OpError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/documents/{document_id}/evaluate")
    def evaluate(scope: Scope, document_id: str, body: EvaluateBody) -> dict[str, Any]:
        try:
            return svc.evaluate(scope, document_id, body.revision, body.ground_truth)
        except OpError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/documents/{document_id}/compare")
    def compare(
        scope: Scope,
        document_id: str,
        base: Annotated[int, Query(ge=1)],
        other: Annotated[int, Query(ge=1)],
    ) -> dict[str, Any]:
        try:
            return svc.compare(scope, document_id, base, other)
        except OpError as exc:
            raise _err(exc) from exc
