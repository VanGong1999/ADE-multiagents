"""Reconcile the two published 0020 schemas while preserving existing reviews."""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The workbench's 0020 added number_index instead of the mainline note.
    inspector = sa.inspect(op.get_bind())
    for table, column, size in (
        ("review_decisions", "note", 500),
        ("review_items", "number_index", 16),
    ):
        if column not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, sa.Column(column, sa.String(size), nullable=True))


def downgrade() -> None:
    op.drop_column("review_items", "number_index")
