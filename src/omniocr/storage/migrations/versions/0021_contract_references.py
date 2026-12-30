"""Independent, revision-bound human references for development scoring."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None
RLS_TABLES = ["contract_ballots"]


def upgrade() -> None:
    op.create_table(
        "contract_ballots",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("tenant_id", sa.String(40), nullable=False),
        sa.Column("workspace_id", sa.String(40), nullable=False),
        sa.Column("document_id", sa.String(40), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("revision_sha256", sa.String(64), nullable=False),
        sa.Column("principal_id", sa.String(40), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("answers", sa.JSON(), nullable=False),
        sa.Column("score", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "revision"],
            ["revisions.tenant_id", "revisions.document_id", "revisions.revision"],
        ),
        sa.UniqueConstraint("tenant_id", "document_id", "position"),
        sa.UniqueConstraint("tenant_id", "document_id", "principal_id"),
        sa.CheckConstraint("position BETWEEN 1 AND 3 AND revision = 1", name="contract_ballot_round"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE contract_ballots ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE contract_ballots FORCE ROW LEVEL SECURITY")
        op.execute("""CREATE POLICY tenant_isolation ON contract_ballots
            USING (tenant_id = current_setting('app.tenant_id', true))
            WITH CHECK (tenant_id = current_setting('app.tenant_id', true))""")
        op.execute("GRANT SELECT, INSERT ON contract_ballots TO omniocr_app")
        op.execute("""CREATE TRIGGER contract_ballots_frozen BEFORE UPDATE OR DELETE ON contract_ballots
            FOR EACH ROW EXECUTE FUNCTION omniocr_purge_only()""")
    else:
        op.execute("""CREATE TRIGGER contract_ballots_frozen BEFORE UPDATE ON contract_ballots
            WHEN NOT (OLD.purged_at IS NULL AND NEW.purged_at IS NOT NULL AND OLD.id = NEW.id
                AND NEW.answers='{}' AND NEW.score='{}')
            BEGIN SELECT RAISE(ABORT,'contract ballots are append-only'); END""")
        op.execute("""CREATE TRIGGER contract_ballots_no_delete BEFORE DELETE ON contract_ballots
            BEGIN SELECT RAISE(ABORT,'contract ballots are append-only'); END""")


def downgrade() -> None:
    op.drop_table("contract_ballots")
