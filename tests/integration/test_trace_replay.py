"""FR-31.1 run trace and FR-31.2 replay."""

from __future__ import annotations

import dataclasses
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from tests.conftest import CONTRACT_FIELDS

from omniocr.api.app import create_app
from omniocr.engines.base import EngineError, PageInput, ProviderCapabilities
from omniocr.identity.service import AuthError, IdentityService
from omniocr.intake.retention import delete_document
from omniocr.observability.replay import RecordedProvider, _sha, deterministic_replay, trace_replay
from omniocr.storage import models as m
from omniocr.storage.models import Job, JobEvent

pytestmark = pytest.mark.integration


def _tenant(app):  # type: ignore[no-untyped-def]
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap("tenant-c").api_key)
    keys = {}
    for role in ("operator", "viewer"):
        pid = ids.create_principal(admin, f"c-{role}", {role})
        keys[role] = ids.create_api_key(admin, pid)
    return {r: (ids.authenticate(k), k) for r, k in keys.items()}


def _run(app, scope, synth, key="t1"):  # type: ignore[no-untyped-def]
    app.register(synth)
    res = app.ctx.intake.submit(scope, "c.pdf", io.BytesIO(synth.pdf), key, {"fields": CONTRACT_FIELDS})
    app.ctx.runner().run_until_idle()
    return res.job_id


def _texts(synth) -> list[str]:  # type: ignore[no-untyped-def]
    out = []
    for p in synth.ground_truth["pages"]:
        for line in p["lines"]:
            if len(line["text"]) >= 4:
                out.append(line["text"])
    return out


def test_trace_views_permissions_and_no_content(app, synth) -> None:  # type: ignore[no-untyped-def]
    c = _tenant(app)
    op_scope, op_key = c["operator"]
    job_id = _run(app, op_scope, synth)
    with app.ctx.db.tenant_session(op_scope) as s:
        job = s.execute(select(Job).where(Job.id == job_id)).scalar_one()
        seq = s.execute(select(func.max(JobEvent.seq)).where(JobEvent.job_id == job_id)).scalar_one()
        s.add(
            JobEvent(
                tenant_id=job.tenant_id,
                job_id=job_id,
                seq=seq + 1,
                kind="node.note",
                payload={
                    "code": "sk-" + "a" * 40,
                    "reason": "the model said: 合同编号 HT-2026 is fine",
                    "text": "合同编号 leaked body",
                },
            )
        )
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as cl:
        base = f"/api/v1/jobs/{job_id}/trace"
        viewer = {"Authorization": f"Bearer {c['viewer'][1]}"}
        op = {"Authorization": f"Bearer {op_key}"}
        summary = cl.get(base, headers=viewer)
        assert summary.status_code == 200, summary.text
        nodes = summary.json()["nodes"]
        position = {n["node_id"]: i for i, n in enumerate(nodes)}
        for node in nodes:
            assert all(position[dep] < position[node["node_id"]] for dep in node["depends_on"])
        job_nodes = cl.get(f"/api/v1/jobs/{job_id}", headers=viewer).json()["nodes"]
        assert [n["node_id"] for n in job_nodes] == [n["node_id"] for n in nodes]
        assert cl.get(base + "?detail=operator", headers=viewer).status_code == 403
        assert cl.post(base + "/replay", headers=viewer).status_code == 403
        full = cl.get(base + "?detail=operator", headers=op)
        assert full.status_code == 200
        other = {"Authorization": f"Bearer {app.b.api_key}"}
        assert cl.get(base, headers=other).status_code == 404
        assert cl.post(base + "/replay", headers=other).status_code == 404

    s_body, f_body = summary.json(), full.json()
    assert "invocations" not in s_body and "tool_calls" not in s_body
    assert f_body["invocations"] and f_body["context_manifests"]
    for manifest in f_body["context_manifests"]:
        assert manifest["attempt"] >= 1
        assert manifest["authorized"] >= manifest["selected"] >= manifest["materialized"] >= 0
    inspect = next(m for m in f_body["context_manifests"] if m["node_id"] == "inspect")
    assert inspect["authorized"] == inspect["selected"] == inspect["materialized"] == 1
    assert inspect["context"]["kinds"] == {"source": 1}
    assert inspect["context"]["checkpoint"]["kept"] == 1
    for snapshot in f_body["context_manifests"]:
        ctx = snapshot["context"]
        assert all(0 <= n <= ctx["limits"][k] for k, n in ctx["usage"].items())
        assert sum(ctx["kinds"].values()) == snapshot["materialized"]
        assert ctx["resume"] is None
    nodes = {n["node_id"] for n in s_body["nodes"]}
    assert {"inspect", "render", "recognize", "reconcile", "finalize"} <= nodes
    assert all(n["agent_spec_version"] and n["plan_digest"] for n in s_body["nodes"])
    assert s_body["plans"][0]["digest"]
    note = [e for e in s_body["events"] if e["kind"] == "node.note"][0]
    assert note["code"] == "[REDACTED]" and note["reason"] == "[DROPPED]" and note["dropped_keys"] == 1
    dump = json.dumps(f_body, ensure_ascii=False)
    for t in _texts(synth):
        assert t not in dump
    assert "sk-aaaa" not in dump and "合同编号" not in dump


