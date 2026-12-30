"""Enterprise SSO relying party (FR-22.6): OIDC authorization code flow with PKCE (S256).

Disabled unless ``configs/oidc.yaml`` exists. The issuer, client and signing keys (JWKS) are pinned in
configuration; nothing is discovered at runtime. The ID token must carry the pinned issuer, this client
as audience (and as ``azp`` when several audiences are present), a valid signature from a pinned key
with an allowlisted algorithm, current ``exp``/``iat``/``nbf`` and the nonce bound to this login.
Accounts are linked server-side by (issuer, subject); email and other editable claims never grant a
workspace. A session cookie is HttpOnly/Secure/SameSite=Strict and every state-changing request made
with it must echo the session's CSRF token.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit

import jwt
import yaml
from sqlalchemy import select

from omniocr.domain.ids import TenantScope, new_id
from omniocr.identity.service import AuthError, authorize, resolve_grant
from omniocr.storage.db import Database
from omniocr.storage.models import AuditEvent, OidcIdentity, OidcLoginState, Principal, SsoSession

SESSION_COOKIE = "omni_session"
STATE_COOKIE = "omni_oidc"
ALLOWED_ALGS = frozenset({"RS256", "PS256", "ES256"})


class SsoError(Exception):
    def __init__(self, code: str, detail: str = "", status: int = 401) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.status = status


def _https(url: str, *, allow_loopback: bool = False) -> str:
    u = urlsplit(url)
    loopback = u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost") and allow_loopback
    if not (u.scheme == "https" or loopback) or not u.hostname or u.fragment:
        raise ValueError(f"{url!r} must be an https URL")
    return url


@dataclass(frozen=True)
class OidcConfig:
    tenant_id: str
    issuer: str
    client_id: str
    authorization_endpoint: str
    token_endpoint: str
    redirect_uri: str
    jwks: dict[str, Any]
    algorithms: tuple[str, ...] = ("RS256",)
    scopes: tuple[str, ...] = ("openid",)
    session_ttl_s: int = 8 * 3600
    state_ttl_s: int = 600
    leeway_s: int = 60
    client_secret_env: str | None = None

    def __post_init__(self) -> None:
        _https(self.issuer)
        _https(self.authorization_endpoint)
        _https(self.token_endpoint)
        _https(self.redirect_uri, allow_loopback=True)
        if not set(self.algorithms) <= ALLOWED_ALGS or not self.algorithms:
            raise ValueError(f"algorithms must be a non-empty subset of {sorted(ALLOWED_ALGS)}")
        keys = self.jwks.get("keys")
        if not isinstance(keys, list) or not keys or any("d" in k or "k" in k for k in keys):
            raise ValueError("jwks must list public keys only")
        if "openid" not in self.scopes:
            raise ValueError("scopes must include openid")

    @staticmethod
    def load(path: Path) -> OidcConfig:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        jwks = data.pop("jwks")
        if isinstance(jwks, str):
            jwks = json.loads((path.parent / jwks).read_text(encoding="utf-8"))
        for k in ("algorithms", "scopes"):
            if k in data:
                data[k] = tuple(data[k])
        return OidcConfig(jwks=jwks, **data)


class TokenClient(Protocol):
    def exchange(self, cfg: OidcConfig, code: str, code_verifier: str) -> dict[str, Any]: ...


class HttpxTokenClient:
    """Back-channel code exchange: pinned token endpoint, no redirects, bounded response."""

    def exchange(self, cfg: OidcConfig, code: str, code_verifier: str) -> dict[str, Any]:
        import os

        import httpx

        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": cfg.redirect_uri,
            "client_id": cfg.client_id,
            "code_verifier": code_verifier,
        }
        if cfg.client_secret_env:
            secret = os.environ.get(cfg.client_secret_env)
            if not secret:
                raise SsoError("SSO_MISCONFIGURED", "client secret unavailable", 503)
            form["client_secret"] = secret
        try:
            r = httpx.post(cfg.token_endpoint, data=form, timeout=10.0, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise SsoError("SSO_TOKEN_EXCHANGE_FAILED", type(exc).__name__, 502) from None
        if r.status_code != 200 or len(r.content) > 64 * 1024:
            raise SsoError("SSO_TOKEN_EXCHANGE_FAILED", f"status {r.status_code}", 502)
        out: dict[str, Any] = r.json()
        return out


def _h(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class LoginStart:
    redirect_url: str
    browser_cookie: str


@dataclass(frozen=True)
class SessionIssued:
    cookie: str
    csrf_token: str
    principal_id: str
    expires_at: datetime


@dataclass
class OidcService:
    db: Database
    cfg: OidcConfig
    client: TokenClient = field(default_factory=HttpxTokenClient)
    clock: Callable[[], float] = time.time

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock(), UTC)

    def _scope(self) -> TenantScope:
        return TenantScope(self.cfg.tenant_id, "", "sso:relying-party", frozenset())

    def _audit(self, s: Any, actor: str, action: str, target: str, data: dict[str, Any]) -> None:
        s.add(
            AuditEvent(
                id=new_id("aud"),
                tenant_id=self.cfg.tenant_id,
                actor=actor[:80],
                action=action,
                target=target[:120],
                data=data,
            )
        )

    # ------------------------------------------------------------ login

    def start(self) -> LoginStart:
        state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, browser = secrets.token_urlsafe(64)[:96], secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        with self.db.tenant_session(self._scope()) as s:
            s.add(
                OidcLoginState(
                    id=_h(state),
                    tenant_id=self.cfg.tenant_id,
                    browser_hash=_h(browser),
                    nonce_hash=_h(nonce),
                    code_verifier=verifier,
                    expires_at=self._now() + timedelta(seconds=self.cfg.state_ttl_s),
                )
            )
        q = urlencode(
            {
                "response_type": "code",
                "client_id": self.cfg.client_id,
                "redirect_uri": self.cfg.redirect_uri,
                "scope": " ".join(self.cfg.scopes),
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return LoginStart(f"{self.cfg.authorization_endpoint}?{q}", browser)

    def finish(
        self, code: str | None, state: str | None, browser_cookie: str | None, error: str | None = None
    ) -> SessionIssued:
        if error:
            raise SsoError("SSO_DENIED_BY_PROVIDER", error[:64])
        if not code or not state or not browser_cookie or len(code) > 2048 or len(state) > 256:
            raise SsoError("SSO_STATE_INVALID", "missing code, state or browser binding")
        with self.db.tenant_session(self._scope()) as s:
            row = s.execute(
                select(OidcLoginState).where(OidcLoginState.id == _h(state)).with_for_update()
            ).scalar_one_or_none()
            if (
                row is None
                or row.used_at is not None
                or _aware(row.expires_at) <= self._now()
                or not hmac.compare_digest(row.browser_hash, _h(browser_cookie))
            ):
                raise SsoError("SSO_STATE_INVALID", "unknown, used, expired or foreign state")
            row.used_at = self._now()  # one use, even if the exchange below fails
            verifier, nonce_hash = row.code_verifier, row.nonce_hash
        tokens = self.client.exchange(self.cfg, code, verifier)
        claims = self.verify_id_token(tokens.get("id_token"), nonce_hash)
        return self._open_session(claims)

    def verify_id_token(self, token: Any, nonce_hash: str) -> dict[str, Any]:
        if not isinstance(token, str) or token.count(".") != 2:
            raise SsoError("SSO_TOKEN_INVALID", "no id_token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise SsoError("SSO_TOKEN_INVALID", "malformed header") from None
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in self.cfg.algorithms:
            raise SsoError("SSO_TOKEN_INVALID", f"algorithm {alg!r} not allowed")
        keys = [k for k in self.cfg.jwks["keys"] if kid is None or k.get("kid") == kid]
        if len(keys) != 1:
            raise SsoError("SSO_TOKEN_INVALID", "signing key not pinned")
        try:
            key = jwt.PyJWK(keys[0], algorithm=alg)
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key,
                algorithms=[alg],
                audience=self.cfg.client_id,
                issuer=self.cfg.issuer,
                leeway=self.cfg.leeway_s,
                options={"require": ["exp", "iat", "iss", "aud", "sub", "nonce"]},
            )
        except jwt.PyJWTError as exc:
            raise SsoError("SSO_TOKEN_INVALID", type(exc).__name__) from None
        now = self.clock()
        if float(claims["iat"]) > now + self.cfg.leeway_s:
            raise SsoError("SSO_TOKEN_INVALID", "issued in the future")
        aud = claims["aud"]
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.cfg.client_id:
            raise SsoError("SSO_TOKEN_INVALID", "azp does not name this client")
        if not hmac.compare_digest(_h(str(claims["nonce"])), nonce_hash):
            raise SsoError("SSO_TOKEN_INVALID", "nonce mismatch")
        sub = claims["sub"]
        if not isinstance(sub, str) or not 1 <= len(sub) <= 255:
            raise SsoError("SSO_TOKEN_INVALID", "subject")
        return claims

    def _open_session(self, claims: dict[str, Any]) -> SessionIssued:
        with self.db.tenant_session(self._scope()) as s:
            link = s.execute(
                select(OidcIdentity).where(
                    OidcIdentity.tenant_id == self.cfg.tenant_id,
                    OidcIdentity.issuer == self.cfg.issuer,
                    OidcIdentity.subject == claims["sub"],
                )
            ).scalar_one_or_none()
            if link is None:
                self._audit(s, f"oidc:{_h(claims['sub'])[:16]}", "sso.login_refused", "unlinked", {})
                raise SsoError("SSO_ACCOUNT_NOT_LINKED", "ask an administrator to link this account", 403)
            pr = s.execute(
                select(Principal).where(
                    Principal.tenant_id == self.cfg.tenant_id, Principal.id == link.principal_id
                )
            ).scalar_one()
            if pr.disabled:
                raise SsoError("SSO_ACCOUNT_DISABLED", "", 403)
            secret, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            sid = new_id("sso")
            expires = self._now() + timedelta(seconds=self.cfg.session_ttl_s)
            s.add(
                SsoSession(
                    id=sid,
                    tenant_id=self.cfg.tenant_id,
                    principal_id=pr.id,
                    secret_hash=_h(secret),
                    csrf_hash=_h(csrf),
                    issuer=self.cfg.issuer,
                    expires_at=expires,
                )
            )
            self._audit(s, pr.id, "sso.login", sid, {})
        return SessionIssued(f"ss.{self.cfg.tenant_id}.{sid}.{secret}", csrf, pr.id, expires)

    # ------------------------------------------------------------ sessions

    def _session(self, s: Any, cookie: str) -> SsoSession:
        parts = cookie.split(".")
        if len(parts) != 4 or parts[0] != "ss" or parts[1] != self.cfg.tenant_id:
            raise AuthError("invalid credentials")
        row = s.execute(
            select(SsoSession).where(SsoSession.tenant_id == parts[1], SsoSession.id == parts[2])
        ).scalar_one_or_none()
        if (
            row is None
            or not hmac.compare_digest(row.secret_hash, _h(parts[3]))
            or row.revoked_at is not None
            or _aware(row.expires_at) <= self._now()
        ):
            raise AuthError("invalid credentials")
        out: SsoSession = row
        return out

    def authenticate(self, cookie: str, method: str, csrf_header: str | None) -> TenantScope:
        with self.db.tenant_session(self._scope()) as s:
            row = self._session(s, cookie)
            if method not in ("GET", "HEAD", "OPTIONS") and (
                not csrf_header or not hmac.compare_digest(row.csrf_hash, _h(csrf_header))
            ):
                raise SsoError("CSRF_TOKEN_INVALID", "state-changing requests must echo X-CSRF-Token", 403)
            pr = s.execute(
                select(Principal).where(
                    Principal.tenant_id == row.tenant_id, Principal.id == row.principal_id
                )
            ).scalar_one()
            grant = resolve_grant(s, pr, None)
            if pr.disabled or grant is None:
                raise AuthError("invalid credentials")
            return TenantScope(row.tenant_id, grant[0], pr.id, grant[1], f"sso:{row.id}")

    def active(self, scope: TenantScope) -> bool:
        if not scope.credential_id or not scope.credential_id.startswith("sso:"):
            return False
        with self.db.tenant_session(self._scope()) as s:
            row = s.execute(
                select(SsoSession).where(
                    SsoSession.tenant_id == self.cfg.tenant_id, SsoSession.id == scope.credential_id[4:]
                )
            ).scalar_one_or_none()
            return (
                row is not None
                and row.revoked_at is None
                and _aware(row.expires_at) > self._now()
                and row.principal_id == scope.principal_id
            )

    def logout(self, cookie: str) -> None:
        with self.db.tenant_session(self._scope()) as s:
            try:
                row = self._session(s, cookie)
            except AuthError:
                return
            row.revoked_at = self._now()
            self._audit(s, row.principal_id, "sso.logout", row.id, {})

    # ------------------------------------------------------------ account links

    def link(self, scope: TenantScope, subject: str, principal_id: str) -> dict[str, Any]:
        authorize(scope, "sso:link")
        if scope.tenant_id != self.cfg.tenant_id:
            raise SsoError("SSO_NOT_CONFIGURED", "for this tenant", 404)
        if not 1 <= len(subject) <= 255:
            raise SsoError("INVALID_SUBJECT", "", 422)
        with self.db.tenant_session(scope) as s:
            pr = s.execute(
                select(Principal).where(Principal.tenant_id == scope.tenant_id, Principal.id == principal_id)
            ).scalar_one_or_none()
            if pr is None:
                raise SsoError("UNKNOWN_PRINCIPAL", principal_id, 422)
            existing = s.execute(
                select(OidcIdentity).where(
                    OidcIdentity.tenant_id == scope.tenant_id,
                    OidcIdentity.issuer == self.cfg.issuer,
                    OidcIdentity.subject == subject,
                )
            ).scalar_one_or_none()
            if existing is not None:
                raise SsoError("SUBJECT_ALREADY_LINKED", "", 409)
            row = OidcIdentity(
                id=new_id("oid"),
                tenant_id=scope.tenant_id,
                issuer=self.cfg.issuer,
                subject=subject,
                principal_id=pr.id,
                linked_by=scope.principal_id,
            )
            s.add(row)
            self._audit(s, scope.principal_id, "sso.link", row.id, {"principal_id": pr.id})
            return {"id": row.id, "issuer": row.issuer, "subject": subject, "principal_id": pr.id}


def load_oidc(db: Database, root: Path) -> OidcService | None:
    path = root / "configs" / "oidc.yaml"
    if not path.exists():
        return None
    return OidcService(db, OidcConfig.load(path))
