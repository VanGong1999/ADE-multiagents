"""Vertical slices through the normal entry points: a real loopback HTTP server and the CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from omniocr.app_context import build_context
from omniocr.data_factory.synth import generate
from omniocr.exports.service import verify_zip
from omniocr.identity.service import IdentityService

pytestmark = pytest.mark.e2e

FIELDS = [
    {"name": "contract_no", "aliases": ["合同编号"], "type": "identifier", "critical": True},
    {"name": "amount", "aliases": ["金额"], "type": "amount", "critical": True},
    {"name": "date", "aliases": ["签订日期"], "type": "date"},
]


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("OMNIOCR_DSN", "DEEPSEEK"))}
    env["PYTHONUNBUFFERED"] = "1"
    return env


class Http:
    def __init__(self, base: str, key: str) -> None:
        self.base, self.key = base, key

    def call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        auth: bool = True,
    ) -> tuple[int, dict[str, str], bytes]:
        h = dict(headers or {})
        if auth:
            h["Authorization"] = f"Bearer {self.key}"
        req = urllib.request.Request(self.base + path, data=body, headers=h, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()

    def json(self, method: str, path: str, payload: dict | None = None, **kw) -> tuple[int, dict]:
        body = json.dumps(payload).encode() if payload is not None else None
        hdr = {"Content-Type": "application/json"} if payload is not None else {}
        status, _, data = self.call(method, path, body, hdr, **kw)
        return status, json.loads(data or b"{}")

    def submit(self, pdf: bytes, key: str, options: dict) -> tuple[int, dict]:
        boundary = uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="contract.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n".encode()
            + pdf
            + b"\r\n",
            f'--{boundary}\r\nContent-Disposition: form-data; name="options"\r\n\r\n'.encode()
            + json.dumps(options, ensure_ascii=False).encode()
            + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ]
        status, _, data = self.call(
            "POST",
            "/api/v1/jobs",
            b"".join(parts),
            {"Content-Type": f"multipart/form-data; boundary={boundary}", "Idempotency-Key": key},
        )
        return status, json.loads(data)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[tuple[Http, Http, Path]]:
    var = tmp_path / "var"
    ctx = build_context(var, profile="mock")
    ids = IdentityService(ctx.db)
    keys = []
    for name in ("tenant-a", "tenant-b"):
        admin = ids.authenticate(ids.bootstrap(name).api_key)
        op = ids.create_principal(admin, f"{name}-op", {"operator", "reviewer"})
        keys.append(ids.create_api_key(admin, op))
    fixture_dir = ctx.fixture_dir
    ctx.db.dispose()
    proc = subprocess.Popen(
        [sys.executable, "-m", "omniocr.cli.main", "serve", "--profile", "mock", "--var", str(var)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_env(),
        text=True,
    )
    try:
        assert proc.stdout is not None
        buf = ""
        deadline = time.monotonic() + 30
        while "}" not in buf and time.monotonic() < deadline:
            buf += proc.stdout.readline()
        base = json.loads(buf)["listening"]
        assert base.startswith("http://127.0.0.1:") and not base.endswith(":0")
        a, b = Http(base, keys[0]), Http(base, keys[1])
        while time.monotonic() < deadline:
            try:
                if a.json("GET", "/api/v1/health", auth=False)[0] == 200:
                    break
            except urllib.error.URLError:
                time.sleep(0.1)
        yield a, b, fixture_dir
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _wait_terminal(http: Http, job_id: str, seconds: float = 60) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _, body = http.json("GET", f"/api/v1/jobs/{job_id}")
        if body["status"] in ("succeeded", "partial", "failed", "cancelled"):
            return body
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} not terminal in {seconds}s")


def test_http_vertical_slice(server) -> None:
    a, b, fixture_dir = server
    doc = generate(2024, pages=2, injection=True)
    (fixture_dir / f"{doc.sha256}.json").write_text(json.dumps(doc.ground_truth, ensure_ascii=False), "utf-8")

    status, job = a.submit(doc.pdf, "e2e-1", {"fields": FIELDS})
    assert status == 202, job
    status, again = a.submit(doc.pdf, "e2e-1", {"fields": FIELDS})
    assert status == 200 and again["job_id"] == job["job_id"] and again["replayed"]

    _, tok = a.json("POST", f"/api/v1/jobs/{job['job_id']}/events/token")
    status, _, sse = a.call(
        "GET", f"/api/v1/jobs/{job['job_id']}/events?stream_token={tok['token']}&max_seconds=60", auth=False
    )
    text = sse.decode()
    assert status == 200 and "event: end" in text and "event: job.succeeded" in text

    summary = _wait_terminal(a, job["job_id"])
    assert summary["status"] == "succeeded" and all(n["status"] == "succeeded" for n in summary["nodes"])

    _, result = a.json("GET", f"/api/v1/jobs/{job['job_id']}/result")
    fields = {f["name"]: f for f in result["fields"]}
    assert fields["contract_no"]["raw"] == doc.ground_truth["fields"]["contract_no"]
    assert fields["contract_no"]["disposition"] == "needs_review"  # critical fields never auto-accept
    assert all(f["p_correct"] is None for f in result["fields"])
    assert any("INSTRUCTION_LIKE_TEXT" in r["reasons"] for r in result["verification"]["reviews"])

    _, page = a.json("GET", f"/api/v1/documents/{job['document_id']}/pages/0")
    status, headers, png = a.call("GET", f"/api/v1/artifacts/{page['image']['artifact_id']}")
    assert status == 200 and png.startswith(b"\x89PNG") and headers["x-content-type-options"] == "nosniff"

    status, exp = a.json(
        "POST",
        f"/api/v1/documents/{job['document_id']}/exports",
        {"format": "zip", "revision": result["revision"]},
    )
    assert status == 201
    status, _, blob = a.call("GET", exp["download_url"])
    manifest = verify_zip(blob)
    assert manifest["revision"] == result["revision"]
    assert manifest["revision_sha256"] == result["revision_sha256"]  # export and API agree on one revision

    _, reviews = a.json("GET", f"/api/v1/reviews?job_id={job['job_id']}")
    assert reviews["reviews"] and all(r["status"] == "open" for r in reviews["reviews"])

    for path in (
        f"/api/v1/jobs/{job['job_id']}",
        f"/api/v1/jobs/{job['job_id']}/result",
        f"/api/v1/documents/{job['document_id']}/pages/0",
        exp["download_url"],
    ):
        status, body = b.json("GET", path)
        assert status == 404 and body["code"] == "NOT_FOUND", path
    assert a.json("GET", "/api/v1/jobs", auth=False)[0] == 401


def _cli(*args: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, "-m", "omniocr.cli.main", *args],
        capture_output=True,
        text=True,
        env=_env(),
        timeout=300,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout) if proc.stdout.strip() else {"stderr": proc.stderr[-500:]}


@pytest.mark.parametrize("profile", ["mock", pytest.param("cpu", id="cpu-tesseract-offline_real")])
def test_cli_vertical_slice(tmp_path: Path, profile: str) -> None:
    if profile == "cpu" and shutil.which("tesseract") is None:
        pytest.skip("tesseract not installed")
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps(FIELDS, ensure_ascii=False), encoding="utf-8")
    code, ds = _cli("dataset", "generate", "--out", str(tmp_path / "ds"), "--count", "1", "--seed", "3000")
    assert code == 0 and ds["entries"] == 1
    pdf, gt = tmp_path / "ds" / "smoke-3000.pdf", tmp_path / "ds" / "smoke-3000.gt.json"
    code, out = _cli(
        "parse",
        str(pdf),
        "--profile",
        profile,
        "--var",
        str(tmp_path / "var"),
        "--out",
        str(tmp_path / "out"),
        "--fields",
        str(fields),
    )
    assert code == 0 and out["status"] == "succeeded", out
    assert out["scope"] == ("mock" if profile == "mock" else "offline_real")
    manifest = verify_zip((tmp_path / "out" / "export.zip").read_bytes())
    result = json.loads((tmp_path / "out" / "result.json").read_text(encoding="utf-8"))
    assert manifest["revision"] == result["document"]["revision"] == out["revision"]
    code, cer = _cli("eval", "cer", "--result", str(tmp_path / "out" / "result.json"), "--gt", str(gt))
    assert code == 0 and cer["sample_count"] == 1
    if profile == "mock":
        assert cer["micro_cer"] == 0.0
    else:
        assert cer["micro_cer"] is not None and cer["micro_cer"] >= 0.0  # measured, not asserted to a target
