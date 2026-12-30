"""Enterprise API (FR-22.1-22.3, FR-22.6): workspaces, members, keys, policy, audit and SSO."""

from typing import Annotated, Any

from fastapi import Cookie, FastAPI, Header, Query, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from omniocr.api import operations as ops_api
from omniocr.api.errors import ApiError
from omniocr.identity.oidc import SESSION_COOKIE, STATE_COOKIE, OidcService, SsoError
from omniocr.identity.workspaces import WorkspaceError, WorkspaceService

IfMatch = Annotated[str | None, Header(alias="If-Match")]


class WorkspaceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=64)


class MemberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    principal_id: str = Field(min_length=1, max_length=40)
    roles: list[str] = Field(min_length=1, max_length=4)


class MemberPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: list[str] = Field(min_length=1, max_length=4)


class KeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    principal_id: str = Field(min_length=1, max_length=40)
    ttl_s: int | None = Field(default=None, ge=60, le=366 * 86400)


class PolicyPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_active_jobs: int | None = None
    max_pages_per_job: int | None = None
    retention_days: int | None = None


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=255)
    principal_id: str = Field(min_length=1, max_length=40)


def _err(exc: WorkspaceError | SsoError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail or exc.code)


def register(app: FastAPI, svc: WorkspaceService, oidc: OidcService | None, Scope: Any) -> None:  # noqa: N803
    @app.get("/api/v1/workspaces")
    def list_workspaces(
        scope: Scope,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        cursor: Annotated[str | None, Query(max_length=60)] = None,
    ) -> dict[str, Any]:
        try:
            return svc.list_workspaces(scope, limit, cursor)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/workspaces", status_code=201)
    def create_workspace(scope: Scope, body: WorkspaceBody) -> dict[str, Any]:
        try:
            return svc.create(scope, body.name, body.slug)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/workspaces/{ws_id}/members")
    def members(scope: Scope, ws_id: str) -> dict[str, Any]:
        try:
            return svc.members(scope, ws_id)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/workspaces/{ws_id}/members", status_code=201)
    def grant(scope: Scope, ws_id: str, body: MemberBody, response: Response) -> dict[str, Any]:
        try:
            out = svc.grant(scope, ws_id, body.principal_id, body.roles)
        except WorkspaceError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.patch("/api/v1/workspaces/{ws_id}/members/{member_id}")
    def update_member(
        scope: Scope,
        ws_id: str,
        member_id: str,
        body: MemberPatch,
        response: Response,
        if_match: IfMatch = None,
    ) -> dict[str, Any]:
        try:
            out = svc.update_member(scope, ws_id, member_id, body.roles, if_match)
        except WorkspaceError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.delete("/api/v1/workspaces/{ws_id}/members/{member_id}")
    def revoke_member(scope: Scope, ws_id: str, member_id: str) -> dict[str, Any]:
        try:
            return svc.revoke_member(scope, ws_id, member_id)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/workspaces/{ws_id}/keys")
    def keys(scope: Scope, ws_id: str) -> dict[str, Any]:
        try:
            return svc.keys(scope, ws_id)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/workspaces/{ws_id}/keys", status_code=201)
    def mint(scope: Scope, ws_id: str, body: KeyBody) -> dict[str, Any]:
        try:
            return svc.mint_key(scope, ws_id, body.principal_id, body.ttl_s)
        except WorkspaceError as exc:
            raise _err(exc) from exc

    @app.delete("/api/v1/workspaces/{ws_id}/keys/{key_id}", status_code=204)
    def revoke_key(scope: Scope, ws_id: str, key_id: str) -> Response:
        try:
            svc.revoke_key(scope, ws_id, key_id)
        except WorkspaceError as exc:
            raise _err(exc) from exc
        return Response(status_code=204)

    @app.get("/api/v1/workspaces/{ws_id}/policy")
    def policy(scope: Scope, ws_id: str, response: Response) -> dict[str, Any]:
        try:
            out = svc.policy(scope, ws_id)
        except WorkspaceError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.patch("/api/v1/workspaces/{ws_id}/policy")
    def patch_policy(
        scope: Scope, ws_id: str, body: PolicyPatch, response: Response, if_match: IfMatch = None
    ) -> dict[str, Any]:
        try:
            out = svc.update_policy(scope, ws_id, body.model_dump(exclude_unset=True), if_match)
        except WorkspaceError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.get("/api/v1/workspaces/{ws_id}/audit-events")
    def audit_events(
        scope: Scope,
        ws_id: str,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
        cursor: Annotated[str | None, Query(max_length=200)] = None,
        action: Annotated[str | None, Query(max_length=80)] = None,
    ) -> dict[str, Any]:
        """Metadata only: actor, action, target and time. Event payloads stay server-side."""
        try:
            rows, more = svc.audit_events(
                scope, ws_id, limit, ops_api.decode_cursor(cursor) if cursor else None, action
            )
        except WorkspaceError as exc:
            raise _err(exc) from exc
        return {
            "events": [
                {
                    "id": e.id,
                    "actor": e.actor,
                    "action": e.action,
                    "target": e.target,
                    "at": e.created_at.isoformat(),
                }
                for e in rows
            ],
            "next_cursor": ops_api.encode_cursor(rows[-1].created_at, rows[-1].id) if more else None,
        }

    # ---------------------------------------------------------------- SSO

    def _oidc() -> OidcService:
        if oidc is None:
            raise ApiError(404, "SSO_NOT_CONFIGURED", "single sign-on is not configured")
        return oidc

    def _cookie(resp: Response, name: str, value: str, max_age: int, path: str) -> None:
        resp.set_cookie(
            name,
            value,
            max_age=max_age,
            path=path,
            httponly=True,
            secure=True,
            samesite="strict" if name == SESSION_COOKIE else "lax",
        )

    @app.get("/api/v1/auth/oidc/login")
    def oidc_login() -> Response:
        svc_ = _oidc()
        start = svc_.start()
        resp = RedirectResponse(start.redirect_url, status_code=302)
        _cookie(resp, STATE_COOKIE, start.browser_cookie, svc_.cfg.state_ttl_s, "/api/v1/auth/oidc")
        return resp

    @app.get("/api/v1/auth/oidc/callback")
    def oidc_callback(
        code: Annotated[str | None, Query(max_length=2048)] = None,
        state: Annotated[str | None, Query(max_length=256)] = None,
        error: Annotated[str | None, Query(max_length=128)] = None,
        browser: Annotated[str | None, Cookie(alias=STATE_COOKIE)] = None,
    ) -> Response:
        svc_ = _oidc()
        try:
            issued = svc_.finish(code, state, browser, error)
        except SsoError as exc:
            raise _err(exc) from exc
        resp = JSONResponse(
            {
                "principal_id": issued.principal_id,
                "csrf_token": issued.csrf_token,
                "expires_at": issued.expires_at.isoformat(),
            }
        )
        _cookie(resp, SESSION_COOKIE, issued.cookie, svc_.cfg.session_ttl_s, "/api")
        resp.delete_cookie(STATE_COOKIE, path="/api/v1/auth/oidc")
        return resp

    @app.post("/api/v1/auth/logout", status_code=204)
    def logout(scope: Scope, session: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None) -> Response:
        resp = Response(status_code=204)
        if oidc is not None and session:
            oidc.logout(session)
        resp.delete_cookie(SESSION_COOKIE, path="/api")
        return resp

    @app.post("/api/v1/sso/links", status_code=201)
    def link(scope: Scope, body: LinkBody) -> dict[str, Any]:
        try:
            return _oidc().link(scope, body.subject, body.principal_id)
        except SsoError as exc:
            raise _err(exc) from exc
