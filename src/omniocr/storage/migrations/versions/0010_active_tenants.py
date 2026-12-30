"""Watchdog tenant listing (FR-27.4): tenants with active jobs, without reading any tenant row.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("""
      CREATE FUNCTION omniocr_active_tenants() RETURNS SETOF varchar
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
        SELECT DISTINCT tenant_id FROM jobs WHERE status IN ('queued', 'running')
      $$""")
    op.execute("REVOKE ALL ON FUNCTION omniocr_active_tenants() FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION omniocr_active_tenants() TO {APP_ROLE}")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP FUNCTION IF EXISTS omniocr_active_tenants()")
