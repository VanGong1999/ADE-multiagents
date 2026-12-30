"""Relation graph revisions (FR-18): tenant-scoped, append-only.

Revision ID: 0012
Revises: 0011
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"
RLS_TABLES = ["graph_revisions"]


def upgrade() -> None:
    op.create_table(
        "graph_revisions",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("document_id", sa.String(length=40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("graph_revision", sa.Integer(), nullable=False),
        sa.Column("parent_graph_revision", sa.Integer(), nullable=True),
        sa.Column("builder", sa.String(length=40), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("graph", sa.JSON(), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("created_by", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "document_id", "revision", "graph_revision"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
        sa.CheckConstraint("graph_revision >= 1", name="graph_revision_positive"),
        sa.CheckConstraint(
            "(graph_revision = 1 AND parent_graph_revision IS NULL) "
            "OR parent_graph_revision = graph_revision - 1",
            name="graph_parent_chain",
        ),
    )
    if op.get_bind().dialect.name != "postgresql":
        op.execute("""
          CREATE TRIGGER graph_revisions_no_update BEFORE UPDATE ON graph_revisions
          BEGIN SELECT RAISE(ABORT, 'graph revisions are append-only'); END""")
        op.execute("""
          CREATE TRIGGER graph_revisions_no_delete BEFORE DELETE ON graph_revisions
          BEGIN SELECT RAISE(ABORT, 'graph revisions are append-only'); END""")
        return
    op.execute("ALTER TABLE graph_revisions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE graph_revisions FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY tenant_isolation ON graph_revisions "
        "USING (tenant_id = current_setting('app.tenant_id', true)) "
        "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
    )
    op.execute(f"GRANT SELECT, INSERT ON graph_revisions TO {APP_ROLE}")
    op.execute("""
      CREATE FUNCTION omniocr_graph_revisions_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        RAISE EXCEPTION 'graph revisions are append-only';
      END $$""")
    op.execute("""
      CREATE TRIGGER graph_revisions_frozen BEFORE UPDATE OR DELETE ON graph_revisions
      FOR EACH ROW EXECUTE FUNCTION omniocr_graph_revisions_frozen()""")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS graph_revisions_frozen ON graph_revisions")
        op.execute("DROP FUNCTION IF EXISTS omniocr_graph_revisions_frozen()")
    else:
        op.execute("DROP TRIGGER IF EXISTS graph_revisions_no_update")
        op.execute("DROP TRIGGER IF EXISTS graph_revisions_no_delete")
    op.drop_table("graph_revisions")
