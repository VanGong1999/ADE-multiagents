"""Uniform error envelope: {code, message, request_id, retryable, details}. No stack traces or paths."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from omniocr.config import DiskPressure
from omniocr.exports.service import ExportError
from omniocr.identity.service import AuthError
from omniocr.intake.service import IdempotencyConflict, LocalOCRConflict, OptionsRejected, QuotaExceeded
from omniocr.intake.validate import MediaRejected
from omniocr.observability.logs import event as log_event
from omniocr.storage.artifacts import ArtifactTooLarge

log = logging.getLogger("omniocr.api")


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        retryable: bool = False,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        self.details = details or {}


def not_found() -> ApiError:
    return ApiError(404, "NOT_FOUND", "resource not found")


def _body(
    request: Request,
    status: int,
    code: str,
    message: str,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    rid = getattr(request.state, "request_id", None)
    return JSONResponse(
        status_code=status,
        content={
            "code": code,
            "message": message,
            "request_id": rid,
            "retryable": retryable,
            "details": details or {},
        },
    )


def database_unavailable(exc: DBAPIError | PoolTimeout) -> bool:
    if isinstance(exc, PoolTimeout) or exc.connection_invalidated:
        return True
    code = getattr(exc.orig, "sqlstate", None)
    if isinstance(code, str):
        return code.startswith("08") or code in {"57P01", "57P02", "57P03", "53300", "25006"}
    # psycopg cannot report SQLSTATE when the server cannot be reached.
    return isinstance(exc, OperationalError) and type(exc.orig).__module__.startswith("psycopg")


def _outage(request: Request, code: str) -> JSONResponse:
    response = _body(
        request,
        503,
        code,
        "database temporarily unavailable",
        retryable=request.method in {"GET", "HEAD"},
        details={"retry_after_s": 2},
    )
    response.headers["Retry-After"] = "2"
    return response


def install(app: FastAPI) -> None:
    @app.exception_handler(DBAPIError)
    @app.exception_handler(PoolTimeout)
    async def _database(request: Request, exc: DBAPIError | PoolTimeout) -> JSONResponse:
        if not database_unavailable(exc):
            return await _internal(request, exc)
        readonly = isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) == "25006"
        return _outage(request, "DATABASE_READ_ONLY" if readonly else "DATABASE_UNAVAILABLE")

    @app.exception_handler(ApiError)
    async def _api(request: Request, exc: ApiError) -> JSONResponse:
        if exc.status == 503 and exc.code == "DATABASE_READ_ONLY":
            return _outage(request, exc.code)
        return _body(request, exc.status, exc.code, exc.message, exc.retryable, exc.details)

    @app.exception_handler(AuthError)
    async def _auth(request: Request, exc: AuthError) -> JSONResponse:
        if str(exc) == "forbidden":
            return _body(request, 403, "FORBIDDEN", "operation not permitted for this principal")
        return _body(request, 401, "UNAUTHENTICATED", "missing or invalid credentials")

    @app.exception_handler(LookupError)
    async def _lookup(request: Request, exc: LookupError) -> JSONResponse:
        return _body(request, 404, "NOT_FOUND", "resource not found")

    @app.exception_handler(FileNotFoundError)
    async def _fnf(request: Request, exc: FileNotFoundError) -> JSONResponse:
        return _body(request, 404, "NOT_FOUND", "resource not found")

    @app.exception_handler(LocalOCRConflict)
    async def _ocr_conflict(request: Request, exc: LocalOCRConflict) -> JSONResponse:
        return _body(request, 409, str(exc), "refresh the document before starting another OCR run")

    @app.exception_handler(IdempotencyConflict)
    async def _idem(request: Request, exc: IdempotencyConflict) -> JSONResponse:
        return _body(request, 409, "IDEMPOTENCY_CONFLICT", "idempotency key reused with a different request")

    @app.exception_handler(MediaRejected)
    async def _media(request: Request, exc: MediaRejected) -> JSONResponse:
        return _body(request, 415, exc.code, str(exc))

    @app.exception_handler(QuotaExceeded)
    async def _quota(request: Request, exc: QuotaExceeded) -> JSONResponse:
        resp = _body(request, 429, exc.code, str(exc), True, {"retry_after_s": exc.retry_after_s})
        resp.headers["Retry-After"] = str(exc.retry_after_s)
        return resp

    @app.exception_handler(OptionsRejected)
    async def _opts(request: Request, exc: OptionsRejected) -> JSONResponse:
        return _body(request, 409 if exc.code == "BATCH_CHANGED" else 422, exc.code, str(exc))

    @app.exception_handler(ExportError)
    async def _exp(request: Request, exc: ExportError) -> JSONResponse:
        return _body(request, 409 if exc.code == "BATCH_CHANGED" else 422, exc.code, str(exc))

    @app.exception_handler(ArtifactTooLarge)
    async def _big(request: Request, exc: ArtifactTooLarge) -> JSONResponse:
        return _body(request, 413, "FILE_TOO_LARGE", "upload exceeds the configured size limit")

    @app.exception_handler(DiskPressure)
    async def _disk(request: Request, exc: DiskPressure) -> JSONResponse:
        return _body(request, 503, "STORAGE_PRESSURE", "storage admission refused", retryable=True)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errs = [{"loc": [str(p) for p in e.get("loc", [])], "type": e.get("type")} for e in exc.errors()][:20]
        return _body(request, 422, "VALIDATION_ERROR", "request validation failed", details={"errors": errs})

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return _body(request, exc.status_code, code, "resource not found" if exc.status_code == 404 else code)

    @app.exception_handler(Exception)
    async def _internal(request: Request, exc: Exception) -> JSONResponse:
        log_event(
            log,
            "unhandled_error",
            logging.ERROR,
            request_id=getattr(request.state, "request_id", None),
            code=type(exc).__name__,
        )
        return _body(request, 500, "INTERNAL", "internal error", retryable=True)
