"""Lifecycle (FR-22.4): legal holds, physical purge markers and the deletion-ledger watermark.

Append-only tables gain exactly one permitted update: the purge transition (``purged_at`` from NULL to a
timestamp), and on PostgreSQL only for a role other than the application role. Every other update or
delete still aborts.

Revision ID: 0014
Revises: 0013
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

APP_ROLE = "omniocr_app"
PURGE_COLUMNS = [
    "artifacts",
    "revisions",
    "candidates",
    "evidence_receipts",
    "review_decisions",
    "graph_revisions",
]
FROZEN = {
    "evidence_receipts": ("evidence_receipts_frozen", "omniocr_append_only"),
    "review_decisions": ("review_decisions_frozen", "omniocr_append_only"),
    "graph_revisions": ("graph_revisions_frozen", "omniocr_graph_revisions_frozen"),
}


def upgrade() -> None:
    with op.batch_alter_table("documents") as b:
        b.add_column(sa.Column("legal_hold", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("hold_reason", sa.String(length=200), nullable=True))
        b.add_column(sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    for t in PURGE_COLUMNS:
        with op.batch_alter_table(t) as b:
            b.add_column(sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "lifecycle_state",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("applied_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chain_head", sa.String(length=64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    if op.get_bind().dialect.name != "postgresql":
        for t in FROZEN:
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_update")
            op.execute(f"""
              CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t}
              WHEN NOT (OLD.purged_at IS NULL AND NEW.purged_at IS NOT NULL AND NEW.id = OLD.id)
              BEGIN SELECT RAISE(ABORT, '{t} are append-only'); END""")
        return
    op.execute(f"""
      CREATE FUNCTION omniocr_purge_only() RETURNS trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF TG_OP = 'UPDATE' AND OLD.purged_at IS NULL AND NEW.purged_at IS NOT NULL
           AND NEW.id = OLD.id AND current_user <> '{APP_ROLE}' THEN
          RETURN NEW;
        END IF;
        RAISE EXCEPTION '% rows are append-only', TG_TABLE_NAME;
      END $$""")
    for t, (trigger, _) in FROZEN.items():
        op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {t}")
        op.execute(f"""
          CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {t}
          FOR EACH ROW EXECUTE FUNCTION omniocr_purge_only()""")
    op.execute("""
      CREATE FUNCTION omniocr_purge_candidates(cutoff timestamptz)
      RETURNS TABLE(tenant_id varchar, document_id varchar)
      LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
        SELECT tenant_id, id FROM documents
        WHERE deleted_at IS NOT NULL AND deleted_at <= cutoff AND purged_at IS NULL AND NOT legal_hold
        ORDER BY deleted_at, id
      $$""")
    op.execute("REVOKE ALL ON FUNCTION omniocr_purge_candidates(timestamptz) FROM PUBLIC")
    op.execute(f"REVOKE ALL ON lifecycle_state FROM {APP_ROLE}")


def downgrade() -> None:
    pg = op.get_bind().dialect.name == "postgresql"
    if pg:
        op.execute("DROP FUNCTION IF EXISTS omniocr_purge_candidates(timestamptz)")
        for t, (trigger, fn) in FROZEN.items():
            op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {t}")
            op.execute(f"""
              CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {t}
              FOR EACH ROW EXECUTE FUNCTION {fn}()""")
        op.execute("DROP FUNCTION IF EXISTS omniocr_purge_only()")
    else:
        for t in FROZEN:
            op.execute(f"DROP TRIGGER IF EXISTS {t}_no_update")
            op.execute(f"""
              CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t}
              BEGIN SELECT RAISE(ABORT, '{t} are append-only'); END""")
    op.drop_table("lifecycle_state")
    for t in reversed(PURGE_COLUMNS):
        with op.batch_alter_table(t) as b:
            b.drop_column("purged_at")
    with op.batch_alter_table("documents") as b:
        b.drop_column("purged_at")
        b.drop_column("hold_reason")
        b.drop_column("legal_hold")