def test_trace_replay_reports_deleted_evidence(app, synth) -> None:  # type: ignore[no-untyped-def]
    job_id = _run(app, app.a.scope, synth)
    before = trace_replay(app.ctx, app.a.scope, job_id)
    assert before["checked"] > 0 and before["readable"] == before["checked"] and not before["unavailable"]
    with app.ctx.db.tenant_session(app.a.scope) as s:
        doc_id = s.execute(select(Job.document_id).where(Job.id == job_id)).scalar_one()
    delete_document(app.ctx.db, app.a.scope, doc_id)
    after = trace_replay(app.ctx, app.a.scope, job_id)
    assert after["unavailable"] and after["effects"] == "none"
    assert all(u["reason"].startswith("EVIDENCE_NO_LONGER_ACCESSIBLE") for u in after["unavailable"])


def _counts(app) -> dict[str, int]:  # type: ignore[no-untyped-def]
    out = {}
    with app.ctx.db.tenant_session(app.a.scope) as s:
        for model in (m.Job, m.WorkItem, m.Invocation, m.RevisionRow, m.JobEvent, m.BudgetEntry, m.Artifact):
            out[model.__tablename__] = s.execute(select(func.count()).select_from(model)).scalar_one()
    return out


def test_deterministic_replay_is_isolated_and_equal(app, synth, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    job_id = _run(app, app.a.scope, synth)
    counts = _counts(app)
    files = sorted(p.name for p in (app.ctx.var_dir / "artifacts").rglob("*") if p.is_file())
    res = deterministic_replay(app.ctx, app.a.scope, job_id, tmp_path / "replay")
    assert res.unrecorded == [] and res.served > 0
    assert res.replay_job_status == "succeeded"
    assert res.equal, (res.source_projection_sha256, res.replay_projection_sha256)
    assert res.atoms > 0 and res.source_projection_sha256 != _sha({})
    assert _counts(app) == counts
    assert sorted(p.name for p in (app.ctx.var_dir / "artifacts").rglob("*") if p.is_file()) == files
    assert not (tmp_path / "replay" / "fixtures" / f"{synth.sha256}.json").exists()


def test_replay_requires_trace_permission(app, synth, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    c = _tenant(app)
    job_id = _run(app, c["operator"][0], synth)
    with pytest.raises(AuthError):
        deterministic_replay(app.ctx, c["viewer"][0], job_id, tmp_path / "r")
    with pytest.raises(AuthError):
        trace_replay(app.ctx, c["viewer"][0], job_id)


def test_recorded_provider_refuses_unrecorded_requests(tmp_path: Path) -> None:
    prov = RecordedProvider(
        "FIXTURE",
        "1",
        ProviderCapabilities("FIXTURE", frozenset(), frozenset({"line"}), "render_px", frozenset()),
    )
    page = PageInput(tmp_path / "p.png", 10, 10, 200, 0, "0" * 64, "eng")
    with pytest.raises(EngineError):
        prov.recognize(page, 1.0)
    assert prov.unrecorded == [(0, None, "none")] and prov.served == []


def test_replay_detects_divergence(app, synth, tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    job_id = _run(app, app.a.scope, synth)
    real = RecordedProvider.recognize

    def drift(self, page, timeout_s):  # type: ignore[no-untyped-def]
        res = real(self, page, timeout_s)
        obs = [dataclasses.replace(o, text=o.text + "X") if o.text else o for o in res.observations]
        return dataclasses.replace(res, observations=obs)

    monkeypatch.setattr(RecordedProvider, "recognize", drift)
    res = deterministic_replay(app.ctx, app.a.scope, job_id, tmp_path / "replay")
    assert res.served > 0 and not res.equal


def test_replay_uses_template_and_compares_field_values(app, synth, tmp_path):
    from omniocr.observability.replay import projection

    res = app.submit(synth, "replay-template", options={"schema": {"template": "purchase_contract"}})
    app.ctx.runner().run_until_idle()
    replay = deterministic_replay(app.ctx, app.a.scope, res.job_id, tmp_path / "template")
    assert replay.equal and replay.served > 0
    original = {"name": "amount", "raw": "1.00", "normalized": "1.00", "disposition": "needs_review"}
    expected = projection({"fields": [original]})
    for changed in ({"raw": "1.0"}, {"normalized": None}, {"normalized": "100.00"}):
        assert projection({"fields": [original | changed]}) != expected


def test_trace_checks_manifest_digest_against_artifact(app, synth):
    job_id = _run(app, app.a.scope, synth)
    with app.ctx.db.tenant_session(app.a.scope) as s:
        doc_id = s.get(Job, job_id).document_id
        aid = s.get(m.Document, doc_id).source_artifact_id
        s.add(
            m.ContextManifestRow(
                id="ctx_mismatch",
                tenant_id=app.a.scope.tenant_id,
                job_id=job_id,
                node_id="render",
                digest="f" * 64,
                manifest={"materialized": [{"ref_id": aid, "sha256": "0" * 64}]},
            )
        )
    report = trace_replay(app.ctx, app.a.scope, job_id)
    assert {"kind": "manifest_input", "artifact_id": aid, "reason": "EVIDENCE_INTEGRITY_MISMATCH"} in report[
        "unavailable"
    ]


def test_isolated_replay_uses_historical_registry_schema(app, synth, tmp_path):
    from omniocr.domain.ids import TenantScope

    scope = app.a.scope
    admin = TenantScope(scope.tenant_id, scope.workspace_id, scope.principal_id, frozenset({"admin"}), None)
    registry = app.ctx.intake.schemas
    first = registry.create_from_template(scope, "procurement", "purchase_contract")
    registry.publish(admin, first["id"])
    job = app.submit(synth, key="frozen-registry", options={"schema": {"name": "procurement"}})
    app.ctx.runner().run_until_idle()
    second = registry.create_from_template(scope, "procurement", "vat_invoice")
    registry.publish(admin, second["id"], allow_breaking=True)
    assert deterministic_replay(app.ctx, scope, job.job_id, tmp_path / "registry-replay").equal


def test_historical_image_records_are_counted_separately_and_stay_scoped(app, synth):
    from omniocr.storage.repo import Repo

    roles = _tenant(app)
    scope, key = roles["operator"]
    jid = _run(app, scope, synth, key="legacy-record")
    before = trace_replay(app.ctx, scope, jid)
    assert before["rasters_verified"] > 0 and before["rasters_legacy"] == 0
    with app.ctx.db.tenant_session(scope) as s:
        repo = Repo(s, scope)
        row = s.scalars(
            repo.select(m.Invocation).where(
                m.Invocation.job_id == jid,
                m.Invocation.tool == "ocr.recognize",
                m.Invocation.state == "succeeded",
            )
        ).first()
        assert row is not None
        result, blob = app.ctx.store.read(repo, row.result_artifact_id, include_hidden=True)
        old = json.loads(blob)
        for k in ("raster", "invocation_id", "input_artifact_id", "input_manifest_id"):
            old.pop(k)
        legacy = app.ctx.store.put_bytes(
            repo,
            json.dumps(old).encode(),
            kind="engine_result",
            media_type="application/json",
            job_id=jid,
            parent_id=result.parent_artifact_id,
        )
        row.result_artifact_id = legacy.id
    with TestClient(create_app(app.ctx)) as client:

        def check(token):
            return client.post(
                f"/api/v1/jobs/{jid}/trace/replay", headers={"Authorization": "Bearer " + token}
            )

        assert check(roles["viewer"][1]).status_code == 403
        assert check(app.b.api_key).status_code == 404
        reply = check(key)
        assert reply.status_code == 200
        report = reply.json()
        assert not report["raster_mismatch"]
        assert report["rasters_legacy"] == 1 and report["rasters_verified"] == before["rasters_verified"] - 1
        assert all(t not in reply.text for t in _texts(synth))
