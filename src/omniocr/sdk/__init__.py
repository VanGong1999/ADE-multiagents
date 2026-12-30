"""Python SDK for the OmniOCR-Hub HTTP API (FR-11).

Typed client with explicit timeouts, bounded retries and exception classes. Retries apply to idempotent
reads and to submissions that carry an ``Idempotency-Key`` (one is generated when the caller gives none),
so a retried upload can never create a second job. Nothing here grants authority: every call is checked
by the server against the API key's roles."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal

import httpx

from omniocr.domain.upload_batch import slot_key, upload_batch_key

__all__ = [
    "ApiError",
    "AuthError",
    "Client",
    "ConflictError",
    "Event",
    "NotFoundError",
    "NotReadyError",
    "PermissionDeniedError",
    "TimeoutError_",
    "ValidationError",
]

RETRY_STATUS = {429, 502, 503, 504}
TERMINAL = {"succeeded", "partial", "failed", "cancelled"}


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, message: str, request_id: str | None, retryable: bool, details: Any
    ) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message
        self.request_id, self.retryable, self.details = request_id, retryable, details


class AuthError(ApiError):
    pass


class PermissionDeniedError(ApiError):
    pass


class NotFoundError(ApiError):
    pass


class ConflictError(ApiError):
    pass


class NotReadyError(ConflictError):
    pass


class ValidationError(ApiError):
    pass


class TimeoutError_(Exception):  # noqa: N801 - avoid shadowing the builtin
    def __init__(self, job_id: str, status: str) -> None:
        super().__init__(f"job {job_id} still {status}")
        self.job_id, self.status = job_id, status


_BY_STATUS: dict[int, type[ApiError]] = {
    401: AuthError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    422: ValidationError,
}


@dataclass(frozen=True)
class Event:
    id: int | None
    kind: str
    data: dict[str, Any]


class Client:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 0.5,
        http: httpx.Client | None = None,
    ) -> None:
        if retries < 0 or retries > 10:
            raise ValueError("retries must be within 0..10")
        self._http = http or httpx.Client(base_url=base_url, timeout=timeout)
        self._base = base_url.rstrip("/")
        self._auth = {"Authorization": f"Bearer {api_key}"}
        self.retries, self.backoff, self.timeout = retries, backoff, timeout

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ transport

    def _request(
        self, method: str, path: str, *, retry: bool, headers: dict[str, str] | None = None, **kw: Any
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                r = self._http.request(
                    method, self._base + path, headers={**self._auth, **(headers or {})}, **kw
                )
            except httpx.TransportError:
                if not retry or attempt >= self.retries:
                    raise
            else:
                if r.status_code < 400:
                    return r
                if not (retry and r.status_code in RETRY_STATUS and attempt < self.retries):
                    raise self._error(r)
            attempt += 1
            time.sleep(self.backoff * 2 ** (attempt - 1))

    @staticmethod
    def _error(r: httpx.Response) -> ApiError:
        try:
            body = r.json()
        except ValueError:
            body = {}
        code = body.get("code", "HTTP_ERROR") if isinstance(body, dict) else "HTTP_ERROR"
        cls = NotReadyError if code == "RESULT_NOT_READY" else _BY_STATUS.get(r.status_code, ApiError)
        return cls(
            r.status_code,
            code,
            body.get("message", r.reason_phrase) if isinstance(body, dict) else r.reason_phrase,
            r.headers.get("X-Request-ID"),
            bool(body.get("retryable")) if isinstance(body, dict) else False,
            body.get("details") if isinstance(body, dict) else None,
        )

    def _get(self, path: str, **params: Any) -> Any:
        return self._request(
            "GET", path, retry=True, params={k: v for k, v in params.items() if v is not None}
        ).json()

    def _post(self, path: str, body: dict[str, Any], *, retry: bool = False) -> Any:
        return self._request("POST", path, retry=retry, json=body).json()

    # ------------------------------------------------------------------ jobs

    def capabilities(self) -> dict[str, Any]:
        return dict(self._get("/api/v1/capabilities"))

    def submit(
        self,
        file: str | Path | bytes | BinaryIO,
        *,
        filename: str | None = None,
        options: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        batch_key: str | None = None,
    ) -> dict[str, Any]:
        with ExitStack() as owned:
            if isinstance(file, (str, Path)):
                # Keep one descriptor through retries, even if the path is replaced.
                data: bytes | BinaryIO = owned.enter_context(Path(file).open("rb"))
                filename = filename or Path(file).name
            elif (
                not isinstance(file, bytes)
                and self.retries
                and not getattr(file, "seekable", lambda: False)()
            ):
                # HTTPX rewinds seekable inputs. A pipe would silently send EOF on retry.
                replay = owned.enter_context(tempfile.TemporaryFile(mode="w+b"))
                shutil.copyfileobj(file, replay, length=1 << 20)
                replay.seek(0)
                data = replay
            else:
                data = file
            key = idempotency_key or f"sdk-{uuid.uuid4().hex}"
            r = self._request(
                "POST",
                "/api/v1/jobs",
                retry=True,
                headers={"Idempotency-Key": key},
                files={"file": (filename or "upload", data)},
                data={
                    **({"options": json.dumps(options)} if options is not None else {}),
                    **({"batch_key": batch_key} if batch_key is not None else {}),
                },
            )
            return dict(r.json())

    def submit_batch(
        self,
        files: Sequence[Path | str],
        *,
        options: dict[str, Any] | None = None,
        batch_key: str | None = None,
        serial_timeout: float | None = None,
        on_submitted: Callable[[int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Submit ordered paths sequentially. Resume with the same key and original order.

        File errors do not block siblings. Stop scheduling after an outage or
        authorization error and mark the rest deferred. Processing is asynchronous.
        With serial_timeout (seconds), wait for each accepted job before submitting
        the next file. A wait failure preserves the job ID and defers later slots.
        The last job is still asynchronous. HTTP timeouts apply to individual polls.
        on_submitted receives the zero-based slot and job ID for each accepted or
        replayed job before waiting. Callback exceptions propagate to the caller.
        """
        if isinstance(files, (str, bytes)):
            raise ValueError("expected a sequence of paths")
        if on_submitted is not None and not callable(on_submitted):
            raise TypeError("on_submitted must be callable")
        if serial_timeout is not None and (
            type(serial_timeout) not in (int, float) or not 0 < serial_timeout <= 86400
        ):
            raise ValueError("serial_timeout must be in (0, 86400] seconds")
        key = upload_batch_key(len(files), batch_key)
        paths = tuple(Path(file) for file in files)
        if options is not None:
            json.dumps(options, allow_nan=False)
        batch_id = None
        entries: list[dict[str, Any]] = []
        stopped = False
        for i, path in enumerate(paths):
            entry: dict[str, Any] = {"index": i, "filename": path.name, "status": "deferred"}
            entries.append(entry)
            if stopped:
                continue
            try:
                if not path.is_file():
                    raise FileNotFoundError()
                with path.open("rb") as stream:
                    response = self.submit(
                        stream,
                        filename=path.name,
                        options=options,
                        idempotency_key=slot_key(key, i),
                        batch_key=key,
                    )
            except OSError:
                entry.update(status="failed", error="FILE_READ_ERROR")
            except ApiError as exc:
                entry.update(status="failed", error=exc.code)
                stopped = exc.status in (401, 403, 429) or exc.status >= 500
            except (httpx.TransportError, ValueError):
                entry.update(status="unknown", error="SUBMISSION_UNCONFIRMED")
                stopped = True
            else:
                if (
                    not response.get("job_id")
                    or not response.get("batch_id")
                    or (batch_id and batch_id != response["batch_id"])
                ):
                    entry.update(status="unknown", error="INVALID_SUBMISSION_RECEIPT")
                    stopped = True
                    continue
                batch_id = response["batch_id"]
                entry.update(status="submitted", job_id=response["job_id"], replayed=response.get("replayed"))
                if on_submitted is not None:
                    on_submitted(i, response["job_id"])
                if serial_timeout is not None and i + 1 < len(paths):
                    try:
                        final = self.wait(response["job_id"], timeout=serial_timeout)
                    except TimeoutError_:
                        entry["wait_error"] = "WAIT_TIMEOUT"
                        stopped = True
                    except (ApiError, httpx.HTTPError, ValueError, TypeError, KeyError):
                        entry["wait_error"] = "STATUS_UNCONFIRMED"
                        stopped = True
                    else:
                        entry["job_status"] = final["status"]
        return {"batch_key": key, "batch_id": batch_id, "files": entries}

    def job(self, job_id: str) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/jobs/{job_id}"))

    def field_reviews(
        self,
        job_id: str,
        *,
        revision: int,
        field_path: str,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """Read review items for one exact field and version, including completed items."""
        if not job_id or not field_path or type(revision) is not int or revision < 1:
            raise ValueError("expected a job, positive revision and field path")
        return dict(
            self._get(
                "/api/v1/reviews",
                job_id=job_id,
                revision=revision,
                field_path=field_path,
                status="all",
                limit=limit,
                cursor=cursor,
            )
        )

    @staticmethod
    def _review_path(item_id: str) -> str:
        if not re.fullmatch(r"rvw_[a-z0-9]{26}", item_id):
            raise ValueError("invalid review id")
        return f"/api/v1/reviews/{item_id}"

    def review(self, item_id: str) -> dict[str, Any]:
        """Read a review and its current etag. Keep the returned revision and version together."""
        return dict(self._get(self._review_path(item_id)))

    def _review_action(
        self,
        item_id: str,
        action: Literal["claim", "release", "assignment", "decisions"],
        etag: str,
        body: dict[str, Any] | None = None,
        key: str | None = None,
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[0-9]+[.][0-9]+", etag):
            raise ValueError("pass the etag from the review response body")
        headers = {"If-Match": f'"{etag}"'}
        if key is not None:
            if not re.fullmatch(r"[!-~]{1,80}", key):
                raise ValueError("invalid idempotency key")
            headers["Idempotency-Key"] = key
        return dict(
            self._request(
                "POST",
                f"{self._review_path(item_id)}/{action}",
                headers=headers,
                json=body,
                retry=key is not None,
            ).json()
        )

    def claim_review(self, item_id: str, *, etag: str) -> dict[str, Any]:
        return self._review_action(item_id, "claim", etag)

    def release_review(self, item_id: str, *, etag: str) -> dict[str, Any]:
        return self._review_action(item_id, "release", etag)

    def assign_review(self, item_id: str, principal_id: str | None, *, etag: str) -> dict[str, Any]:
        return self._review_action(item_id, "assignment", etag, {"principal_id": principal_id})

    def review_evidence(
        self,
        document_id: str,
        item_id: str,
        *,
        revision: int,
        query: dict[str, Any],
        gap_index: int | None = None,
        previous_receipt_id: str | None = None,
    ) -> dict[str, Any]:
        """Read evidence as the deciding principal. A receipt belongs to this item version only."""
        self._review_path(item_id)
        if not re.fullmatch(r"doc_[a-z0-9]{26}", document_id) or type(revision) is not int or revision < 1:
            raise ValueError("invalid document or revision")
        return dict(
            self._post(
                f"/api/v1/documents/{document_id}/evidence/query",
                {
                    "review_item_id": item_id,
                    "revision": revision,
                    "query": query,
                    "gap_index": gap_index,
                    "previous_receipt_id": previous_receipt_id,
                },
            )
        )

    def review_band_image(self, item_id: str, receipt_id: str, page_index: int) -> bytes:
        """Return the original local PDF recheck PNG from this reviewer's current evidence receipt."""
        base = self._review_path(item_id)
        if not re.fullmatch(r"rcp_[a-z0-9]{26}", receipt_id) or type(page_index) is not int or page_index < 0:
            raise ValueError("invalid evidence receipt or page")
        response = self._request("GET", f"{base}/receipts/{receipt_id}/bands/{page_index}", retry=True)
        if response.headers.get("content-type") != "image/png" or not response.content.startswith(
            b"\x89PNG\r\n\x1a\n"
        ):
            raise ValueError("invalid regional image")
        return response.content

    def decide_review(
        self,
        item_id: str,
        decision: Literal["accept", "correct", "reject"],
        *,
        etag: str,
        receipt_id: str,
        value: str | None = None,
        note: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Submit one human decision. A proposal awaiting confirmation has no final effect."""
        if decision not in {"accept", "correct", "reject"} or (decision == "correct") != (value is not None):
            raise ValueError("only a correction requires a value")
        key = uuid.uuid4().hex if idempotency_key is None else idempotency_key
        return self._review_action(
            item_id,
            "decisions",
            etag,
            {
                "decision": decision,
                "receipt_id": receipt_id,
                "value": value,
                "note": note,
            },
            key,
        )

    def batch_review_files(
        self,
        batch_id: str,
        *,
        queue: Literal["pending", "available", "mine", "second", "arbitration", "resolved"] = "pending",
        limit: int = 20,
        after_document: str | None = None,
    ) -> dict[str, Any]:
        """Page through a queue by file. Pass next_document as after_document."""
        if not re.fullmatch("batch_[0-9a-f]{32}", batch_id):
            raise ValueError("invalid batch id")
        return dict(
            self._get(
                f"/api/v1/batches/{batch_id}/reviews/files",
                queue=queue,
                limit=limit,
                after_document=after_document,
            )
        )

    def index_review_numbers(self, batch_id: str, document_id: str) -> dict[str, Any]:
        """Index one older document from saved OCR evidence without running any models."""
        if not re.fullmatch("batch_[0-9a-f]{32}", batch_id) or not re.fullmatch(
            "doc_[a-zA-Z0-9]{1,36}", document_id
        ):
            raise ValueError("invalid batch or document id")
        return dict(
            self._post(f"/api/v1/batches/{batch_id}/reviews/number-index/{document_id}", {}, retry=True)
        )

    def batch_reviews(
        self,
        batch_id: str,
        *,
        queue: Literal["pending", "available", "mine", "second", "arbitration", "resolved"] = "pending",
        kind: Literal["missing", "amount", "conflict", "page", "field", "other"] | None = None,
        focus: Literal[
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
        | None = None,
        document_id: str | None = None,
        limit: int = 30,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        """One page of current review targets with whole-batch counts. No implicit claims."""
        if not re.fullmatch("batch_[0-9a-f]{32}", batch_id):
            raise ValueError("invalid batch id")
        return dict(
            self._get(
                f"/api/v1/batches/{batch_id}/reviews",
                queue=queue,
                kind=kind,
                focus=focus,
                document_id=document_id,
                limit=limit,
                cursor=cursor,
            )
        )

    def jobs(
        self,
        *,
        status: str | None = None,
        batch_id: str | None = None,
        batch_history: bool = False,
        include_review_counts: bool = False,
        include_steps: bool = False,
        amount_review: Literal["pending", "second", "closed"] | None = None,
        page_size: int = 50,
        max_items: int = 1000,
    ) -> Iterator[dict[str, Any]]:
        cursor: str | None = None
        seen = 0
        while seen < max_items:
            page = self._get(
                "/api/v1/jobs",
                status=status,
                limit=page_size,
                cursor=cursor,
                batch_id=batch_id,
                batch_history=True if batch_history else None,
                include_review_counts=True if include_review_counts else None,
                include_steps=True if include_steps else None,
                amount_review=amount_review,
            )
            for j in page["jobs"]:
                if seen >= max_items:
                    return
                seen += 1
                yield j
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def wait(self, job_id: str, *, timeout: float = 300.0, poll: float = 1.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            j = self.job(job_id)
            if j.get("job_id") != job_id:
                raise ValueError("job status does not match requested job")
            if j["status"] in TERMINAL:
                return j
            if time.monotonic() >= deadline:
                raise TimeoutError_(job_id, j["status"])
            time.sleep(min(poll, max(0.0, deadline - time.monotonic())))

    def cancel(self, job_id: str) -> dict[str, Any]:
        return dict(self._post(f"/api/v1/jobs/{job_id}/cancel", {}, retry=True))

    def rerun(
        self, job_id: str, *, template: str | None = None, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """Create a new job from a terminal job. Reuse the same key after an uncertain response."""
        key = idempotency_key or f"sdk-rerun-{uuid.uuid4().hex}"
        response = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/rerun",
            retry=True,
            params={"template": template} if template else {},
            headers={"Idempotency-Key": key},
        )
        return dict(response.json())

    def reread_local(self, job_id: str, engine: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Reprocess an original file with another local image engine, preserving earlier revisions."""
        response = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/local-ocr",
            retry=True,
            json={"engine": engine},
            headers={"Idempotency-Key": idempotency_key or f"sdk-ocr-{uuid.uuid4().hex}"},
        )
        return dict(response.json())

    def set_deskew(
        self, job_id: str, enabled: bool, *, scan_recovery: bool = False, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """Redo the original CPU file as a new revision, retaining prior evidence.

        Explicit scan recovery uses the current policy, including on older recovered scans.
        """
        if type(enabled) is not bool or type(scan_recovery) is not bool or (scan_recovery and not enabled):
            raise ValueError("scan recovery requires deskew")
        response = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/deskew",
            retry=True,
            json={"enabled": enabled, **({"scan_recovery": True} if scan_recovery else {})},
            headers={"Idempotency-Key": idempotency_key or f"sdk-deskew-{uuid.uuid4().hex}"},
        )
        return dict(response.json())

    def change_page_languages(
        self,
        job_id: str,
        pages: dict[int, Literal["eng", "chi_sim", "chi_sim+eng", "inherit"]],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Apply or clear OCR language overrides on zero-based CPU pages, producing a new revision."""
        if not pages or any(type(i) is not int or i < 0 for i in pages):
            raise ValueError("expected zero-based page indices")
        response = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/page-languages",
            retry=True,
            json={"pages": {str(i): v for i, v in pages.items()}},
            headers={"Idempotency-Key": idempotency_key or f"sdk-language-{uuid.uuid4().hex}"},
        )
        return dict(response.json())

    def turn_pages(
        self, job_id: str, turns: dict[int, int], *, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        """Rerun after clockwise preview turns keyed by zero-based physical page index."""
        if any(type(i) is not int or i < 0 for i in turns):
            raise ValueError("expected zero-based page indices")
        key = idempotency_key or f"sdk-turns-{uuid.uuid4().hex}"
        response = self._request(
            "POST",
            f"/api/v1/jobs/{job_id}/page-turns",
            retry=True,
            json={"turns": {str(i): deg for i, deg in turns.items()}},
            headers={"Idempotency-Key": key},
        )
        return dict(response.json())

    def result(self, job_id: str, *, view: Literal["extracted", "reviewed"] = "extracted") -> dict[str, Any]:
        """Return the original machine result by default or the effective reviewed view."""
        if view not in {"extracted", "reviewed"}:
            raise ValueError("unknown result view")
        return dict(self._get(f"/api/v1/jobs/{job_id}/result", view=view if view == "reviewed" else None))

    def usage(self, job_id: str) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/jobs/{job_id}/usage"))

    def events(
        self, job_id: str, *, last_event_id: int | None = None, max_seconds: float = 60.0
    ) -> Iterator[Event]:
        headers = {**self._auth}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        url = f"{self._base}/api/v1/jobs/{job_id}/events"
        with self._http.stream(
            "GET", url, headers=headers, params={"max_seconds": max_seconds}, timeout=max_seconds + 10
        ) as r:
            if r.status_code >= 400:
                r.read()
                raise self._error(r)
            ev: dict[str, Any] = {}
            for line in r.iter_lines():
                if not line:
                    if "data" in ev:
                        yield Event(ev.get("id"), ev.get("event", "message"), json.loads(ev["data"]))
                        if ev.get("event") in ("end", "error"):
                            return
                    ev = {}
                    continue
                if line.startswith(":"):
                    continue
                name, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if name == "id":
                    ev["id"] = int(value)
                elif name in ("event", "data"):
                    ev[name] = value

    # ------------------------------------------------------------------ documents

    def inspect(self, document_id: str, *, revision: int | None = None) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/documents/{document_id}/inspect", revision=revision))

    def parse(
        self, document_id: str, *, options: dict[str, Any] | None = None, idempotency_key: str | None = None
    ) -> dict[str, Any]:
        key = idempotency_key or f"sdk-{uuid.uuid4().hex}"
        r = self._request(
            "POST",
            f"/api/v1/documents/{document_id}/parse",
            retry=True,
            headers={"Idempotency-Key": key},
            json={"options": options},
        )
        return dict(r.json())

    def verify(
        self, document_id: str, *, revision: int | None = None, fields: list[str] | None = None
    ) -> dict[str, Any]:
        return dict(
            self._post(
                f"/api/v1/documents/{document_id}/verify",
                {"revision": revision, "fields": fields},
                retry=True,
            )
        )

    def extract(
        self,
        document_id: str,
        schema: dict[str, Any],
        *,
        revision: int | None = None,
        page_index: int | None = None,
    ) -> dict[str, Any]:
        body = {
            "revision": revision,
            "schema": schema,
            **({"page_index": page_index} if page_index is not None else {}),
        }
        return dict(self._post(f"/api/v1/documents/{document_id}/extract", body, retry=True))

    def split(
        self,
        document_id: str,
        *,
        revision: int,
        revision_sha256: str,
        ranges: list[dict[str, Any]],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return dict(
            self._request(
                "POST",
                f"/api/v1/documents/{document_id}/split",
                retry=True,
                headers={"Idempotency-Key": idempotency_key or f"sdk-split-{uuid.uuid4().hex}"},
                json={"revision": revision, "revision_sha256": revision_sha256, "ranges": ranges},
            ).json()
        )

    def classify(
        self, document_id: str, *, revision: int | None = None, templates: list[str] | None = None
    ) -> dict[str, Any]:
        body = {"revision": revision, "templates": templates}
        return dict(self._post(f"/api/v1/documents/{document_id}/classify", body, retry=True))

    def evaluate(
        self,
        document_id: str,
        *,
        revision: int | None = None,
        ground_truth: dict[str, str | None] | None = None,
    ) -> dict[str, Any]:
        body = {"revision": revision, "ground_truth": ground_truth}
        return dict(self._post(f"/api/v1/documents/{document_id}/evaluate", body, retry=True))

    def compare(self, document_id: str, base: int, other: int) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/documents/{document_id}/compare", base=base, other=other))

    def field_evidence(self, document_id: str, field: str, *, revision: int | None = None) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/documents/{document_id}/fields/{field}/evidence", revision=revision))

    def graph(
        self, document_id: str, view: str = "logical", *, revision: int | None = None
    ) -> dict[str, Any]:
        return dict(self._get(f"/api/v1/documents/{document_id}/graph/views/{view}", revision=revision))

    def export(self, document_id: str, fmt: str, *, revision: int | None = None) -> bytes:
        meta = self._post(f"/api/v1/documents/{document_id}/exports", {"format": fmt, "revision": revision})
        return self._request("GET", meta["download_url"], retry=True).content

    def export_batch(
        self,
        job_ids: list[str],
        fmt: str = "json",
        *,
        require_latest: bool = False,
        review_snapshots: dict[str, str] | None = None,
        workbook_locale: Literal["zh-CN", "en"] | None = None,
        include_table_cells: bool = False,
        include_ocr_conflicts: bool = False,
    ) -> bytes:
        """Download pinned results, optionally adding a bilingual-choice Excel summary to the ZIP."""
        return self._request(
            "POST",
            "/api/v1/exports/batch",
            retry=False,
            json={
                "job_ids": job_ids,
                **({"review_snapshots": review_snapshots} if review_snapshots is not None else {}),
                **({"require_latest": True} if require_latest else {}),
                "format": fmt,
                **({"workbook_locale": workbook_locale} if workbook_locale else {}),
                **({"include_table_cells": True} if include_table_cells else {}),
                **({"include_ocr_conflicts": True} if include_ocr_conflicts else {}),
            },
        ).content
