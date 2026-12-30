"""Session introspection for the workbench and the static mount of the built web app (FR-23, FR-34)."""

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from omniocr.config import REPO_ROOT
from omniocr.identity.service import PERMISSIONS

WEB_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
    "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)


def web_dist() -> Path | None:
    configured = os.environ.get("OMNIOCR_WEB_DIST")
    path = Path(configured) if configured else REPO_ROOT / "web" / "dist"
    return path if (path / "index.html").is_file() else None


def register(app: FastAPI, Scope: Any) -> None:  # noqa: N803 - dependency alias
    @app.get("/api/v1/me")
    def me(scope: Scope) -> dict[str, Any]:
        # Display hints only; every effect is authorized again by the server.
        roles = set(scope.roles)
        allowed = sorted(p for p, r in PERMISSIONS.items() if "admin" in roles or r & roles)
        cred = scope.credential_id or ""
        return {
            "principal_id": scope.principal_id,
            "tenant_id": scope.tenant_id,
            "workspace_id": scope.workspace_id,
            "roles": sorted(roles),
            "permissions": allowed,
            "credential": "sso" if cred.startswith("sso:") else "api_key",
        }

    dist = web_dist()
    if dist is None:
        return

    @app.middleware("http")
    async def _web_csp(request: Request, call_next):  # type: ignore[no-untyped-def]
        resp: Response = await call_next(request)
        if request.url.path == "/app" or request.url.path.startswith("/app/"):
            resp.headers["Content-Security-Policy"] = WEB_CSP
            resp.headers["X-Frame-Options"] = "DENY"
        return resp

    @app.get("/app", include_in_schema=False)
    def app_root() -> RedirectResponse:
        return RedirectResponse("/app/", status_code=307)

    @app.get("/app/", include_in_schema=False)
    def app_index() -> FileResponse:
        return FileResponse(dist / "index.html", media_type="text/html")

    app.mount("/app/assets", StaticFiles(directory=dist / "assets", check_dir=False), name="web-assets")
    app.mount("/app/demo", StaticFiles(directory=dist / "demo", check_dir=False), name="web-demo")
