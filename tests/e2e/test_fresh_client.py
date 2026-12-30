"""FR-32.5 clean-client flow: a new integrator with only an API key and the SDK discovers capabilities,
then submits, waits, extracts, grounds and exports, without touching server internals."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.exports.service import verify_zip
from omniocr.sdk import Client, PermissionDeniedError

pytestmark = pytest.mark.e2e


def test_fresh_client_parse_extract_ground_export(app) -> None:
    doc = generate(11)
    app.register(doc)  # fixture engine ground truth for the mock profile, as a test double for OCR
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as http:
        sdk = Client("http://testserver", app.a.api_key, http=http, backoff=0.0)
        caps = sdk.capabilities()
        allowed = {o["op"] for o in caps["operations"] if o["allowed"]}
        assert {"submit", "result", "extract", "verify", "export"} <= allowed
        assert "purchase_contract" in caps["schema_templates"] and "jsonl" in caps["export_formats"]

        job = sdk.submit(doc.pdf, filename="c.pdf", options={"schema": {"template": "purchase_contract"}})
        app.ctx.runner().run_until_idle()
        final = sdk.wait(job["job_id"], timeout=30, poll=0.1)
        assert final["status"] in ("succeeded", "partial")
        kinds = [e.kind for e in sdk.events(job["job_id"], max_seconds=5)]
        assert kinds and kinds[-1] == "end"

        res = sdk.result(job["job_id"])
        fields = {f["name"]: f for f in res["fields"]}
        truth = doc.ground_truth["fields"]
        assert fields["contract_no"]["raw"] == truth["contract_no"]
        assert all(f["disposition"] != "accepted" for f in res["fields"])

        doc_id = job["document_id"]
        ex = sdk.extract(doc_id, {"template": "purchase_contract"}, revision=res["revision"])
        assert {f["name"]: f["raw"] for f in ex["fields"]}["contract_no"] == truth["contract_no"]
        ground = sdk.verify(doc_id, fields=["contract_no"])
        assert ground["fields"][0]["status"] == "verified"
        ev = sdk.field_evidence(doc_id, "contract_no")
        assert ev["evidence"][0]["verified"] and ev["evidence"][0]["image"]["coordinate_space"]

        zipped = sdk.export(doc_id, "zip")
        manifest = verify_zip(zipped)
        assert manifest["revision"] == res["revision"]
        with zipfile.ZipFile(io.BytesIO(zipped)) as zf:
            assert json.loads(zf.read("document.json"))["document"]["revision"] == res["revision"]
        assert sdk.usage(job["job_id"])["tokens_reason"] == "NOT_METERED_PER_JOB"
        listed = list(sdk.jobs(page_size=1))
        assert [j["job_id"] for j in listed] == [job["job_id"]]

        other = Client("http://testserver", app.b.api_key, http=http, backoff=0.0)
        with pytest.raises(Exception) as ei:
            other.result(job["job_id"])
        assert ei.value.status == 404  # type: ignore[attr-defined]
        assert not isinstance(ei.value, PermissionDeniedError)


def test_llms_txt_lists_every_operation() -> None:
    import pathlib

    from omniocr.operations.service import OPERATIONS

    text = (pathlib.Path(__file__).parents[2] / "docs" / "llms.txt").read_text(encoding="utf-8")
    missing = [path for _, method, path, _ in OPERATIONS if f"{method} {path}" not in text]
    assert not missing


def test_quickstart_example_runs_against_the_api(app, tmp_path, monkeypatch) -> None:
    import importlib.util
    import pathlib

    import omniocr.sdk as sdk_mod

    doc = generate(12)
    app.register(doc)
    src = tmp_path / "c.pdf"
    src.write_bytes(doc.pdf)
    spec = importlib.util.spec_from_file_location(
        "quickstart", pathlib.Path(__file__).parents[2] / "examples" / "sdk_quickstart.py"
    )
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as http:
        real = sdk_mod.Client

        def bound(url, key, **kw):
            c = real(url, key, http=http, backoff=0.0)
            orig_wait = c.wait

            def wait(job_id, **kw2):
                app.ctx.runner().run_until_idle()
                return orig_wait(job_id, timeout=30, poll=0.1)

            c.wait = wait  # type: ignore[method-assign]
            return c

        monkeypatch.setattr(mod, "Client", bound)
        monkeypatch.setenv("OMNIOCR_URL", "http://testserver")
        monkeypatch.delenv("OMNIOCR_KEY_FILE", raising=False)
        monkeypatch.setenv("OMNIOCR_API_KEY", app.a.api_key)
        assert mod.main(str(src)) == 0
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as http:
        existing = src.with_suffix(".xlsx")
        existing.write_bytes(b"keep")
        key = tmp_path / "local key"
        key.write_text(app.a.api_key + "\n")
        monkeypatch.setenv("OMNIOCR_KEY_FILE", str(key))
        monkeypatch.delenv("OMNIOCR_API_KEY")
        other = tmp_path / "second contract.pdf"
        second = generate(13)
        app.register(second)
        other.write_bytes(second.pdf)
        assert mod.main(str(src), str(tmp_path / "missing.pdf"), str(other), serial=True) == 3
        assert existing.read_bytes() == b"keep"
        assert other.with_suffix(".xlsx").read_bytes()[:2] == b"PK"
        assert not (tmp_path / "missing.xlsx").exists()
    assert (tmp_path / "c.2.xlsx").read_bytes()[:2] == b"PK"
