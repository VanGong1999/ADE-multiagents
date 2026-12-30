"""SDK retry and error semantics against a scripted transport (no server)."""

from __future__ import annotations

import httpx
import pytest

from omniocr.sdk import Client, NotFoundError, NotReadyError, ValidationError


def _client(handler, retries=2):
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")
    return Client("http://t", "k", retries=retries, backoff=0.0, http=http)


def _err(status, code, retryable=False):
    return httpx.Response(
        status,
        json={"code": code, "message": code, "request_id": "r", "retryable": retryable, "details": {}},
        headers={"X-Request-ID": "r"},
    )


def test_submit_retries_with_the_same_idempotency_key() -> None:
    keys = []

    def handler(req: httpx.Request) -> httpx.Response:
        keys.append(req.headers["Idempotency-Key"])
        if len(keys) < 3:
            return _err(503, "UNAVAILABLE", True)
        return httpx.Response(202, json={"job_id": "job_1", "document_id": "doc_1", "replayed": False})

    out = _client(handler).submit(b"%PDF-1.4", filename="a.pdf")
    assert out["job_id"] == "job_1" and len(keys) == 3 and len(set(keys)) == 1
    assert keys[0].startswith("sdk-")


def test_non_idempotent_post_is_not_retried() -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        return _err(503, "UNAVAILABLE", True)

    c = _client(handler)
    with pytest.raises(Exception) as ei:
        c._post("/api/v1/documents/d/exports", {"format": "json"})
    assert calls == ["/api/v1/documents/d/exports"] and ei.value.status == 503  # type: ignore[attr-defined]


def test_retries_are_bounded_and_errors_typed() -> None:
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        if req.url.path.endswith("/result"):
            return _err(409, "RESULT_NOT_READY", True)
        if req.url.path.endswith("/missing"):
            return _err(404, "NOT_FOUND")
        if req.url.path.endswith("/bad"):
            return _err(422, "VALIDATION_ERROR")
        return _err(502, "BAD_GATEWAY", True)

    c = _client(handler, retries=2)
    with pytest.raises(NotReadyError):
        c.result("j")
    with pytest.raises(NotFoundError) as nf:
        c._get("/api/v1/missing")
    assert nf.value.request_id == "r" and nf.value.code == "NOT_FOUND"
    with pytest.raises(ValidationError):
        c._get("/api/v1/bad")
    calls.clear()
    with pytest.raises(Exception) as ei:
        c.job("j")
    assert len(calls) == 3 and ei.value.code == "BAD_GATEWAY"  # type: ignore[attr-defined]
    with pytest.raises(ValueError):
        Client("http://t", "k", retries=99)


def test_rerun_reuses_request_key_on_delivery_uncertainty() -> None:
    keys = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST" and req.url.path == "/api/v1/jobs/job_1/rerun"
        keys.append(req.headers["Idempotency-Key"])
        if len(keys) == 1:
            raise httpx.ReadTimeout("reply lost")
        return httpx.Response(200, json={"job_id": "job_2", "rerun_of": "job_1", "replayed": True})

    out = _client(handler).rerun("job_1", idempotency_key="batch-42-item-1")
    assert out["job_id"] == "job_2" and out["replayed"]
    assert keys == ["batch-42-item-1"] * 2


def test_path_upload_streams_from_one_handle_across_retries(tmp_path, monkeypatch):
    path = tmp_path / "batch.pdf"
    payload = b"%PDF-" + b"X" * 200_000
    path.write_bytes(payload)
    attempts = []

    def handler(req):
        assert b'filename="batch.pdf"' in req.content
        assert req.content.count(payload) == 1
        attempts.append(req.headers["Idempotency-Key"])
        if len(attempts) == 1:
            path.unlink()
            path.write_bytes(b"replacement")
            return _err(503, "BUSY")
        return httpx.Response(202, json={"job_id": "ok"})

    monkeypatch.setattr(type(path), "read_bytes", lambda _: pytest.fail("whole-file upload"))
    with _client(handler) as client:
        assert client.submit(path)["job_id"] == "ok"
    assert len(attempts) == 2 and len(set(attempts)) == 1


def test_one_pass_upload_replays_the_same_bytes_without_closing_input():
    import io

    class Pipe(io.BytesIO):
        def seekable(self):
            return False

        def seek(self, *args):
            raise io.UnsupportedOperation()

    source = Pipe(b"%PDF-once")
    calls = []

    def handler(req):
        calls.append(req.content.count(b"%PDF-once"))
        if len(calls) == 1:
            raise httpx.ReadTimeout("reply lost")
        return httpx.Response(202, json={"job_id": "ok"})

    with _client(handler) as client:
        assert client.submit(source, filename="once.pdf")["job_id"] == "ok"
    assert calls == [1, 1] and not source.closed
