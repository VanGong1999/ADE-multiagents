"""Exercise two server-owned user models over an isolated loopback service."""

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from tests.conftest import _make_app
from tests.integration.test_fr02_inputs import _result
from tests.integration.test_scoped_glm import document

from omniocr.api.app import create_app
from omniocr.app_context import build_context
from omniocr.domain.first_read import first_read_coverage
from omniocr.engines.custom import LocalModel, read_models

pytestmark = pytest.mark.integration


def test_custom_engine_registration(tmp_path, monkeypatch):
    for var in ("OMNIOCR_CUSTOM_ENGINES", "OMNIOCR_PADDLE_DIR", "OMNIOCR_MINERU4_DIR"):
        monkeypatch.delenv(var, raising=False)
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            model = body["model"]
            image, prompt = body["messages"][0]["content"]
            png = base64.b64decode(image["image_url"]["url"].split(",")[1])
            calls.append((self.path, model, prompt["text"], png[:8], self.headers.get("Authorization")))
            response = json.dumps(
                {
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": "Reference A-123\nTotal 150.00"},
                        }
                    ],
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(response)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    monkeypatch.setenv("OMNIOCR_OCR_TEST", "demo-value")
    settings = [
        dict(
            alias=preset,
            name="Local " + preset,
            model="fixture/" + preset,
            port=server.server_port,
            preset=preset,
            token_env="OMNIOCR_OCR_TEST",
        )
        for preset in ("glm", "paddle", "hunyuan", "custom")
    ]
    settings.append(dict(settings[2], alias="second", model="fixture/second", name="Second Hunyuan"))
    config = tmp_path / "ocr-models.json"
    config.write_text(json.dumps({"models": settings}))
    ctx = build_context(tmp_path, profile="cpu")
    try:
        app = _make_app(ctx)
        with TestClient(create_app(ctx)) as client:
            h = {"Authorization": "Bearer " + app.a.api_key}
            engines = client.get("/api/v1/engines", headers=h)
            assert not calls and "demo-value" not in engines.text and "OMNIOCR_OCR_TEST" not in engines.text
            custom = [e for e in engines.json()["engines"] if e["kind"] == "local_http"]
            assert len(custom) == 5 and all(
                e["dispatchable"] and e["provider_loaded"] and not e["default"] for e in custom
            )
            ids = [m.engine_id for m in read_models(config)]
            assert set(ids) == {e["id"] for e in custom}
            from tests.integration.test_review_handoff import _principal

            _, viewer = _principal(app, "summary-only", {"viewer"})
            for i, selected in enumerate((ids[:2], ids[2:3])):
                job = app.submit(
                    document(tmp_path / f"{i}.pdf"),
                    f"custom-{i}",
                    options={
                        "engines": selected,
                        "mode": "audit",
                        "repair": "off",
                        "fields": [],
                    },
                )
                ctx.runner().run_until_idle()
                rec = _result(app, job.job_id, "recognize")
                assert set(rec["engines"]["0"]) == set(selected)
                assert first_read_coverage(rec["engines"], 2)["dual_ocr_pages"] == (2 if not i else 0)
                for key, visible in [(app.a.api_key, True), (viewer, False)]:
                    trace = client.get(
                        f"/api/v1/jobs/{job.job_id}/trace", headers={"Authorization": f"Bearer {key}"}
                    )
                    assert trace.status_code == 200
                    assert not any(
                        secret in trace.text
                        for secret in ("demo-value", "OMNIOCR_OCR_TEST", "Reference A-123", "fixture/glm")
                    )
                    node = next(n for n in trace.json()["nodes"] if n["node_id"] == "recognize")
                    assert len(node["page_routes"]) == 2
                    assert all(
                        set(r["selected"]) == (set(selected) if visible else set())
                        for r in node["page_routes"]
                    )
                    if not visible:
                        assert not node["recognition_sources"]
                        assert not any(eid in trace.text for eid in selected)
                        continue
                    sources = node["recognition_sources"]
                    assert len(sources) == 2 * len(selected)
                    assert {(r["page_index"], r["engine"]) for r in sources} == {
                        (page, eid) for page in (0, 1) for eid in selected
                    }
                    assert all(r["status"] == "ok" and r["observations"] > 0 for r in sources)
                r = client.get(f"/api/v1/jobs/{job.job_id}/result", headers=h)
                assert r.status_code == 200, r.text[:250]
                assert "Reference A-123" in r.json()["document"]["text"]
                assert all(
                    not a["polygon"]
                    for pg in r.json()["document"]["pages"]
                    for a in pg["atoms"]
                    if a["kind"] == "line"
                )
            assert len(calls) == 6
            url = f"/api/v1/jobs/{job.job_id}"
            meta = client.get(url + "/result?projection=local_ocr", headers=h).json()
            assert set(ids[:2]) <= {item["id"] for item in meta["local_ocr"]["targets"]}
            result = client.post(
                url + "/local-ocr", json={"engine": ids[3]}, headers={**h, "Idempotency-Key": "reread"}
            )
            assert result.status_code == 202, result.text[:200]
            ctx.runner().run_until_idle()
            new = result.json()["job_id"]
            assert new != job.job_id
            assert set(_result(app, new, "recognize")["engines"]["0"]) == {ids[3]}
            assert len(calls) == 8 and calls[-1][1] == "fixture/custom"
            assert {c[2] for c in calls} == {item.instruction for item in read_models(config)}
            assert all(
                c[0] == "/v1/chat/completions"
                and c[3] == b"\x89PNG\r\n\x1a\n"
                and c[4] == "Bearer demo-value"
                for c in calls
            )

            def compare_to_original(job_id):
                latest = client.get(f"/api/v1/jobs/{job_id}/result", headers=h).json()
                response = client.get(
                    f"/api/v1/documents/{job.document_id}/compare",
                    params={"base": r.json()["revision"], "other": latest["revision"]},
                    headers=h,
                )
                assert response.status_code == 200, response.text[:200]
                return response.json()["readings"]["crosscheck"]

            assert compare_to_original(new)["counts"] == {"unverified": 2}
            for index, expected in [(4, "same_engine"), (0, "same")]:
                response = client.post(
                    f"/api/v1/jobs/{new}/local-ocr",
                    json={"engine": ids[index]},
                    headers={**h, "Idempotency-Key": f"family-{index}"},
                )
                assert response.status_code == 202, response.text[:200]
                new = response.json()["job_id"]
                ctx.runner().run_until_idle()
                check = compare_to_original(new)
                assert check["counts"] == {expected: 2}, check["pages"][0]
                if index == 4:
                    assert all(p["source_issue"] == "shared_family" for p in check["pages"])
    finally:
        server.shutdown()
        server.server_close()
        th.join(3)
        ctx.db.dispose()


