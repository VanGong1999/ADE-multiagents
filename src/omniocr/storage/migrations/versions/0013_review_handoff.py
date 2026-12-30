"""Review handoff (FR-37.3, FR-38.5): versioned review items, evidence receipts, append-only decisions,
and exports keyed by the review state they include.

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"
RLS_TABLES = ["evidence_receipts", "review_decisions"]


def upgrade() -> None:
    with op.batch_alter_table("review_items") as b:
        b.add_column(sa.Column("target", sa.String(length=240), nullable=True))
        b.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("assigned_to", sa.String(length=40), nullable=True))
    with op.batch_alter_table("exports") as b:
        b.add_column(sa.Column("review_seq", sa.Integer(), nullable=False, server_default="0"))
        b.drop_constraint("uq_exports_tenant_id_job_id_revision_format", type_="unique")
        b.create_unique_constraint(
            "uq_exports_tenant_id_job_id_revision_format_review_seq",
            ["tenant_id", "job_id", "revision", "format", "review_seq"],
        )
    op.create_table(
        "evidence_receipts",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("principal_id", sa.String(length=40), nullable=False),
        sa.Column("document_id", sa.String(length=40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("review_item_id", sa.String(length=40), nullable=True),
        sa.Column("item_version", sa.Integer(), nullable=True),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.Column("handles", sa.JSON(), nullable=False),
        sa.Column("coverage", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
    )
    op.create_table(
        "review_decisions",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("tenant_id", sa.String(length=40), nullable=False),
        sa.Column("workspace_id", sa.String(length=40), nullable=False),
        sa.Column("review_item_id", sa.String(length=40), nullable=False),
        sa.Column("document_id", sa.String(length=40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("item_version", sa.Integer(), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("target", sa.String(length=240), nullable=True),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column("decided_by", sa.String(length=40), nullable=False),
        sa.Column("receipt_id", sa.String(length=40), nullable=False),
        sa.Column("invalidated", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "review_item_id", "item_version"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
        sa.CheckConstraint("decision IN ('accept', 'correct', 'reject')", name="review_decision_kind"),
    )
    if op.get_bind().dialect.name != "postgresql":
        for t in RLS_TABLES:
            op.execute(f"""
              CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} are append-only'); END""")
            op.execute(f"""
              CREATE TRIGGER {t}_no_delete BEFORE DELETE ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} are append-only'); END""")
        return
    op.execute("""
      CREATE FUNCTION omniocr_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        RAISE EXCEPTION '% rows are append-only', TG_TABLE_NAME;
      END $$""")
    for t in RLS_TABLES:
        op.execute(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {t} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {t} "
            "USING (tenant_id = current_setting('app.tenant_id', true)) "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
        )
        op.execute(f"GRANT SELECT, INSERT ON {t} TO {APP_ROLE}")
        op.execute(f"""
          CREATE TRIGGER {t}_frozen BEFORE UPDATE OR DELETE ON {t}
          FOR EACH ROW EXECUTE FUNCTION omniocr_append_only()""")


def downgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    for t in RLS_TABLES:
        if pg:
            op.execute(f"DROP TRIGGER IF EXISTS {t}_frozen ON {t}")
        else:
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_update")
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_delete")
        op.drop_table(t)
    if pg:
        op.execute("DROP FUNCTION IF EXISTS omniocr_append_only()")
    with op.batch_alter_table("exports") as b:
        b.drop_constraint("uq_exports_tenant_id_job_id_revision_format_review_seq", type_="unique")
        b.create_unique_constraint(
            "uq_exports_tenant_id_job_id_revision_format", ["tenant_id", "job_id", "revision", "format"]
        )
        b.drop_column("review_seq")
    with op.batch_alter_table("review_items") as b:
        b.drop_column("assigned_to")
        b.drop_column("version")
        b.drop_column("target")
