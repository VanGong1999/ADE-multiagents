"""Schema registry API (FR-16.2/16.5/16.6, FR-32.3)."""

import json
import tempfile
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, File, Form, Header, Query, Response, UploadFile
from pydantic import BaseModel, Field

from omniocr.api.errors import ApiError
from omniocr.identity.service import authorize
from omniocr.intake.validate import MediaRejected, validate_media
from omniocr.schema.compiler import MAX_SCHEMA_BYTES, SchemaError, compile_schema
from omniocr.schema.drafts import DraftError, from_acroform, from_example, from_field_names
from omniocr.schema.registry import RegistryError, SchemaRegistry
from omniocr.schema.templates import TEMPLATES

_STATUS = {
    "NOT_FOUND": 404,
    "IMMUTABLE": 409,
    "STALE_DRAFT": 409,
    "BREAKING_CHANGE": 409,
    "INVALID_STATE": 409,
    "PRECONDITION_FAILED": 412,
}
MAX_ACROFORM_BYTES = 20 << 20


class DraftBody(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    document: dict[str, Any] | None = None
    template: str | None = None
    example: dict[str, Any] | None = None
    field_names: list[str] | None = Field(default=None, max_length=300)


class PublishBody(BaseModel):
    allow_breaking: bool = False


def _err(exc: Exception) -> ApiError:
    if isinstance(exc, RegistryError):
        return ApiError(_STATUS.get(exc.code, 422), exc.code, exc.detail or exc.code, details=exc.data)
    if isinstance(exc, SchemaError):
        return ApiError(422, "SCHEMA_INVALID", exc.message, details={"path": exc.path})
    return ApiError(422, "DRAFT_INVALID", str(exc)[:300])


def register(app: FastAPI, registry: SchemaRegistry, Scope: Any) -> None:  # noqa: N803 - dependency alias
    @app.get("/api/v1/schemas/templates")
    def templates(scope: Scope) -> dict[str, Any]:
        authorize(scope, "schemas:read")
        return {"templates": [{"name": k, "document": v} for k, v in TEMPLATES.items()]}

    @app.post("/api/v1/schemas/validate")
    def validate(scope: Scope, body: dict[str, Any]) -> dict[str, Any]:
        authorize(scope, "schemas:read")
        if len(json.dumps(body)) > MAX_SCHEMA_BYTES:
            raise ApiError(413, "SCHEMA_TOO_LARGE", "schema document too large")
        try:
            c = compile_schema(body)
        except SchemaError as exc:
            raise _err(exc) from exc
        return {
            "digest": c.digest,
            "fields": [
                {"path": f.path, "type": f.type, "required": f.required, "nullable": f.nullable}
                for f in c.fields
            ],
            "standard_schema": c.standard_schema(),
        }

    @app.post("/api/v1/schemas", status_code=201)
    def create(scope: Scope, body: DraftBody, response: Response) -> dict[str, Any]:
        given = [x for x in (body.document, body.template, body.example, body.field_names) if x is not None]
        if len(given) != 1:
            raise ApiError(
                422, "INVALID_DRAFT", "give exactly one of document, template, example, field_names"
            )
        try:
            if body.template is not None:
                out = registry.create_from_template(scope, body.name, body.template)
            elif body.document is not None:
                out = registry.create_draft(scope, body.name, body.document)
            elif body.example is not None:
                c, origin = from_example(body.name, body.example)
                out = registry.create_draft(scope, body.name, c.source, origin)
            else:
                c, origin = from_field_names(body.name, body.field_names or [])
                out = registry.create_draft(scope, body.name, c.source, origin)
        except (RegistryError, SchemaError, DraftError) as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out

    @app.post("/api/v1/schemas/drafts/acroform", status_code=201)
    def from_pdf_form(
        scope: Scope,
        response: Response,
        name: Annotated[str, Form(pattern=r"^[a-z][a-z0-9_]{0,63}$")],
        file: Annotated[UploadFile, File()],
    ) -> dict[str, Any]:
        authorize(scope, "schemas:write")
        data = file.file.read(MAX_ACROFORM_BYTES + 1)
        if len(data) > MAX_ACROFORM_BYTES:
            raise ApiError(413, "FILE_TOO_LARGE", "form PDF too large")
        try:
            if validate_media(file.filename or "form.pdf", data[:32]) != "application/pdf":
                raise ApiError(415, "UNSUPPORTED_MEDIA", "AcroForm drafts need a PDF")
        except MediaRejected as exc:
            raise ApiError(415, exc.code, str(exc)) from exc
        with tempfile.TemporaryDirectory(prefix="omniocr-form-") as d:
            p = Path(d) / "form.pdf"
            p.write_bytes(data)
            try:
                c, origin = from_acroform(name, p)
                out = registry.create_draft(scope, name, c.source, origin)
            except (RegistryError, SchemaError, DraftError) as exc:
                raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out

    @app.get("/api/v1/schemas")
    def list_(scope: Scope, name: Annotated[str | None, Query(max_length=64)] = None) -> dict[str, Any]:
        return {"schemas": registry.list(scope, name)}

    @app.get("/api/v1/schemas/{schema_id}")
    def get(scope: Scope, schema_id: str, response: Response) -> dict[str, Any]:
        try:
            out = registry.get(scope, schema_id)
        except RegistryError as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out

    @app.put("/api/v1/schemas/{schema_id}")
    def update(
        scope: Scope,
        schema_id: str,
        document: dict[str, Any],
        response: Response,
        if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    ) -> dict[str, Any]:
        try:
            out = registry.update_draft(scope, schema_id, document, if_match)
        except (RegistryError, SchemaError) as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["digest"]}"'
        return out

    @app.get("/api/v1/schemas/{schema_id}/preview")
    def preview(scope: Scope, schema_id: str) -> dict[str, Any]:
        try:
            return registry.preview(scope, schema_id)
        except RegistryError as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/schemas/{schema_id}/diff")
    def compare(
        scope: Scope, schema_id: str, against: Annotated[str, Query(max_length=40)]
    ) -> dict[str, Any]:
        try:
            return registry.compare(scope, against, schema_id)
        except RegistryError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/schemas/{schema_id}/publish")
    def publish(scope: Scope, schema_id: str, body: PublishBody | None = None) -> dict[str, Any]:
        try:
            return registry.publish(scope, schema_id, bool(body and body.allow_breaking))
        except RegistryError as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/schemas/{schema_id}/archive")
    def archive(scope: Scope, schema_id: str) -> dict[str, Any]:
        try:
            return registry.archive(scope, schema_id)
        except RegistryError as exc:
            raise _err(exc) from exc