def test_registration_is_pinned_and_rejects_unsafe_input(tmp_path):
    cfg = dict(alias="my_ocr", name="My OCR", model="local-ocr", port=19401)
    spec = LocalModel.model_validate(cfg)
    assert spec.engine_id != LocalModel.model_validate({**cfg, "version": "2"}).engine_id
    path = tmp_path / "ocr-models.json"
    for rows in (
        [cfg, cfg],
        [{**cfg, "url": "https://example.com"}],
        [{**cfg, "token_env": "PATH"}],
        [{**cfg, "port": 1}],
        [{**cfg, "alias": "E04"}],
    ):
        path.write_text(json.dumps({"models": rows}))
        with pytest.raises(ValueError, match="Invalid local OCR"):
            read_models(path)


def test_cli_merge_disable_without_exposing_credentials(tmp_path, monkeypatch, capsys):
    from omniocr.cli.main import main

    monkeypatch.delenv("OMNIOCR_CUSTOM_ENGINES", raising=False)
    path = tmp_path / "incoming.json"

    def run(*args):
        return main(["models", *args, "--var", str(tmp_path)])

    def write(alias, port):
        path.write_text(
            json.dumps(
                {
                    "models": [
                        dict(
                            alias=alias,
                            preset="paddle",
                            port=port,
                            name="Test OCR",
                            model="paddle",
                            token_env="OMNIOCR_OCR_PRIVATE",
                        )
                    ]
                }
            )
        )

    write("one", 19090)
    assert run("import", str(path)) == 0
    write("two", 19090)
    assert run("import", str(path)) == 2
    assert len(read_models(tmp_path / "ocr-models.json")) == 1
    write("two", 19091)
    assert run("import", str(path)) == 0
    write("two", 19092)
    assert run("import", str(path)) == 2
    config = tmp_path / "ocr-models.json"
    assert read_models(config)[1].port == 19091
    assert run("import", str(path), "--replace") == 0
    assert read_models(config)[1].port == 19092
    assert run("disable", "two") == 0
    assert len(read_models(config)) == 1
    assert run("enable", "two") == 0
    assert run("list") == 0
    assert len(read_models(config)) == 2
    assert "OMNIOCR_OCR_PRIVATE" not in capsys.readouterr().out


