"""FR-23/FR-34 workbench server side: session introspection without secrets, CSP-guarded static mount."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.api.webapp import WEB_CSP
from omniocr.identity.service import PERMISSIONS

pytestmark = pytest.mark.integration


def test_me_reports_scope_and_permissions_without_secrets(app: App) -> None:
    with TestClient(create_app(app.ctx)) as c:
        r = c.get("/api/v1/me", headers={"Authorization": f"Bearer {app.a.api_key}"})
        assert r.status_code == 200, r.text
        me = r.json()
        sc = app.a.scope
        assert (me["tenant_id"], me["workspace_id"], me["principal_id"]) == (
            sc.tenant_id,
            sc.workspace_id,
            sc.principal_id,
        )
        roles = set(sc.roles)
        assert "admin" not in roles and me["roles"] == sorted(roles) and me["credential"] == "api_key"
        assert me["permissions"] == sorted(p for p, r in PERMISSIONS.items() if r & roles)
        assert "workspaces:admin" not in me["permissions"] and "keys:manage" not in me["permissions"]
        assert app.a.api_key not in r.text and app.a.api_key.split(".")[-1] not in r.text
        assert c.get("/api/v1/me").status_code == 401
        assert c.get("/api/v1/me", headers={"Authorization": "Bearer ok.x.y.z"}).status_code == 401


def test_static_app_served_with_strict_csp(app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setenv("OMNIOCR_WEB_DIST", str(dist))
    with TestClient(create_app(app.ctx)) as c:
        root = c.get("/app", follow_redirects=False)
        assert root.status_code == 307 and root.headers["location"] == "/app/"
        page = c.get("/app/")
        assert page.status_code == 200 and "root" in page.text
        assert page.headers["content-security-policy"] == WEB_CSP
        assert "unsafe-inline" not in WEB_CSP and "unsafe-eval" not in WEB_CSP
        assert page.headers["x-frame-options"] == "DENY"
        asset = c.get("/app/assets/app.js")
        assert asset.status_code == 200 and asset.headers["content-security-policy"] == WEB_CSP
        assert c.get("/app/assets/../index.html").status_code in {404, 400}
        api = c.get("/api/v1/health")
        assert (
            "content-security-policy" not in api.headers or api.headers["content-security-policy"] != WEB_CSP
        )


def test_static_app_absent_without_build(app: App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OMNIOCR_WEB_DIST", str(tmp_path / "missing"))
    with TestClient(create_app(app.ctx)) as c:
        assert c.get("/app/").status_code == 404
