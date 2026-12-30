"""FR-22.1 API keys: hash-only storage, expiry, rotation grace, and immediate revocation at every entry
point (all REST routes, SSE stream tokens minted before revocation)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update

from omniocr.api.app import create_app, make_stream_token
from omniocr.identity.service import AuthError, IdentityService
from omniocr.storage.models import ApiKey, Base

pytestmark = pytest.mark.security

# The OIDC entry points run before any credential exists; test_oidc_sso covers their state/nonce binding.
PUBLIC = {
    "/api/v1/health",
    "/api/v1/health/ready",
    "/openapi.json",
    "/api/v1/auth/oidc/login",
    "/api/v1/auth/oidc/callback",
    "/app",  # static workbench shell, only mounted when a web build exists; carries no tenant data
    "/app/",
}


def _fresh_key(app, roles=frozenset({"operator", "reviewer"})):
    ids = IdentityService(app.ctx.db)
    admin = ids.authenticate(ids.bootstrap(f"t-{datetime.now().timestamp()}").api_key)
    pid = ids.create_principal(admin, "op", set(roles))
    return ids, admin, ids.create_api_key(admin, pid)


def test_only_hmac_of_secret_is_stored(app_any) -> None:
    app = app_any
    _, _, key = _fresh_key(app)
    secret = key.split(".")[3]
    with app.ctx.db.system_session() as s:
        dump = " ".join(
            repr(tuple(r))
            for t in Base.metadata.sorted_tables
            for r in s.execute(text(f"SELECT * FROM {t.name}"))  # noqa: S608
        )
        row = s.execute(select(ApiKey).where(ApiKey.prefix == key.split(".")[2])).scalar_one()
    assert secret not in dump and key not in dump
    assert re.fullmatch(r"[0-9a-f]{64}", row.key_hash)


def test_expired_key_is_rejected(app_any) -> None:
    app = app_any
    ids, admin, key = _fresh_key(app)
    ids.authenticate(key)
    with app.ctx.db.system_session() as s:
        s.execute(
            update(ApiKey)
            .where(ApiKey.prefix == key.split(".")[2])
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    with pytest.raises(AuthError):
        ids.authenticate(key)
    with pytest.raises(AuthError):
        ids.rotate(admin, key)  # an expired key cannot be laundered into a fresh one
    pid = ids.create_principal(admin, "op2", {"viewer"})
    short = ids.create_api_key(admin, pid, ttl=timedelta(seconds=-1))
    with pytest.raises(AuthError):
        ids.authenticate(short)


def test_rotation_grace_then_cutover(app_any) -> None:
    app = app_any
    ids, admin, key = _fresh_key(app)
    new = ids.rotate(admin, key, grace=timedelta(minutes=5))
    assert ids.authenticate(key).principal_id == ids.authenticate(new).principal_id
    with app.ctx.db.system_session() as s:
        s.execute(
            update(ApiKey)
            .where(ApiKey.prefix == key.split(".")[2])
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    with pytest.raises(AuthError):
        ids.authenticate(key)
    ids.authenticate(new)
    with pytest.raises(AuthError):
        ids.rotate(admin, key)
    with pytest.raises(AuthError):
        ids.rotate(admin, new + "x")  # right prefix, wrong secret
    with pytest.raises(AuthError):
        ids.revoke(admin, new[:-2] + "zz")
    ids.authenticate(new)


def _routes(app) -> list[tuple[str, str]]:
    out = []
    for r in create_app(app.ctx).routes:
        if isinstance(r, APIRoute) and r.path not in PUBLIC:
            path = re.sub(r"\{[^}]+\}", "x0", r.path).replace("/pages/x0", "/pages/0")
            out.extend((m, path) for m in sorted(r.methods))
    return out


def test_revocation_is_immediate_on_every_route(app, synth) -> None:
    with TestClient(create_app(app.ctx), raise_server_exceptions=False) as c:
        h = {"Authorization": f"Bearer {app.a.api_key}"}
        res = app.submit(synth, "rv")
        app.ctx.runner().run_until_idle()
        token = c.post(f"/api/v1/jobs/{res.job_id}/events/token", headers=h).json()["token"]
        assert (
            c.get(f"/api/v1/jobs/{res.job_id}/events?stream_token={token}&max_seconds=0.5").status_code == 200
        )
        with app.ctx.db.system_session() as s:
            s.execute(
                update(ApiKey)
                .where(ApiKey.prefix == app.a.api_key.split(".")[2])
                .values(revoked_at=datetime.now(UTC))
            )
        routes = _routes(app)
        assert len(routes) >= 14
        for method, path in routes:
            r = c.request(method, path, headers=h)
            assert r.status_code == 401, (method, path, r.status_code)
            assert app.a.api_key not in r.text
        r = c.get(f"/api/v1/jobs/{res.job_id}/events?stream_token={token}&max_seconds=0.5")
        assert r.status_code == 401
        forged = make_stream_token(app.a.scope, res.job_id)
        assert c.get(f"/api/v1/jobs/{res.job_id}/events?stream_token={forged}").status_code == 401
        other = {"Authorization": f"Bearer {app.b.api_key}"}
        assert c.get("/api/v1/jobs", headers=other).status_code == 200
