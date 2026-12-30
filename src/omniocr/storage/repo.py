"""Tenant-scoped data access. Every read and write passes through a TenantScope."""

from __future__ import annotations

from typing import Any, TypeVar

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from omniocr.domain.ids import TenantScope
from omniocr.storage.models import Base

M = TypeVar("M", bound=Base)


class TenantViolation(PermissionError):
    pass


class Repo:
    def __init__(self, session: Session, scope: TenantScope) -> None:
        self.s = session
        self.scope = scope

    def _check(self, obj: Base) -> None:
        if getattr(obj, "tenant_id", None) != self.scope.tenant_id:
            raise TenantViolation("row tenant does not match scope")
        ws = getattr(obj, "workspace_id", None)
        if ws is not None and ws != self.scope.workspace_id:
            raise TenantViolation("row workspace does not match scope")

    def add(self, obj: M) -> M:
        self._check(obj)
        self.s.add(obj)
        return obj

    def select(self, model: type[M], workspace: bool = True) -> Select[tuple[M]]:
        stmt = select(model).where(model.tenant_id == self.scope.tenant_id)  # type: ignore[attr-defined]
        if workspace and hasattr(model, "workspace_id"):
            stmt = stmt.where(model.workspace_id == self.scope.workspace_id)  # type: ignore[attr-defined]
        return stmt

    def get(self, model: type[M], obj_id: Any, workspace: bool = True) -> M | None:
        stmt = self.select(model, workspace).where(model.id == obj_id)  # type: ignore[attr-defined]
        return self.s.execute(stmt).scalar_one_or_none()

    def get_for_update(self, model: type[M], obj_id: Any) -> M | None:
        stmt = self.select(model).where(model.id == obj_id).with_for_update()  # type: ignore[attr-defined]
        return self.s.execute(stmt).scalar_one_or_none()

    def all(self, stmt: Select[tuple[M]]) -> list[M]:
        return list(self.s.execute(stmt).scalars())
