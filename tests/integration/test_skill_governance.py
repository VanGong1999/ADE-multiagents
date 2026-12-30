"""FR-30.3/30.5 skill release governance and the workbench views through the public API and pipeline."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.agent_runtime.skills import DEFAULT_ROOT, SkillCatalog, compute_digest
from omniocr.api.app import create_app
from omniocr.data_factory.invoice import generate_invoice
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import IdentityService
from omniocr.pipeline.runner import Runner

pytestmark = pytest.mark.integration

INVOICE = {"schema": {"template": "vat_invoice"}}
SKILL = "invoice_line_item_roles"


def H(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _catalog_with_v2(tmp: Path) -> SkillCatalog:
    root = tmp / "skills"
    shutil.copytree(DEFAULT_ROOT, root)
    v2 = root / SKILL / "v2"
    shutil.copytree(root / SKILL / "v1", v2)
    m = json.loads((v2 / "manifest.json").read_text())
    m["version"], m["eval_suite"] = 2, "fixture-invoice-line-item-roles@2"
    m["budget"]["max_context_bytes"] = 8192  # wider than v1: needs an explicit acknowledgement
    (v2 / "manifest.json").write_text(json.dumps(m))
    m["content_digest"] = compute_digest(v2)
    (v2 / "manifest.json").write_text(json.dumps(m))
    return SkillCatalog(root)


@pytest.fixture
def env(app: App, tmp_path: Path):  # type: ignore[no-untyped-def]
    app.ctx.skills = _catalog_with_v2(tmp_path)
    sc = app.a.scope
    boot = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    ids = IdentityService(app.ctx.db)
    admins = [
        ids.create_api_key(boot, ids.create_principal(boot, f"sk-admin-{i}", {"admin"})) for i in (1, 2)
    ]
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        yield app, c, admins


def _job(app: App, seed: int, key: str) -> str:
    res = app.submit(generate_invoice(seed, rows=3), key, options=INVOICE, filename="invoice.pdf")
    app.ctx.runner().run_until_idle()
    return res.job_id


def _register(c: TestClient, key: str, version: int) -> dict[str, Any]:
    r = c.post("/api/v1/skills/releases", json={"skill_id": SKILL, "version": version}, headers=H(key))
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def test_release_lifecycle_activation_rollback_and_revocation(env, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    app, c, admins = env
    other = c.post(
        "/api/v1/skills/releases", json={"skill_id": SKILL, "version": 1}, headers=H(app.b.api_key)
    )
    assert other.json()["status"] == "validated"  # tenant b's own release; governance state is per tenant

    v1 = _register(c, app.a.api_key, 1)
    assert (
        v1["status"] == "validated"
        and v1["author"] == IdentityService(app.ctx.db).authenticate(app.a.api_key).principal_id
    )
    fx = v1["validation"]["fixtures"]
    assert {f["fixture"]: (f["executed"], f["passed"]) for f in fx} == {
        "identical-rows.json": (False, None),
        "rate-vs-tax.json": (True, True),
    }
    assert (
        c.post(f"/api/v1/skills/releases/{v1['id']}/approve", json={}, headers=H(app.a.api_key)).status_code
        == 403
    )
    assert (
        c.post(f"/api/v1/skills/releases/{v1['id']}/activate", headers=H(admins[0])).json()["code"]
        == "NOT_APPROVED"
    )
    ok = c.post(f"/api/v1/skills/releases/{v1['id']}/approve", json={}, headers=H(admins[0]))
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    act = c.post(f"/api/v1/skills/releases/{v1['id']}/activate", headers=H(admins[0])).json()
    assert act["active"]["status"] == "active" and act["revision"] == 1

    # an unpinned job is pinned to the workspace's active version at admission
    j1 = _job(app, 1, "g1")
    ctx = c.get(f"/api/v1/jobs/{j1}/context", headers=H(app.a.api_key)).json()["skill"]
    assert ctx["selected"] == f"{SKILL}@1" and ctx["used"][0].startswith(f"{SKILL}@1:")

    v2 = _register(c, admins[0], 2)
    assert (
        v2["capability_expansion"]
        and v2["validation"]["budget_increase"]
        and v2["validation"]["previous"] == f"{SKILL}@1"
    )
    selfie = c.post(f"/api/v1/skills/releases/{v2['id']}/approve", json={}, headers=H(admins[0]))
    assert selfie.json()["code"] == "SELF_APPROVAL"
    unack = c.post(f"/api/v1/skills/releases/{v2['id']}/approve", json={}, headers=H(admins[1]))
    assert unack.json()["code"] == "EXPANSION_NOT_ACKNOWLEDGED"
    assert (
        c.post(
            f"/api/v1/skills/releases/{v2['id']}/approve",
            json={"acknowledge_expansion": True},
            headers=H(admins[1]),
        ).status_code
        == 200
    )
    swap = c.post(f"/api/v1/skills/releases/{v2['id']}/activate", headers=H(admins[0])).json()
    assert swap["previous_release_id"] == v1["id"] and swap["revision"] == 2
    view = {s["key"]: s for s in c.get("/api/v1/skills", headers=H(admins[0])).json()["skills"]}
    assert view[f"{SKILL}@2"]["active_in_workspace"] and view[f"{SKILL}@1"]["release_status"] == "deprecated"
    assert "allowed_tools" in view[f"{SKILL}@2"]
    viewer_view = c.get("/api/v1/skills", headers=H(app.a.api_key)).json()["skills"][0]
    assert "allowed_tools" not in viewer_view and "release" not in viewer_view

    back = c.post(f"/api/v1/skills/{SKILL}/rollback", headers=H(admins[0])).json()
    assert back["active"]["version"] == 1 and back["previous_release_id"] == v2["id"]

    # revoked while a job is between extraction and publication: that result is not published
    original = Runner.stage_verify

    def revoke_then_verify(self, lease):  # type: ignore[no-untyped-def]
        c.post(
            f"/api/v1/skills/releases/{v1['id']}/revoke",
            json={"reason": "role confusion"},
            headers=H(admins[1]),
        )
        return original(self, lease)

    monkeypatch.setattr(Runner, "stage_verify", revoke_then_verify)
    blocked = _job(app, 2, "g2")
    monkeypatch.setattr(Runner, "stage_verify", original)
    job = c.get(f"/api/v1/jobs/{blocked}", headers=H(app.a.api_key)).json()
    assert (job["status"], job["error_code"]) == ("failed", "PUBLISH_BLOCKED")

    # next selection refuses the revoked version even for an explicit pin
    res = app.submit(
        generate_invoice(3, rows=3), "g3", options={**INVOICE, "skills": {SKILL: 1}}, filename="invoice.pdf"
    )
    app.ctx.runner().run_until_idle()
    sel = c.get(f"/api/v1/jobs/{res.job_id}/context", headers=H(app.a.api_key)).json()["skill"]
    assert sel["selected"] is None and f"SKILL_REVOKED:{SKILL}@1" in sel["reasons"] and sel["used"] == []
    assert (
        c.post(f"/api/v1/skills/releases/{v1['id']}/activate", headers=H(admins[0])).json()["code"]
        == "NOT_APPROVED"
    )
    assert (
        c.post(f"/api/v1/skills/{SKILL}/rollback", headers=H(admins[0])).json()["code"]
        == "NO_PREVIOUS_RELEASE"
    )


def test_registration_rechecks_the_catalog_body(env, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    app, c, admins = env
    rel = _register(c, app.a.api_key, 2)
    (app.ctx.skills.skills[f"{SKILL}@2"].path / "instructions.en.md").write_text("changed after validation\n")
    r = c.post(
        f"/api/v1/skills/releases/{rel['id']}/approve",
        json={"acknowledge_expansion": True},
        headers=H(admins[0]),
    )
    assert r.json()["code"] == "DEPENDENCY_CHECK_FAILED"
    missing = c.post(
        "/api/v1/skills/releases", json={"skill_id": "nope_skill", "version": 1}, headers=H(app.a.api_key)
    )
    assert missing.status_code == 404
