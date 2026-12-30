from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import ProgrammingError

from omniocr.storage.db import MIGRATIONS_DIR, Database, migrate
from omniocr.storage.models import SYSTEM_TABLES, TENANT_TABLES, Base

pytestmark = pytest.mark.integration


def test_migrations_match_models(db: Database) -> None:
    insp = inspect(db.engine)
    tables = set(insp.get_table_names()) - {"alembic_version"}
    assert tables == set(Base.metadata.tables)
    for name, table in Base.metadata.tables.items():
        assert {c["name"] for c in insp.get_columns(name)} == {c.name for c in table.columns}, name


def test_every_table_has_tenant_column_and_rls_list_is_complete() -> None:
    assert {"egress_quota", "kill_switches", "lifecycle_state"} == SYSTEM_TABLES
    for name, table in Base.metadata.tables.items():
        assert ("tenant_id" in table.columns) is (name not in SYSTEM_TABLES), name
    covered: set[str] = set()
    for path in sorted((MIGRATIONS_DIR / "versions").glob("0*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        covered |= set(getattr(mod, "TABLES", [])) | set(getattr(mod, "RLS_TABLES", []))
    assert covered == set(TENANT_TABLES)


def test_pg_catalog_has_forced_rls_on_every_tenant_table(db: Database) -> None:
    if db.engine.dialect.name != "postgresql":
        pytest.skip("row-level security is PostgreSQL-only")
    with db.engine.connect() as c:
        rows = c.execute(
            text(
                "SELECT relname FROM pg_class WHERE relrowsecurity AND relforcerowsecurity AND relkind = 'r'"
            )
        ).scalars()
        assert set(TENANT_TABLES) <= set(rows)


def test_migrate_is_idempotent(tmp_path: Path) -> None:
    dsn = f"sqlite:///{tmp_path / 'x.db'}"
    migrate(dsn)
    migrate(dsn)


def test_app_role_cannot_touch_system_tables(db: Database) -> None:
    if db.engine.dialect.name != "postgresql":
        pytest.skip("role grants are PostgreSQL-only")
    with db.engine.connect() as c, c.begin():
        c.execute(text("SET LOCAL ROLE omniocr_app"))
        with pytest.raises(ProgrammingError, match="permission denied"):
            c.execute(text("SELECT count(*) FROM egress_quota"))
