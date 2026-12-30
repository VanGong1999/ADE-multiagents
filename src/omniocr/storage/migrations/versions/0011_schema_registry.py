"""Schema registry (FR-16.2): versioned, tenant-scoped, published versions immutable.

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"
RLS_TABLES = ["schemas"]


def upgrade() -> None:
    op.create_table(
        "schemas",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("origin", sa.JSON(), nullable=True),
        sa.Column("diff", sa.JSON(), nullable=True),
        sa.Column("created_by", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_by", sa.String(length=40), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "workspace_id", "name", "version"),
        sa.ForeignKeyConstraint(["tenant_id", "workspace_id"], ["workspaces.tenant_id", "workspaces.id"]),
        sa.CheckConstraint("status IN ('draft', 'published', 'archived')", name="status"),
    )
    if op.get_bind().dialect.name != "postgresql":
        op.execute("""
          CREATE TRIGGER schemas_frozen BEFORE UPDATE ON schemas
          WHEN OLD.status != 'draft' AND (NEW.document IS NOT OLD.document OR NEW.digest != OLD.digest
               OR NEW.name != OLD.name OR NEW.version != OLD.version OR NEW.tenant_id != OLD.tenant_id
               OR NEW.status = 'draft' OR (OLD.status = 'archived' AND NEW.status != 'archived'))
          BEGIN SELECT RAISE(ABORT, 'published schema versions are immutable'); END""")
        op.execute("""
          CREATE TRIGGER schemas_no_delete BEFORE DELETE ON schemas WHEN OLD.status != 'draft'
          BEGIN SELECT RAISE(ABORT, 'published schema versions are immutable'); END""")
        return
    op.execute("ALTER TABLE schemas ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE schemas FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON schemas "
        "USING (tenant_id = current_setting('app.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON schemas TO {APP_ROLE}")
    op.execute("""
      CREATE FUNCTION omniocr_schemas_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP = 'DELETE' THEN
          IF OLD.status <> 'draft' THEN
            RAISE EXCEPTION 'published schema versions are immutable';
          END IF;
          RETURN OLD;
        END IF;
        IF OLD.status <> 'draft' AND (
             NEW.document::text IS DISTINCT FROM OLD.document::text OR NEW.digest <> OLD.digest
             OR NEW.name <> OLD.name OR NEW.version <> OLD.version OR NEW.tenant_id <> OLD.tenant_id
             OR NEW.status = 'draft' OR (OLD.status = 'archived' AND NEW.status <> 'archived')) THEN
          RAISE EXCEPTION 'published schema versions are immutable';
        END IF;
        RETURN NEW;
      END $$""")
    op.execute("""
      CREATE TRIGGER schemas_frozen BEFORE UPDATE OR DELETE ON schemas
      FOR EACH ROW EXECUTE FUNCTION omniocr_schemas_frozen()""")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS schemas_frozen ON schemas")
        op.execute("DROP FUNCTION IF EXISTS omniocr_schemas_frozen()")
    else:
        op.execute("DROP TRIGGER IF EXISTS schemas_frozen")
        op.execute("DROP TRIGGER IF EXISTS schemas_no_delete")
    op.drop_table("schemas")