def test_missing_token_disables_model(monkeypatch):
    from omniocr.engines.custom import LocalChatOCR

    key = "OMNIOCR_OCR_TEST"
    monkeypatch.delenv(key, raising=False)
    provider = LocalChatOCR(LocalModel(alias="local", name="Local", model="model", port=19090, token_env=key))
    assert not provider.entry().dispatchable
    monkeypatch.setenv(key, "bad\r\nvalue")
    assert not provider.entry().dispatchable
    monkeypatch.setenv(key, "valid")
    assert provider.entry().dispatchable


@pytest.mark.parametrize("failure", [True, False])
def test_no_reading_keeps_physical_pages_in_batch_and_authorized_trace(tmp_path, monkeypatch, failure):
    from tests.integration.test_review_handoff import _principal

    from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult
    from omniocr.engines.custom import LocalChatOCR

    for var in ("OMNIOCR_CUSTOM_ENGINES", "OMNIOCR_PADDLE_DIR", "OMNIOCR_MINERU4_DIR"):
        monkeypatch.delenv(var, raising=False)
    spec = LocalModel(alias="sample", name="Sample", model="fixture/empty", port=18677, preset="glm")
    (tmp_path / "ocr-models.json").write_text(json.dumps({"models": [spec.model_dump()]}))

    def read(self, page, timeout_s):
        if failure:
            raise EngineError(EngineErrorCode.MALFORMED, "private failure detail")
        return EngineResult(
            self.engine_id,
            self.version(),
            [],
            b"{}",
            "application/json",
            "offline_real",
            lineage=self.spec.lineage,
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(LocalChatOCR, "recognize", read)
    ctx = build_context(tmp_path, profile="cpu")
    try:
        app = _make_app(ctx)
        job = app.submit(
            document(tmp_path / "two.pdf"),
            "no-read",
            options={"engines": [spec.engine_id], "native_text": "off", "fields": [], "repair": "off"},
        )
        ctx.runner().run_until_idle()
        _, viewer = _principal(app, "read-only", {"viewer"})
        with TestClient(create_app(ctx)) as client:
            for key, visible in [(app.a.api_key, True), (viewer, False)]:
                headers = {"Authorization": f"Bearer {key}"}
                listing = client.get(
                    "/api/v1/jobs",
                    headers=headers,
                    params={"job_id": job.job_id, "include_steps": True, "include_progress": True},
                )
                trace = client.get(f"/api/v1/jobs/{job.job_id}/trace", headers=headers)
                assert listing.status_code == trace.status_code == 200
                assert "private failure detail" not in listing.text + trace.text
                row = listing.json()["jobs"][0]
                node = next(n for n in trace.json()["nodes"] if n["node_id"] == "recognize")
                if not visible:
                    assert "first_read" not in row["progress"] and "first_read_pages" not in node
                    continue
                if failure:
                    assert row["status"] == "failed" and node["error_code"] == "ALL_ENGINES_REJECTED"
                assert row["progress"]["first_read"] == {
                    "pages": 2,
                    **({"failure_pages": {"invalid": 2}} if failure else {}),
                    "dual_ocr_pages": 0,
                    "engine_pages": {},
                    "issues": {
                        "affected": 2,
                        "failed": 2 if failure else 0,
                        "empty": 0 if failure else 2,
                        "unread": 2,
                    },
                }
                pages = node["first_read_pages"]
                assert [p["page_index"] for p in pages] == [0, 1]
                if failure:
                    assert all(p["failure_reasons"] == {spec.engine_id: "invalid"} for p in pages)
                assert all(p["failed" if failure else "empty"] == [spec.engine_id] for p in pages)
                assert not any(p["dual"] or p["readings"] for p in pages)
    finally:
        ctx.db.dispose()


def test_partial_custom_ocr_explains_failures_without_exposing_service_details(tmp_path, monkeypatch):
    import io
    import zipfile

    import openpyxl
    from tests.integration.test_review_handoff import _principal

    from omniocr.engines.base import EngineError, EngineErrorCode, EngineResult, RawObservation
    from omniocr.engines.custom import LocalChatOCR

    for var in ("OMNIOCR_CUSTOM_ENGINES", "OMNIOCR_PADDLE_DIR", "OMNIOCR_MINERU4_DIR"):
        monkeypatch.delenv(var, raising=False)
    a, b = [
        LocalModel(alias=name, name=name, model="fixture/" + name, port=18677, preset=name)
        for name in ("glm", "paddle")
    ]
    (tmp_path / "ocr-models.json").write_text(json.dumps({"models": [m.model_dump() for m in (a, b)]}))

    def read(self, page, timeout_s):
        if self.engine_id == a.engine_id:
            raise EngineError(
                EngineErrorCode.MEMORY_LIMIT if page.page_index == 0 else EngineErrorCode.MALFORMED,
                "private backend response",
            )
        return EngineResult(
            self.engine_id,
            self.version(),
            [RawObservation("line", "Observed text", None)],
            b"{}",
            "application/json",
            "offline_real",
            lineage=self.spec.lineage,
            input_variant=page.input_variant,
        )

    monkeypatch.setattr(LocalChatOCR, "recognize", read)
    ctx = build_context(tmp_path, profile="cpu")
    try:
        app = _make_app(ctx)
        job = app.submit(
            document(tmp_path / "two.pdf"),
            "partial",
            options={
                "engines": [a.engine_id, b.engine_id],
                "mode": "audit",
                "native_text": "off",
                "repair": "off",
                "fields": [],
            },
        )
        ctx.runner().run_until_idle()
        _, viewer = _principal(app, "restricted", {"viewer"})
        with TestClient(create_app(ctx)) as client:
            for key, visible in [(viewer, False), (app.a.api_key, True)]:
                headers = {"Authorization": f"Bearer {key}"}
                listing = client.get(
                    "/api/v1/jobs", headers=headers, params={"job_id": job.job_id, "include_steps": True}
                )
                trace = client.get(f"/api/v1/jobs/{job.job_id}/trace", headers=headers)
                assert listing.status_code == trace.status_code == 200
                assert "private backend response" not in listing.text + trace.text
                if not visible:
                    assert "failure_pages" not in listing.text and "failure_reasons" not in trace.text
                    continue
                report = listing.json()["jobs"][0]["progress"]["first_read"]
                assert report["engine_pages"] == {b.engine_id: 2} and report["dual_ocr_pages"] == 0
                assert report["failure_pages"] == {"memory": 1, "invalid": 1}
                node = next(n for n in trace.json()["nodes"] if n["node_id"] == "recognize")
                assert [r["failure_reasons"] for r in node["first_read_pages"]] == [
                    {a.engine_id: "memory"},
                    {a.engine_id: "invalid"},
                ]
                for locale, title, hint in [
                    ("zh-CN", "首读失败原因", "释放内存"),
                    ("en", "First pass failures", "Free memory"),
                ]:
                    response = client.post(
                        "/api/v1/exports/batch",
                        headers=headers,
                        json={"format": "json", "job_ids": [job.job_id], "workbook_locale": locale},
                    )
                    assert response.status_code == 200
                    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
                        book = openpyxl.load_workbook(io.BytesIO(z.read("summary.xlsx")))
                    rows = list(book[title].values)[1:]
                    assert [(r[4], r[5], r[8], r[9]) for r in rows] == [
                        (str(i), a.engine_id, b.engine_id, job.job_id) for i in (1, 2)
                    ]
                    assert hint in rows[0][7] and "private backend response" not in str(rows)
    finally:
        ctx.db.dispose()
