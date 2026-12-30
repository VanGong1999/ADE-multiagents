"""Memory, skill release and experience-case API (FR-29.2-29.4, FR-30.3-30.5)."""

from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from omniocr.agent_runtime.skill_releases import SkillGovernanceError, SkillReleaseService, job_context
from omniocr.api.errors import ApiError
from omniocr.intake.lifecycle import LifecycleError
from omniocr.memory.cases import CaseService
from omniocr.memory.service import KINDS, MemoryService, MemoryStoreError
from omniocr.storage.db import Database

IfMatch = Annotated[str | None, Header(alias="If-Match")]


class MemoryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(max_length=32)
    value: dict[str, Any]
    applicability: dict[str, Any] = Field(default_factory=dict)
    source_refs: list[dict[str, Any]] = Field(max_length=10)
    expires_in_days: int | None = None
    revises: str | None = Field(default=None, max_length=40)


class PublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    supersedes: str | None = Field(default=None, max_length=40)


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=2, max_length=200)


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    facts: dict[str, str] = Field(max_length=5)
    kinds: list[Literal["field_alias", "classification_note", "workspace_preference"]] | None = None
    k: int = Field(default=5, ge=1, le=20)


class ReleaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_id: str = Field(max_length=64)
    version: int = Field(ge=1, le=9999)


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acknowledge_expansion: bool = False


class CaseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_bucket: str = Field(max_length=64)
    source_kind: str = Field(max_length=24)
    source_group: str = Field(max_length=64)
    symptom: str = Field(max_length=64)
    expected_behavior: str | None = Field(default=None, max_length=300)
    review_ref: str | None = Field(default=None, max_length=80)


class TransitionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: str = Field(max_length=20)
    trace_ref: str | None = Field(default=None, max_length=40)
    root_cause: str | None = Field(default=None, max_length=64)
    fixture_ref: str | None = Field(default=None, max_length=120)
    candidate_fix: dict[str, Any] | None = None
    rerun: dict[str, Any] | None = None
    scope: str | None = Field(default=None, max_length=20)
    reason: str | None = Field(default=None, max_length=64)


def _err(exc: MemoryStoreError | SkillGovernanceError | LifecycleError) -> ApiError:
    extra = getattr(exc, "extra", None)
    return ApiError(exc.status, exc.code, exc.detail or exc.code, exc.status == 503, extra)


def register(
    app: FastAPI,
    db: Database,
    memory: MemoryService,
    releases: SkillReleaseService,
    cases: CaseService,
    Scope: Any,  # noqa: N803 - dependency alias
) -> None:
    errors = (MemoryStoreError, SkillGovernanceError, LifecycleError)

    # ---------------------------------------------------------------- memory

    @app.get("/api/v1/memory")
    def list_memory(
        scope: Scope, status: Annotated[str | None, Query(max_length=16)] = None
    ) -> dict[str, Any]:
        return {"entries": memory.list(scope, status)}

    @app.post("/api/v1/memory", status_code=201)
    def propose_memory(scope: Scope, body: MemoryBody) -> dict[str, Any]:
        try:
            return memory.propose(
                scope,
                body.kind,
                body.value,
                body.applicability,
                body.source_refs,
                expires_in_days=body.expires_in_days,
                revises=body.revises,
            )
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/memory/search")
    def search_memory(scope: Scope, body: SearchBody) -> dict[str, Any]:
        return memory.search(scope, body.facts, tuple(body.kinds or KINDS), body.k)

    @app.post("/api/v1/memory/{entry_id}/approve")
    def approve_memory(scope: Scope, entry_id: str) -> dict[str, Any]:
        try:
            return memory.approve(scope, entry_id)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/memory/{entry_id}/publish")
    def publish_memory(scope: Scope, entry_id: str, body: PublishBody) -> dict[str, Any]:
        try:
            return memory.publish(scope, entry_id, body.supersedes)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/memory/{entry_id}/revoke")
    def revoke_memory(scope: Scope, entry_id: str, body: ReasonBody) -> dict[str, Any]:
        try:
            return memory.revoke(scope, entry_id, body.reason)
        except errors as exc:
            raise _err(exc) from exc

    @app.delete("/api/v1/memory/{entry_id}")
    def delete_memory(scope: Scope, entry_id: str) -> dict[str, Any]:
        try:
            return memory.delete(scope, entry_id)
        except errors as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/memory/{entry_id}/dependents")
    def memory_dependents(scope: Scope, entry_id: str) -> dict[str, Any]:
        try:
            return memory.dependents(scope, entry_id)
        except errors as exc:
            raise _err(exc) from exc

    # ---------------------------------------------------------------- skills

    @app.get("/api/v1/skills")
    def skills_overview(scope: Scope) -> dict[str, Any]:
        return releases.overview(scope)

    @app.post("/api/v1/skills/releases", status_code=201)
    def register_release(scope: Scope, body: ReleaseBody) -> dict[str, Any]:
        try:
            return releases.register(scope, body.skill_id, body.version)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/skills/releases/{release_id}/approve")
    def approve_release(scope: Scope, release_id: str, body: ApproveBody) -> dict[str, Any]:
        try:
            return releases.approve(scope, release_id, body.acknowledge_expansion)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/skills/releases/{release_id}/activate")
    def activate_release(scope: Scope, release_id: str) -> dict[str, Any]:
        try:
            return releases.activate(scope, release_id)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/skills/releases/{release_id}/revoke")
    def revoke_release(scope: Scope, release_id: str, body: ReasonBody) -> dict[str, Any]:
        try:
            return releases.revoke(scope, release_id, body.reason)
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/skills/{skill_id}/rollback")
    def rollback_skill(scope: Scope, skill_id: str) -> dict[str, Any]:
        try:
            return releases.rollback(scope, skill_id)
        except errors as exc:
            raise _err(exc) from exc

    @app.get("/api/v1/jobs/{job_id}/context")
    def job_context_view(scope: Scope, job_id: str) -> dict[str, Any]:
        try:
            return job_context(db, scope, job_id)
        except errors as exc:
            raise _err(exc) from exc

    # ---------------------------------------------------------------- cases

    @app.get("/api/v1/cases")
    def list_cases(
        scope: Scope, status: Annotated[str | None, Query(max_length=20)] = None
    ) -> dict[str, Any]:
        return {"cases": cases.list(scope, status)}

    @app.post("/api/v1/cases", status_code=201)
    def collect_case(scope: Scope, body: CaseBody) -> dict[str, Any]:
        try:
            return cases.collect(scope, body.model_dump(exclude_none=True))
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/api/v1/cases/{case_id}/transitions")
    def transition_case(
        scope: Scope, case_id: str, body: TransitionBody, response: Response, if_match: IfMatch = None
    ) -> dict[str, Any]:
        try:
            out = cases.advance(scope, case_id, body.to, body.model_dump(exclude_none=True), if_match)
        except errors as exc:
            raise _err(exc) from exc
        response.headers["ETag"] = f'"{out["etag"]}"'
        return out

    @app.post("/api/v1/cases/consolidate")
    def consolidate_cases(scope: Scope) -> dict[str, Any]:
        return cases.consolidate(scope)
