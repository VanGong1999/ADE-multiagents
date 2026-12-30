"""NFR-02 role matrix over every API route.

Each route is called by every role with placeholder IDs and no body. Whatever the route does with that
input, the matrix must hold: no 5xx, a viewer never succeeds on a mutating method, and a non-admin never
succeeds on a handler whose every permission is admin-only. Permission names used in code must exist in
the table (unknown names fail closed but would hide a typo). Cross-origin requests get no CORS grant, and
audit rows never carry document text."""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select
from tests.security.test_api_keys import PUBLIC

from omniocr.api.app import create_app
from omniocr.identity.service import PERMISSIONS, IdentityService
from omniocr.storage.models import AuditEvent

pytestmark = pytest.mark.security

SRC = Path(__file__).resolve().parents[2] / "src" / "omniocr"
MUTATING = {"POST", "PUT", "PATCH", "DELETE"}
SELF_SERVICE = {("POST", "/api/v1/auth/logout")}  # ends the caller's own session


def _perms_in(fn: object) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))  # type: ignore[arg-type]
    out = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", "")) == "authorize"
        ):
            out |= {a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return out


def test_every_permission_named_in_code_exists_and_is_used() -> None:
    used: set[str] = set()
    for path in SRC.rglob("*.py"):
        used |= set(re.findall(r'authorize\([^,()]+, "([a-z]+:[a-z]+)"', path.read_text(encoding="utf-8")))
    assert used - set(PERMISSIONS) == set()
    assert set(PERMISSIONS) - used == set()


def test_role_matrix_over_every_route(app) -> None:  # type: ignore[no-untyped-def]
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap("rbac-matrix").api_key)
    keys = {"admin": None}
    for role in ("viewer", "reviewer", "operator"):
        keys[role] = ids.create_api_key(admin, ids.create_principal(admin, f"m-{role}", {role}))
    api = create_app(app.ctx)
    admin_key = ids.create_api_key(admin, ids.create_principal(admin, "m-admin", {"admin"}))
    keys["admin"] = admin_key
    routes = [r for r in api.routes if isinstance(r, APIRoute) and r.path not in PUBLIC]
    assert len(routes) >= 60
    admin_only = 0
    violations = []
    with TestClient(api, raise_server_exceptions=False) as c:
        for r in routes:
            perms = _perms_in(r.endpoint)
            only_admin = bool(perms) and all(not PERMISSIONS[p] for p in perms)
            admin_only += only_admin
            path = re.sub(r"\{[^}]+\}", "x0", r.path).replace("/pages/x0", "/pages/0")
            for method in sorted(r.methods):
                for role, key in keys.items():
                    resp = c.request(method, path, headers={"Authorization": f"Bearer {key}"})
                    ok = 200 <= resp.status_code < 300
                    if resp.status_code >= 500:
                        violations.append((role, method, path, resp.status_code))
                    elif (
                        ok
                        and role == "viewer"
                        and method in MUTATING
                        and (method, r.path) not in SELF_SERVICE
                    ):
                        violations.append((role, method, path, "viewer write succeeded"))
                    elif ok and role != "admin" and only_admin:
                        violations.append((role, method, path, "admin-only route succeeded"))
                    assert key not in resp.text
    assert violations == []
    assert admin_only >= 3


def test_role_grants_are_exact_on_representative_reads(app) -> None:  # type: ignore[no-untyped-def]
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap("rbac-reads").api_key)
    viewer = ids.create_api_key(admin, ids.create_principal(admin, "v", {"viewer"}))
    reviewer = ids.create_api_key(admin, ids.create_principal(admin, "r", {"reviewer"}))
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:

        def get(key: str, path: str) -> int:
            return c.get(path, headers={"Authorization": f"Bearer {key}"}).status_code

        assert get(viewer, "/api/v1/jobs") == 200
        assert get(viewer, "/api/v1/memory") == 403  # memory:read excludes viewer
        assert get(reviewer, "/api/v1/memory") == 200
        assert get(reviewer, "/api/v1/review-corrections") == 403  # admin-only export
        assert c.get("/api/v1/jobs").status_code == 401
        ws = admin.workspace_id
        admin_key = ids.create_api_key(admin, ids.create_principal(admin, "a", {"admin"}))
        for path in (f"/api/v1/workspaces/{ws}/keys", f"/api/v1/workspaces/{ws}/audit-events"):
            assert get(viewer, path) == 403 and get(reviewer, path) == 403, path
            assert get(admin_key, path) == 200, path


def test_cross_origin_requests_get_no_cors_grant(app) -> None:  # type: ignore[no-untyped-def]
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        pre = c.options(
            "/api/v1/jobs",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        got = c.get(
            "/api/v1/jobs",
            headers={"Origin": "https://evil.example", "Authorization": f"Bearer {app.a.api_key}"},
        )
    for resp in (pre, got):
        assert "access-control-allow-origin" not in resp.headers
        assert "access-control-allow-credentials" not in resp.headers


def test_audit_rows_never_carry_document_text(app, synth) -> None:  # type: ignore[no-untyped-def]
    res = app.submit(synth, "audit-text")
    app.ctx.runner().run_until_idle()
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        assert (
            c.post(f"/api/v1/jobs/{res.job_id}/exports", headers=h, json={"format": "json"}).status_code < 500
        )
        assert c.delete(f"/api/v1/documents/{res.document_id}", headers=h).status_code < 500
    lines = [ln["text"] for p in synth.ground_truth["pages"] for ln in p["lines"] if len(ln["text"]) >= 6]
    with app.ctx.db.system_session() as s:
        rows = s.execute(select(AuditEvent)).scalars().all()
    assert rows
    blob = "\n".join(f"{r.action} {r.target} {r.data}" for r in rows)
    assert not [t for t in lines if t in blob]
