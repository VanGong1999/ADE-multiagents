"""FR-22.6 OIDC SSO against a local fake IdP: code + PKCE, pinned keys, state, nonce, CSRF, logout."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from tests.conftest import App

from omniocr.api.app import create_app
from omniocr.domain.ids import TenantScope
from omniocr.identity.oidc import SESSION_COOKIE, STATE_COOKIE, OidcConfig, OidcService
from omniocr.identity.service import IdentityService

pytestmark = pytest.mark.security

ISSUER = "https://idp.example.test"
CLIENT = "omniocr-web"


def _key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


SIGNING, ROGUE = _key(), _key()


class FakeIdp:
    """Implements TokenClient; mints whatever id_token the test asks for."""

    def __init__(self) -> None:
        self.nonce = ""
        self.overrides: dict[str, Any] = {}
        self.time_offsets: dict[str, int] = {}
        self.headers: dict[str, Any] = {"kid": "k1"}
        self.key: Any = SIGNING
        self.alg = "RS256"
        self.calls: list[tuple[str, str]] = []

    def exchange(self, cfg: OidcConfig, code: str, code_verifier: str) -> dict[str, Any]:
        self.calls.append((code, code_verifier))
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": CLIENT,
            "sub": "alice",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
        }
        # Collection can precede this exchange by hours on slow disks.
        claims.update({name: now + delta for name, delta in self.time_offsets.items()})
        claims.update(self.overrides)
        claims = {k: v for k, v in claims.items() if v is not None}
        return {"id_token": jwt.encode(claims, self.key, algorithm=self.alg, headers=self.headers)}


def _cfg(tenant: str) -> OidcConfig:
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING.public_key(), as_dict=True)
    return OidcConfig(
        tenant_id=tenant,
        issuer=ISSUER,
        client_id=CLIENT,
        authorization_endpoint=f"{ISSUER}/authorize",
        token_endpoint=f"{ISSUER}/token",
        redirect_uri="https://omni.example.test/api/v1/auth/oidc/callback",
        jwks={"keys": [{**jwk, "kid": "k1", "use": "sig"}]},
    )


@pytest.fixture
def sso(app: App):  # type: ignore[no-untyped-def]
    sc = app.a.scope
    admin = TenantScope(sc.tenant_id, sc.workspace_id, sc.principal_id, frozenset({"admin"}), None)
    ids = IdentityService(app.ctx.db)
    admin_key = ids.create_api_key(admin, ids.create_principal(admin, "sso-admin", {"admin"}))
    idp = FakeIdp()
    svc = OidcService(app.ctx.db, _cfg(sc.tenant_id), client=idp)
    with TestClient(create_app(app.ctx, oidc=svc), base_url="https://testserver") as c:
        yield app, c, idp, admin_key


def _login(c: TestClient, idp: FakeIdp) -> tuple[str, str]:
    r = c.get("/api/v1/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 302
    loc = urlparse(r.headers["location"])
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == f"{ISSUER}/authorize"
    assert q["code_challenge_method"] == "S256" and q["response_type"] == "code" and "openid" in q["scope"]
    cookie = r.headers["set-cookie"]
    assert (
        STATE_COOKIE in cookie
        and "HttpOnly" in cookie
        and "Secure" in cookie
        and "samesite=lax" in cookie.lower()
    )
    idp.nonce = q["nonce"]
    return q["state"], c.cookies[STATE_COOKIE]


def _link(c: TestClient, admin_key: str, principal: str, subject: str = "alice") -> None:
    r = c.post(
        "/api/v1/sso/links",
        json={"subject": subject, "principal_id": principal},
        headers={"Authorization": f"Bearer {admin_key}"},
    )
    assert r.status_code == 201, r.text


def test_login_creates_a_cookie_session_with_csrf_and_logout_revokes(sso) -> None:  # type: ignore[no-untyped-def]
    app, c, idp, admin_key = sso
    _link(c, admin_key, app.a.scope.principal_id)
    state, _ = _login(c, idp)
    r = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["principal_id"] == app.a.scope.principal_id and body["csrf_token"]
    session_cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith(SESSION_COOKIE)][0]
    assert (
        "HttpOnly" in session_cookie
        and "Secure" in session_cookie
        and "samesite=strict" in session_cookie.lower()
    )
    assert body["csrf_token"] not in session_cookie
    code, verifier = idp.calls[-1]
    assert code == "abc" and 43 <= len(verifier) <= 128

    assert c.get("/api/v1/jobs").status_code == 200  # cookie session, GET needs no CSRF header
    no_csrf = c.post("/api/v1/auth/logout")
    assert (no_csrf.status_code, no_csrf.json()["code"]) == (403, "CSRF_TOKEN_INVALID")
    wrong = c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "guess"})
    assert wrong.status_code == 403
    assert c.post("/api/v1/auth/logout", headers={"X-CSRF-Token": body["csrf_token"]}).status_code == 204
    c.cookies.set(SESSION_COOKIE, session_cookie.split(";")[0].split("=", 1)[1], domain="testserver")
    assert c.get("/api/v1/jobs").status_code == 401  # the server-side session is gone, not only the cookie

    # the state is single-use: replaying the callback is refused
    replay = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert (replay.status_code, replay.json()["code"]) == (401, "SSO_STATE_INVALID")


@pytest.mark.parametrize(
    ("change", "detail"),
    [
        ({"overrides": {"iss": "https://evil.example.test"}}, "InvalidIssuerError"),
        ({"overrides": {"aud": "someone-else"}}, "InvalidAudienceError"),
        (
            {"time_offsets": {"exp": -3600, "iat": -7200}},
            "ExpiredSignatureError",
        ),
        (
            {"time_offsets": {"iat": 3600, "exp": 7200}},
            "ImmatureSignatureError",
        ),
        ({"overrides": {"nonce": "not-the-one-we-sent"}}, "nonce mismatch"),
        ({"overrides": {"nonce": None}}, "MissingRequiredClaimError"),
        ({"overrides": {"aud": [CLIENT, "other"]}}, "azp does not name this client"),
        ({"key": ROGUE}, "InvalidSignatureError"),
        ({"headers": {"kid": "unknown"}}, "signing key not pinned"),
        ({"alg": "HS256", "key": "shared-secret-shared-secret-shared"}, "algorithm 'HS256' not allowed"),
    ],
)
def test_forged_or_mismatched_id_tokens_are_refused(sso, change: dict[str, Any], detail: str) -> None:  # type: ignore[no-untyped-def]
    app, c, idp, admin_key = sso
    _link(c, admin_key, app.a.scope.principal_id)
    state, _ = _login(c, idp)
    for k, v in change.items():
        setattr(idp, k, v)
    r = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert (r.status_code, r.json()["code"]) == (401, "SSO_TOKEN_INVALID")
    assert detail in r.json()["message"]
    assert SESSION_COOKIE not in r.headers.get("set-cookie", "")


def test_alg_none_is_refused(sso) -> None:  # type: ignore[no-untyped-def]
    app, c, idp, admin_key = sso
    _link(c, admin_key, app.a.scope.principal_id)
    state, _ = _login(c, idp)
    now = int(time.time())
    unsigned = jwt.encode(
        {"iss": ISSUER, "aud": CLIENT, "sub": "alice", "iat": now, "exp": now + 60, "nonce": idp.nonce},
        None,
        algorithm="none",
    )
    idp.exchange = lambda *a: {"id_token": unsigned}  # type: ignore[method-assign]
    r = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r.json()["code"] == "SSO_TOKEN_INVALID" and "'none'" in r.json()["message"]


def test_state_is_bound_to_the_browser_and_unlinked_subjects_are_refused(sso) -> None:  # type: ignore[no-untyped-def]
    app, c, idp, admin_key = sso
    state, _ = _login(c, idp)
    c.cookies.clear()
    c.cookies.set(STATE_COOKIE, "attacker-browser", domain="testserver", path="/api/v1/auth/oidc")
    r = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert r.json()["code"] == "SSO_STATE_INVALID" and idp.calls == []

    c.cookies.clear()
    state, _ = _login(c, idp)
    r = c.get(f"/api/v1/auth/oidc/callback?code=abc&state={state}")
    assert (r.status_code, r.json()["code"]) == (403, "SSO_ACCOUNT_NOT_LINKED")
    denied = c.get(f"/api/v1/auth/oidc/callback?error=access_denied&state={state}")
    assert denied.json()["code"] == "SSO_DENIED_BY_PROVIDER"


def test_linking_is_admin_only_and_unique(sso) -> None:  # type: ignore[no-untyped-def]
    app, c, idp, admin_key = sso
    body = {"subject": "bob", "principal_id": app.a.scope.principal_id}
    op = c.post("/api/v1/sso/links", json=body, headers={"Authorization": f"Bearer {app.a.api_key}"})
    assert op.status_code == 403
    _link(c, admin_key, app.a.scope.principal_id, "bob")
    dup = c.post("/api/v1/sso/links", json=body, headers={"Authorization": f"Bearer {admin_key}"})
    assert (dup.status_code, dup.json()["code"]) == (409, "SUBJECT_ALREADY_LINKED")
    other = c.post("/api/v1/sso/links", json=body, headers={"Authorization": f"Bearer {app.b.api_key}"})
    assert other.status_code == 403  # tenant b's operator; admin of b would get SSO_NOT_CONFIGURED


def test_sso_is_off_without_configuration(app: App) -> None:
    with TestClient(create_app(app.ctx), base_url="https://testserver") as c:
        r = c.get("/api/v1/auth/oidc/login", follow_redirects=False)
        assert (r.status_code, r.json()["code"]) == (404, "SSO_NOT_CONFIGURED")
        c.cookies.set(SESSION_COOKIE, f"ss.{app.a.scope.tenant_id}.sso_x.y", domain="testserver")
        assert c.get("/api/v1/jobs").status_code == 401


def test_config_rejects_private_keys_weak_algorithms_and_plain_http() -> None:
    good = _cfg("ten_x")
    priv = jwt.algorithms.RSAAlgorithm.to_jwk(SIGNING, as_dict=True)
    with pytest.raises(ValueError, match="public keys"):
        OidcConfig(**{**good.__dict__, "jwks": {"keys": [priv]}})
    with pytest.raises(ValueError, match="algorithms"):
        OidcConfig(**{**good.__dict__, "algorithms": ("HS256",)})
    with pytest.raises(ValueError):
        OidcConfig(**{**good.__dict__, "token_endpoint": "http://idp.example.test/token"})
    ok = OidcConfig(**{**good.__dict__, "redirect_uri": "http://127.0.0.1:9000/api/v1/auth/oidc/callback"})
    assert ok.redirect_uri.startswith("http://127.0.0.1")
