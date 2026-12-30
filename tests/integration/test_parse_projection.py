"""FR-32.1 / FR-14.6: parse projection page manifest, actual coverage, ACL across projections,
bidirectional evidence lookup."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import time

import pypdfium2 as pdfium
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from omniocr.api.app import create_app
from omniocr.api.evidence import field_evidence, locate
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import TenantScope
from omniocr.exports.projection import ParseProjection, project, redact
from omniocr.grounding.visual_elements import region_atom
from omniocr.identity.service import IdentityService
from omniocr.intake.sandbox import SandboxError
from omniocr.storage.models import Job, RevisionRow

pytestmark = pytest.mark.integration


@pytest.fixture
def client(app):  # type: ignore[no-untyped-def]
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        yield c


def _viewer_key(app) -> str:  # type: ignore[no-untyped-def]
    ids = IdentityService(app.ctx.db)
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    return ids.create_api_key(admin, ids.create_principal(admin, "viewer", {"viewer"}))


def _img(doc, i: int) -> Image.Image:  # type: ignore[no-untyped-def]
    pdf = pdfium.PdfDocument(doc.pdf)
    try:
        return pdf[i].render(scale=150 / 72).to_pil().convert("RGB")
    finally:
        pdf.close()


@pytest.fixture
def four_pages(app, monkeypatch):  # type: ignore[no-untyped-def]
    """4 physical pages: 0 content, 1 blank, 2 render failure, 3 content."""
    import omniocr.pipeline.runner as runner_mod

    doc = generate(41, pages=3)
    frames = [_img(doc, 0), Image.new("RGB", _img(doc, 0).size, "white"), _img(doc, 1), _img(doc, 2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="TIFF", save_all=True, append_images=frames[1:])
    data = buf.getvalue()
    gt = dict(doc.ground_truth)
    g = doc.ground_truth["pages"]
    gt["pages"] = [{**pg, "page_index": i} for i, pg in enumerate([g[0], {**g[0], "lines": []}, g[1], g[2]])]
    (app.ctx.fixture_dir / f"{hashlib.sha256(data).hexdigest()}.json").write_text(
        json.dumps(gt, ensure_ascii=False), encoding="utf-8"
    )
    real = runner_mod.run_worker

    def failing(args, limits=None):  # type: ignore[no-untyped-def]
        if args[0] == "render" and args[3] == "2":
            raise SandboxError("RENDER_FAILED", "simulated permanent page failure")
        return real(args, limits)

    monkeypatch.setattr(runner_mod, "run_worker", failing)
    res = app.ctx.intake.submit(app.a.scope, "four.tiff", io.BytesIO(data), "four", {"fields": []})
    for _ in range(5):
        app.ctx.runner().run_until_idle()
        with app.ctx.db.tenant_session(app.a.scope) as s:
            job = s.execute(select(Job).where(Job.id == res.job_id)).scalar_one()
            if job.status in {"succeeded", "partial", "failed"}:
                break
        time.sleep(0.2)
    assert job.status == "partial"
    return job


def _post(app, client, doc_id: str, body: dict, key=None):  # type: ignore[no-untyped-def]
    return client.post(
        f"/api/v1/documents/{doc_id}/projections",
        json=body,
        headers={"Authorization": f"Bearer {key or app.a.api_key}"},
    )


def test_four_page_manifest_keeps_physical_indices(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    r = _post(app, client, four_pages.document_id, {})
    assert r.status_code == 200, r.text
    m = r.json()["manifest"]
    assert m["document_page_count"] == 4 and m["selection"] == "all_pages"
    assert m["requested_pages"] == [0, 1, 2, 3]
    assert m["processed_pages"] == [0, 1, 3]
    assert m["blank_pages"] == [1]
    assert m["failed_pages"] == [{"index": 2, "page_number": 3, "reason": "RENDER_FAILED"}]
    assert m["skipped_pages"] == []
    assert m["source_revision"] == 1 and m["projection_version"] == "1.0"
    pages = r.json()["pages"]
    assert [p["page_index"] for p in pages] == [0, 1, 3] and [p["page_number"] for p in pages] == [1, 2, 4]
    assert pages[1]["text"] == "" and pages[1]["content_class"] == "blank"


def test_selection_out_of_range_and_failed_are_distinct(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    m = _post(app, client, four_pages.document_id, {"page_indices": [3, 2, 9]}).json()["manifest"]
    assert m["selection"] == "explicit" and m["requested_pages"] == [3, 2, 9]
    assert m["processed_pages"] == [3]
    assert m["failed_pages"][0]["index"] == 2
    assert m["skipped_pages"] == [{"index": 9, "reason": "out_of_range"}]


def test_coverage_reports_actual_not_requested_granularity(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    body = _post(app, client, four_pages.document_id, {"grounding_granularity": "word"}).json()
    cov = body["manifest"]["localization_coverage"]
    assert cov["requested_granularity"] == "word"
    p0 = cov["by_page"]["0"]
    assert p0["granularity"] == "line"  # fixture engine has line boxes only
    assert any(
        w.startswith("granularity_unavailable:page=0:requested=word:actual=line")
        for w in body["manifest"]["warnings"]
    )
    assert p0["localized_fraction"] == 1.0
    assert cov["by_page"]["1"]["localized_fraction"] is None  # blank page: no denominator, not 0 or 1


def test_unknown_projection_option_rejected(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    assert _post(app, client, four_pages.document_id, {"include_everything": True}).status_code == 422
    assert _post(app, client, four_pages.document_id, {"page_indices": [1, 1]}).status_code == 422


def _with_signature(bundle: dict, secret: str = "SIGNER-SECRET-ZHANG") -> dict:  # type: ignore[type-arg]
    b = copy.deepcopy(bundle)
    doc = b["document"]
    s = len(doc["text"])
    doc["text"] += secret + "\n"
    sig = region_atom(0, "p0-sig", "signature", (10, 10, 200, 60), text=secret).model_dump(mode="json")
    sig["text_span"] = [s, s + len(secret)]
    doc["pages"][0]["atoms"].append(sig)
    doc["candidates"].append(
        {
            **doc["candidates"][0],
            "candidate_id": "cand_sig",
            "text": secret,
            "polygon": [[12, 12], [190, 12], [190, 58], [12, 58]],
        }
    )
    b["fields"].append(
        {
            "name": "signer",
            "raw": secret,
            "review": {"source_raw": secret},
            "provenance": {"input": secret},
            "alternatives": [{"value": secret}],
            "derivation": {"computed": secret},
            "normalized": secret,
            "p_correct": None,
            "disposition": "needs_review",
            "reasons": [],
            "evidence": [{"atom_id": "p0-sig", "page_index": 0}],
        }
    )
    return b


def test_hidden_block_unreachable_from_any_projection(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        bundle = s.execute(select(RevisionRow)).scalars().one().ir
    b = _with_signature(bundle)
    b["verification"]["reviews"].append(
        {
            "target": "page:0",
            "atom_id": "p0-sig",
            "source_atoms": ["p0-sig"],
            "reasons": ["OCR_SOURCE_CONFLICT"],
        }
    )
    b["fields"].append(
        {
            "name": "visible_field",
            "evidence": [],
            "alternatives": [{"value": "SIGNER-SECRET", "atom_id": "p0-sig"}],
        }
    )
    hidden = frozenset({"signature", "stamp"})
    for proj in [
        ParseProjection(),
        ParseProjection(block_kinds=["signature"]),
        ParseProjection(grounding_granularity="block", table_format="markdown"),
        ParseProjection(include_structure=False),
        ParseProjection(page_indices=[0]),
    ]:
        out = json.dumps(project(b, proj, 4, hidden), ensure_ascii=False)
        assert "SIGNER-SECRET" not in out and "p0-sig" not in out and "cand_sig" not in out
    red, warn = redact(b, hidden)
    assert "p0-sig" not in json.dumps(red["verification"]["reviews"])
    dumped = json.dumps(red, ensure_ascii=False)
    assert "SIGNER-SECRET" not in dumped and "blocks_hidden_by_acl" in warn
    signer = next(f for f in red["fields"] if f["name"] == "signer")
    assert signer["raw"] is None and "REDACTED_BY_ACL" in signer["reasons"]
    # remaining spans still index the (masked) text stream correctly
    for a in red["document"]["pages"][0]["atoms"]:
        if a.get("text_span"):
            assert red["document"]["text"][a["text_span"][0] : a["text_span"][1]] == a["text"]
    # an authorised caller sees it
    full = json.dumps(project(b, ParseProjection(block_kinds=["signature"]), 4), ensure_ascii=False)
    assert "SIGNER-SECRET" in full


def test_viewer_gets_redacted_result_and_page(app, client, four_pages) -> None:  # type: ignore[no-untyped-def]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        row = s.execute(select(RevisionRow)).scalars().one()
        row.ir = _with_signature(row.ir)
    viewer = _viewer_key(app)
    h = {"Authorization": f"Bearer {viewer}"}
    for url in (
        f"/api/v1/jobs/{four_pages.id}/result",
        f"/api/v1/jobs/{four_pages.id}/result?view=reviewed",
        f"/api/v1/documents/{four_pages.document_id}/pages/0",
        f"/api/v1/documents/{four_pages.document_id}/pages/0/locate?x=50&y=30",
    ):
        r = client.get(url, headers=h)
        assert r.status_code == 200, (url, r.text)
        assert "SIGNER-SECRET" not in r.text, url
    assert (
        "SIGNER-SECRET"
        not in _post(app, client, four_pages.document_id, {"block_kinds": ["signature"]}, viewer).text
    )
    assert (
        client.post(
            f"/api/v1/documents/{four_pages.document_id}/exports", json={"format": "json"}, headers=h
        ).status_code
        == 403
    )
    document_url = f"/api/v1/documents/{four_pages.document_id}"
    page_view = client.get(f"{document_url}/pages/0", headers=h).json()
    assert page_view["image"]["artifact_id"] is None
    operator = {"Authorization": f"Bearer {app.a.api_key}"}
    export = client.post(f"{document_url}/exports", json={"format": "json"}, headers=operator)
    assert export.status_code == 201
    assert client.get(export.json()["download_url"], headers=h).status_code == 403
    raw_page = client.get(f"{document_url}/pages/0", headers=operator).json()["image"]["artifact_id"]
    assert client.get(f"/api/v1/artifacts/{raw_page}", headers=h).status_code == 403
    public_page = client.get(f"{document_url}/pages/1", headers=h).json()["image"]["artifact_id"]
    assert client.get(f"/api/v1/artifacts/{public_page}", headers=h).status_code == 200
    op = client.get(
        f"/api/v1/documents/{four_pages.document_id}/pages/0/locate?x=50&y=30",
        headers={"Authorization": f"Bearer {app.a.api_key}"},
    )
    assert "SIGNER-SECRET" in op.text


def test_bidirectional_lookup(app, client) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(generate(42, pages=1), "bi")
    app.ctx.runner().run_until_idle()
    h = {"Authorization": f"Bearer {app.a.api_key}"}
    result = client.get(f"/api/v1/jobs/{res.job_id}/result", headers=h).json()
    doc_id = result["document_id"]
    field = next(f for f in result["fields"] if f["evidence"])
    ev = client.get(f"/api/v1/documents/{doc_id}/fields/{field['name']}/evidence", headers=h).json()
    e0 = ev["evidence"][0]
    assert e0["verified"] and e0["polygon"] and e0["hint"] is None
    assert e0["image"]["coordinate_space"] == "original_render_px"
    xs, ys = [p[0] for p in e0["polygon"]], [p[1] for p in e0["polygon"]]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    loc = client.get(
        f"/api/v1/documents/{doc_id}/pages/{e0['page_index']}/locate?x={cx}&y={cy}", headers=h
    ).json()
    assert e0["atom_id"] in [a["atom_id"] for a in loc["atoms"]]
    assert field["name"] in loc["fields"]
    assert loc["atoms"][0]["granularity"] in ("word", "line")  # finest first
    assert loc["candidates"]
    miss = client.get(f"/api/v1/documents/{doc_id}/pages/0/locate?x=1&y=1", headers=h).json()
    assert miss["atoms"] == [] and miss["fields"] == []
    assert client.get(f"/api/v1/documents/{doc_id}/fields/nope/evidence", headers=h).status_code == 404


def test_field_lookup_preserves_cited_geometry(app) -> None:
    job = app.submit(generate(42, pages=1), "geometry")
    app.ctx.runner().run_until_idle()
    with app.ctx.db.tenant_session(app.a.scope) as session:
        stored = session.scalars(select(RevisionRow).where(RevisionRow.job_id == job.job_id)).one()
        row = RevisionRow(
            ir=copy.deepcopy(stored.ir),
            revision=stored.revision,
            tenant_id=stored.tenant_id,
            document_id=stored.document_id,
        )
    field = next(f for f in row.ir["fields"] if len(f["evidence"]) == 1 and f["evidence"][0]["polygon"])
    ref = field["evidence"][0]
    xs, ys = zip(*ref["polygon"], strict=True)
    left, right = min(xs), max(xs)
    top, bottom = min(ys), max(ys)
    mid = (left + right) / 2
    ref.update(polygon=[[left, top], [mid, top], [mid, bottom], [left, bottom]], localization="estimated")

    def lookup():
        return field_evidence(app.a.scope, row, field["name"])["evidence"][0]

    def hits(x):
        return locate(app.a.scope, row, ref["page_index"], x, (top + bottom) / 2)["fields"]

    shown = lookup()
    assert shown["verified"] and shown["localization"] == "estimated"
    assert shown["polygon"] == [tuple(p) for p in ref["polygon"]]
    assert field["name"] in hits((left + mid) / 2)
    assert field["name"] not in hits((mid + right) / 2)
    ref.update(polygon=None, localization="unavailable", error_bound_px=None)
    shown = lookup()
    assert shown["verified"] and shown["polygon"] is None and shown["hint"] == "no_box"
    assert field["name"] not in hits((left + mid) / 2)


def test_source_search_pinned_visible_text_only(app, client, four_pages):
    url = f"/api/v1/jobs/{four_pages.id}/source-search"
    with app.ctx.db.tenant_session(app.a.scope) as s:
        row = s.execute(select(RevisionRow)).scalars().one()
        bundle = _with_signature(row.ir, "SIGNER-SECRET Payment must stay private.")
        page = bundle["document"]["pages"][0]
        page["atoms"].append({**page["atoms"][-1], "atom_id": "child", "parent_id": "p0-sig", "kind": "line"})
        row.ir = bundle
    h = {"Authorization": f"Bearer {app.a.api_key}"}
    req = {"revision": four_pages.result_revision, "query": "signer-secret"}
    response = client.post(url, headers=h, json=req)
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    result = response.json()
    assert result["pages"] == 4 and result["pages_with_text"] == 2
    assert result["total"] == 1 and result["hits"][0]["match"] == "SIGNER-SECRET"
    viewer = client.post(url, headers={"Authorization": f"Bearer {_viewer_key(app)}"}, json=req)
    assert viewer.status_code == 200 and not viewer.json()["hits"] and not viewer.json()["total"]
    assert client.post(url, headers={"Authorization": f"Bearer {app.b.api_key}"}, json=req).status_code == 404
    assert client.post(url, headers=h, json={**req, "revision": 42}).status_code == 404
    question = {**req, "query": "What are the payment terms?", "mode": "question"}
    answer = client.post(url, headers=h, json=question).json()
    assert answer["topic"] == "payment" and "SIGNER-SECRET" in str(answer["hits"])
    restricted = client.post(url, headers={"Authorization": f"Bearer {_viewer_key(app)}"}, json=question)
    assert restricted.status_code == 200 and "SIGNER-SECRET" not in restricted.text
    assert client.post(url, headers=h, json={**question, "revision": 42}).status_code == 404
    assert (
        client.post(url, headers={"Authorization": f"Bearer {app.b.api_key}"}, json=question).status_code
        == 404
    )
    assert client.post(url, headers=h, json={**question, "mode": "freeform"}).status_code == 422
    for term in ("   ", "a" * 129):
        assert client.post(url, headers=h, json={**req, "query": term}).status_code == 422
