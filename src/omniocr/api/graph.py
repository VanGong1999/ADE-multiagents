"""Relation graph API (FR-18.1, FR-18.7): read, bounded neighbourhood, export, reviewed edits."""

from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, Query, Response

from omniocr.api.errors import ApiError
from omniocr.relations.store import EditBody, GraphStore, StoreError


def _err(exc: StoreError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.detail or exc.code)


def register(app: FastAPI, store: GraphStore, Scope: Any) -> None:  # noqa: N803 - dependency alias
    Rev = Annotated[int | None, Query(ge=1)]

    @app.get("/api/v1/documents/{document_id}/graph")
    def get_graph(
        scope: Scope,
        document_id: str,
        response: Response,
        revision: Rev = None,
        projection: Literal["full", "tables"] = "full",
    ) -> dict[str, Any]:
        try:
            out = store.get(scope, document_id, revision, tables_only=projection == "tables")
        except StoreError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out

    @app.get("/api/v1/documents/{document_id}/graph/neighbourhood")
    def neighbourhood(
        scope: Scope,
        document_id: str,
        node: Annotated[str, Query(min_length=1, max_length=300)],
        depth: Annotated[int, Query(ge=0, le=4)] = 1,
        kinds: Annotated[str | None, Query(max_length=200, pattern=r"^[a-z_,]+$")] = None,
        limit: Annotated[int, Query(ge=1, le=2000)] = 200,
        revision: Rev = None,
    ) -> dict[str, Any]:
        wanted = set(kinds.split(",")) - {""} if kinds else None
        try:
            return store.subgraph(scope, document_id, revision, node, depth, wanted, limit)
        except StoreError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/documents/{document_id}/graph/export")
    def export(
        scope: Scope,
        document_id: str,
        format: Annotated[str, Query(pattern=r"^(json|graphml)$")] = "json",
        revision: Rev = None,
    ) -> Response:
        try:
            body, digest = store.export(scope, document_id, revision, format)
        except StoreError as exc:
            raise _err(exc) from exc
        media = "application/graphml+xml" if format == "graphml" else "application/json"
        return Response(
            content=body.encode(),
            media_type=media,
            headers={
                "ETag": f'"{digest}"',
                "Content-Disposition": f'attachment; filename="{document_id}.graph.{format}"',
            },
        )

    @app.post("/api/v1/documents/{document_id}/graph/edits", status_code=201)
    def edit(
        scope: Scope,
        document_id: str,
        body: EditBody,
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
        revision: Rev = None,
    ) -> dict[str, Any]:
        try:
            out = store.edit(scope, document_id, revision, if_match, body)
        except StoreError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out
