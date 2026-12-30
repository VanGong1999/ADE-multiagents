"""FR-22.1-22.3 workspace administration through the public API."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.data_factory.synth import generate
from omniocr.domain.ids import TenantScope
from omniocr.identity.service import IdentityService

pytestmark = pytest.mark.integration


def H(key: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", **extra}


def _admin(app: App) -> TenantScope:
    sc = app.a.scope
    return TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)


@pytest.fixture
def env(app_any: App):  # type: ignore[no-untyped-def]
    app = app_any
    boot = IdentityService(app.ctx.db)
    admin_key = boot.create_api_key(_admin(app), boot.create_principal(_admin(app), "ws-admin", {"admin"}))
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        yield app, c, admin_key


def _ws(c: TestClient, key: str, slug: str = "claims") -> dict[str, Any]:
    r = c.post("/api/v1/workspaces", json={"name": "Claims", "slug": slug}, headers=H(key))
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


def test_workspace_create_list_and_slug_rules(env) -> None:  # type: ignore[no-untyped-def]
    app, c, admin = env
    ws = _ws(c, admin)
    assert ws["policy"]["max_active_jobs"] >= 1 and ws["policy_version"] == 1
    dup = c.post("/api/v1/workspaces", json={"name": "x", "slug": "claims"}, headers=H(admin))
    assert (dup.status_code, dup.json()["code"]) == (409, "SLUG_TAKEN")
    bad = c.post("/api/v1/workspaces", json={"name": "x", "slug": "Bad Slug"}, headers=H(admin))
    assert bad.status_code == 422
    op = c.post("/api/v1/workspaces", json={"name": "x", "slug": "y"}, headers=H(app.a.api_key))
    assert op.status_code == 403
    listed = c.get("/api/v1/workspaces", headers=H(admin)).json()["workspaces"]
    assert {w["id"] for w in listed} >= {ws["id"], app.a.scope.workspace_id}
    mine = c.get("/api/v1/workspaces", headers=H(app.a.api_key)).json()["workspaces"]
    assert [w["id"] for w in mine] == [app.a.scope.workspace_id]
    page = c.get("/api/v1/workspaces?limit=1", headers=H(admin)).json()
    assert len(page["workspaces"]) == 1 and page["next_cursor"]
    # tenant b cannot see tenant a's workspace at all
    other = c.get(f"/api/v1/workspaces/{ws['id']}/policy", headers=H(app.b.api_key))
    assert other.status_code == 404


def test_membership_scopes_a_bound_key_and_revocation_is_immediate(env) -> None:  # type: ignore[no-untyped-def]
    app, c, admin = env
    ws = _ws(c, admin)
    pid = IdentityService(app.ctx.db).create_principal(_admin(app), "analyst", {"viewer"})
    assert (
        c.post(f"/api/v1/workspaces/{ws['id']}/keys", json={"principal_id": pid}, headers=H(admin)).json()[
            "code"
        ]
        == "NOT_A_MEMBER"
    )
    escalate = c.post(
        f"/api/v1/workspaces/{ws['id']}/members",
        json={"principal_id": pid, "roles": ["admin"]},
        headers=H(admin),
    )
    assert (escalate.status_code, escalate.json()["code"]) == (422, "INVALID_ROLES")
    self_grant = c.post(
        f"/api/v1/workspaces/{ws['id']}/members",
        json={
            "principal_id": IdentityService(app.ctx.db).authenticate(admin).principal_id,
            "roles": ["operator"],
        },
        headers=H(admin),
    )
    assert (self_grant.status_code, self_grant.json()["code"]) == (403, "SELF_GRANT")
    m = c.post(
        f"/api/v1/workspaces/{ws['id']}/members",
        json={"principal_id": pid, "roles": ["operator"]},
        headers=H(admin),
    )
    assert m.status_code == 201, m.text
    member = m.json()
    minted = c.post(
        f"/api/v1/workspaces/{ws['id']}/keys", json={"principal_id": pid}, headers=H(admin)
    ).json()
    key = minted["api_key"]
    listed = c.get(f"/api/v1/workspaces/{ws['id']}/keys", headers=H(admin)).json()["keys"]
    assert [k["id"] for k in listed] == [minted["id"]] and listed[0]["masked"].endswith(".****")
    assert key.split(".")[3] not in str(listed)

    # the bound key acts in the new workspace with the membership's roles, not the home roles
    scope = IdentityService(app.ctx.db).authenticate(key)
    assert scope.workspace_id == ws["id"] and scope.roles == frozenset({"operator"})
    assert [w["id"] for w in c.get("/api/v1/workspaces", headers=H(key)).json()["workspaces"]] == [ws["id"]]
    assert c.get(f"/api/v1/workspaces/{ws['id']}/members", headers=H(key)).status_code == 403
    res = app.ctx.intake.submit(scope, "a.pdf", __import__("io").BytesIO(generate(3, pages=1).pdf), "k", {})
    assert app.ctx.db is not None and res.job_id
    jobs_home = c.get("/api/v1/jobs", headers=H(app.a.api_key)).json()
    assert res.job_id not in str(jobs_home)  # workspace isolation for the home key
    assert res.job_id in str(c.get("/api/v1/jobs", headers=H(key)).json())

    stale = c.patch(
        f"/api/v1/workspaces/{ws['id']}/members/{member['id']}", json={"roles": ["viewer"]}, headers=H(admin)
    )
    assert stale.status_code == 412
    up = c.patch(
        f"/api/v1/workspaces/{ws['id']}/members/{member['id']}",
        json={"roles": ["viewer"]},
        headers=H(admin, **{"If-Match": f'"{member["etag"]}"'}),
    )
    assert up.status_code == 200 and up.json()["roles"] == ["viewer"]
    assert IdentityService(app.ctx.db).authenticate(key).roles == frozenset({"viewer"})

    gone = c.delete(f"/api/v1/workspaces/{ws['id']}/members/{member['id']}", headers=H(admin))
    assert gone.status_code == 200 and gone.json()["revoked_at"]
    assert c.get("/api/v1/workspaces", headers=H(key)).status_code == 401


def test_key_revocation_is_idempotent_and_scoped_to_the_workspace(env) -> None:  # type: ignore[no-untyped-def]
    app, c, admin = env
    ws = _ws(c, admin)
    pid = IdentityService(app.ctx.db).create_principal(_admin(app), "svc", {"viewer"})
    home = app.a.scope.workspace_id
    k = c.post(f"/api/v1/workspaces/{home}/keys", json={"principal_id": pid}, headers=H(admin)).json()
    assert c.get("/api/v1/workspaces", headers=H(k["api_key"])).status_code == 200
    assert c.delete(f"/api/v1/workspaces/{ws['id']}/keys/{k['id']}", headers=H(admin)).status_code == 404
    for _ in range(2):
        assert c.delete(f"/api/v1/workspaces/{home}/keys/{k['id']}", headers=H(admin)).status_code == 204
    assert c.get("/api/v1/workspaces", headers=H(k["api_key"])).status_code == 401
    revoked = [
        x
        for x in c.get(f"/api/v1/workspaces/{home}/keys", headers=H(admin)).json()["keys"]
        if x["id"] == k["id"]
    ]
    assert revoked[0]["revoked_at"]


def test_policy_is_versioned_bounded_and_enforced_at_admission(env) -> None:  # type: ignore[no-untyped-def]
    app, c, admin = env
    home = app.a.scope.workspace_id
    pol = c.get(f"/api/v1/workspaces/{home}/policy", headers=H(app.a.api_key))
    assert pol.status_code == 200
    etag = pol.headers["ETag"]
    ceiling = pol.json()["ceilings"]["max_active_jobs"]
    url = f"/api/v1/workspaces/{home}/policy"
    assert c.patch(url, json={"max_active_jobs": 1}, headers=H(admin)).status_code == 412
    over = c.patch(url, json={"max_active_jobs": ceiling + 1}, headers=H(admin, **{"If-Match": etag}))
    assert (over.status_code, over.json()["code"]) == (422, "POLICY_ABOVE_CEILING")
    assert (
        c.patch(url, json={"max_active_jobs": 1}, headers=H(app.a.api_key, **{"If-Match": etag})).status_code
        == 403
    )
    ok = c.patch(
        url, json={"max_active_jobs": 1, "max_pages_per_job": 1}, headers=H(admin, **{"If-Match": etag})
    )
    assert ok.status_code == 200 and ok.json()["version"] == pol.json()["version"] + 1
    assert (
        c.patch(url, json={"max_active_jobs": 2}, headers=H(admin, **{"If-Match": etag})).status_code == 412
    )

    first = app.submit(generate(5, pages=1), "p1")
    assert first.job_id
    with pytest.raises(Exception) as exc:
        app.submit(generate(6, pages=1), "p2")
    assert getattr(exc.value, "code", "") == "WORKSPACE_QUOTA_EXCEEDED"
    app.ctx.runner().run_until_idle()
    two_pages = app.submit(generate(7, pages=2), "p3")
    app.ctx.runner().run_until_idle()
    job = c.get(f"/api/v1/jobs/{two_pages.job_id}", headers=H(app.a.api_key)).json()
    assert job["status"] == "failed" and job["error_code"] == "TOO_MANY_PAGES"

    events = c.get(f"/api/v1/workspaces/{home}/audit-events?action=workspace.policy", headers=H(admin)).json()
    assert [e["action"] for e in events["events"]] == ["workspace.policy"]
    assert set(events["events"][0]) == {"id", "actor", "action", "target", "at"}
    assert c.get(f"/api/v1/workspaces/{home}/audit-events", headers=H(app.a.api_key)).status_code == 403
