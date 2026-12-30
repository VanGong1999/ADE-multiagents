"""Batch entry points use stable per-position keys, scoped groups, and separate results."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.cli.main import main
from omniocr.data_factory.invoice import generate_invoice
from omniocr.sdk import Client

pytestmark = pytest.mark.integration


def test_cli_batch_keeps_duplicate_filenames_and_reports_partial_input_failure(tmp_path, capsys):
    sources = []
    for i in (1, 2):
        source = tmp_path / str(i) / "bill.pdf"
        source.parent.mkdir()
        fixture = generate_invoice(220 + i)
        source.write_bytes(fixture.pdf)
        source.with_suffix(".gt.json").write_text(json.dumps(fixture.ground_truth))
        sources.append(str(source))
    key = "bills-resume-2026-01"
    code = main(
        [
            "parse",
            sources[0],
            str(tmp_path / "missing.pdf"),
            sources[1],
            "--var",
            str(tmp_path / "var"),
            "--out",
            str(tmp_path / "out"),
            "--profile",
            "mock",
            "--batch-key",
            key,
            "--template",
            "vat_invoice",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 2 and result["batch_key"] == key and result["batch_id"].startswith("batch_")
    a, b, c = result["files"]
    assert a["status"] == c["status"] == "succeeded"
    assert b["error"] == "FILE_READ_ERROR"
    assert a["job_id"] != c["job_id"]
    for entry in (a, c):
        folder = tmp_path / "out" / entry["job_id"]
        assert (folder / "export.zip").is_file()
        assert (folder / "result.json").is_file()


def test_sdk_can_resume_a_partially_valid_batch_without_duplicating_jobs(tmp_path, app: App):
    file = tmp_path / "bill.pdf"
    file.write_bytes(generate_invoice(114).pdf)
    missing = tmp_path / "later.pdf"
    with TestClient(create_app(app.ctx)) as http:
        sdk = Client(str(http.base_url), app.a.api_key, http=http)
        initial = sdk.submit_batch([file, missing])
        assert initial["files"][1]["error"] == "FILE_READ_ERROR"
        missing.write_bytes(generate_invoice(115).pdf)
        resumed = sdk.submit_batch([file, missing], batch_key=initial["batch_key"])
        assert resumed["batch_id"] == initial["batch_id"]
        assert [entry["replayed"] for entry in resumed["files"]] == [True, False]
        assert len(list(sdk.jobs(batch_id=initial["batch_id"]))) == 2
        changed = sdk.submit_batch([missing, file], batch_key=initial["batch_key"])
        assert [row["status"] for row in changed["files"]] == ["failed", "failed"]


def test_sdk_stops_after_unknown_submission(tmp_path):
    def timeout(request):
        raise httpx.ReadTimeout("test", request=request)

    file = tmp_path / "one.pdf"
    file.write_bytes(b"one")
    with Client(
        "http://local.invalid", "test", retries=0, http=httpx.Client(transport=httpx.MockTransport(timeout))
    ) as sdk:
        result = sdk.submit_batch([file, file])
        assert [row["status"] for row in result["files"]] == ["unknown", "deferred"]
        with pytest.raises(ValueError):
            sdk.submit_batch([file] * 21)


def test_batch_preflight_avoids_devices_and_invalid_later_inputs(tmp_path):
    calls = []

    def receive(request):
        calls.append(request)
        return httpx.Response(202, json={"job_id": "job_1", "batch_id": "batch_1"})

    file = tmp_path / "bill.pdf"
    file.write_bytes(b"one")
    with Client(
        "http://local.invalid", "test", http=httpx.Client(transport=httpx.MockTransport(receive))
    ) as sdk:
        with pytest.raises(TypeError):
            sdk.submit_batch([file, None])
        with pytest.raises(ValueError):
            sdk.submit_batch([file], options={"nested": [float("nan")]})
        assert not calls
        result = sdk.submit_batch(["/dev/null", file])
        assert result["files"][0]["error"] == "FILE_READ_ERROR"
        assert result["files"][1]["status"] == "submitted"
        assert len(calls) == 1


@pytest.mark.parametrize(
    "outcome", ["succeeded", "failed", "cancelled", "partial", "timeout", "wrong_job", "offline"]
)
def test_serial_batch_waits_before_next_upload_and_preserves_receipts(tmp_path, outcome):
    file = tmp_path / "bill.pdf"
    file.write_bytes(b"one")
    requests = []

    def handle(request):
        requests.append(request.method)
        if request.method == "POST":
            number = requests.count("POST")
            return httpx.Response(202, json={"job_id": f"job_{number}", "batch_id": "batch_1"})
        assert request.url.path == "/api/v1/jobs/job_1"
        if outcome == "offline":
            raise httpx.ConnectError("test")
        return httpx.Response(
            200,
            json={
                "job_id": "job_2" if outcome == "wrong_job" else "job_1",
                "status": {"timeout": "running", "wrong_job": "succeeded"}.get(outcome, outcome),
            },
        )

    with Client(
        "http://local.invalid", "test", retries=0, http=httpx.Client(transport=httpx.MockTransport(handle))
    ) as sdk:
        for limit in (-1, 0, True, float("nan"), float("inf")):
            with pytest.raises(ValueError):
                sdk.submit_batch([file, file], serial_timeout=limit)
        assert not requests
        events = []
        result = sdk.submit_batch(
            [file, file],
            serial_timeout=0.005,
            on_submitted=lambda index, job: events.append((index, job, requests.copy())),
        )
        assert events[0] == (0, "job_1", ["POST"])
        assert len(events) == requests.count("POST")
    first, second = result["files"]
    assert first["status"] == "submitted" and first["job_id"] == "job_1"
    if outcome in ("timeout", "wrong_job", "offline"):
        assert second["status"] == "deferred"
        assert first["wait_error"] == ("WAIT_TIMEOUT" if outcome == "timeout" else "STATUS_UNCONFIRMED")
        assert requests.count("POST") == 1
    else:
        assert requests == ["POST", "GET", "POST"]
        assert second["status"] == "submitted"
        assert first["job_status"] == outcome
