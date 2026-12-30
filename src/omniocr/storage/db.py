"""Engine/session factory, migrations and tenant-scoped transactions."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from omniocr.domain.ids import TenantScope

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def make_engine(dsn: str) -> Engine:
    if dsn.startswith("sqlite"):
        eng = create_engine(dsn, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(eng, "connect")
        def _pragmas(dbapi_conn, _rec):  # type: ignore[no-untyped-def]
            # pysqlite begins transactions lazily; take the write lock up-front (BEGIN IMMEDIATE)
            # so concurrent claimers serialise instead of failing on lock upgrade.
            dbapi_conn.isolation_level = None
            dbapi_conn.create_function("unicode_lower", 1, str.lower, deterministic=True)
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        @event.listens_for(eng, "begin")
        def _begin(conn):  # type: ignore[no-untyped-def]
            conn.exec_driver_sql("BEGIN IMMEDIATE")

        return eng
    return create_engine(dsn, pool_pre_ping=True, pool_size=5, max_overflow=5)


def is_pg(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


class SchemaSkewError(RuntimeError):
    """The database carries a schema revision this code does not know (newer code ran against it, or a
    foreign schema). Startup refuses instead of guessing; recovery is a restore or a downgrade by the
    operator with the newer code."""

    code = "SCHEMA_AHEAD"


def _config(dsn: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", dsn.replace("%", "%%"))
    return cfg


def schema_status(dsn: str) -> dict[str, object]:
    script = ScriptDirectory.from_config(_config(dsn))
    eng = make_engine(dsn)
    try:
        with eng.connect() as conn:
            current = MigrationContext.configure(conn).get_current_heads()
    finally:
        eng.dispose()
    head = script.get_current_head()
    known = {r.revision for r in script.walk_revisions()}
    unknown = sorted(set(current) - known)
    state = "ahead" if unknown else "empty" if not current else "current" if current == (head,) else "behind"
    return {"current": list(current), "head": head, "state": state, "unknown": unknown}


def migrate(dsn: str) -> None:
    status = schema_status(dsn)
    if status["state"] == "ahead":
        raise SchemaSkewError(
            f"database revision {status['unknown']} is newer than code head {status['head']}"
        )
    command.upgrade(_config(dsn), "head")


class Database:
    def __init__(self, dsn: str, app_role: str | None = None) -> None:
        self.dsn = dsn
        self.engine = make_engine(dsn)
        self.app_role = app_role
        self._factory = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def tenant_session(self, scope: TenantScope) -> Iterator[Session]:
        """Transaction bound to one tenant. On PostgreSQL RLS enforces it via SET LOCAL."""
        with self._factory() as s, s.begin():
            if is_pg(self.engine):
                if self.app_role:
                    s.execute(text(f"SET LOCAL ROLE {self.app_role}"))
                s.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": scope.tenant_id})
            yield s

    @contextmanager
    def maintenance_session(self, tenant_id: str) -> Iterator[Session]:
        """Owner-role transaction bound to one tenant, for lifecycle purge only. It keeps tenant isolation
        (RLS still filters by ``app.tenant_id``) but is not the application role, which is what the
        append-only tables require before they accept the one-way purge transition."""
        with self._factory() as s, s.begin():
            if is_pg(self.engine):
                s.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant_id})
            yield s

    @contextmanager
    def system_session(self) -> Iterator[Session]:
        """Transaction without tenant context (bootstrap, dispatcher tenant listing)."""
        with self._factory() as s, s.begin():
            yield s

    def dispose(self) -> None:
        self.engine.dispose()
