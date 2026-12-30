"""PostgreSQL row-level security, app role grants and dispatcher helper (no-op on SQLite).

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = [
    "tenants",
    "workspaces",
    "principals",
    "api_keys",
    "artifacts",
    "documents",
    "jobs",
    "pages",
    "work_items",
    "job_events",
    "outbox",
    "budget_ledger",
    "candidates",
    "revisions",
    "review_items",
    "exports",
    "plan_revisions",
    "tool_calls",
    "context_manifests",
    "audit_events",
]
APP_ROLE = "omniocr_app"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"""DO $$BEGIN
      IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='{APP_ROLE}') THEN
        CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
      END IF; END$$""")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    for t in TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} "
            f"USING (tenant_id = current_setting('app.tenant_id', true)) "
            f"WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {t} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {APP_ROLE}")
    # Dispatcher needs the set of tenants with runnable work without reading any tenant row.
    op.execute("""
      CREATE FUNCTION omniocr_ready_tenants(now_ts timestamptz) RETURNS SETOF varchar
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
        SELECT DISTINCT tenant_id FROM work_items
        WHERE (status = 'ready' AND available_at <= now_ts)
           OR (status = 'running' AND lease_expires_at < now_ts)
      $$""")
    op.execute("REVOKE ALL ON FUNCTION omniocr_ready_tenants(timestamptz) FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION omniocr_ready_tenants(timestamptz) TO {APP_ROLE}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS omniocr_ready_tenants(timestamptz)")
    for t in TABLES:
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {t}")
        op.execute(f"ALTER TABLE {t} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} DISABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON {t} FROM {APP_ROLE}")
