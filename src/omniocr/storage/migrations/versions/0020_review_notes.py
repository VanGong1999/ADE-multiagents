"""Optional private reviewer comment. Earlier decisions have no note."""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("review_decisions", sa.Column("note", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("review_decisions", "note")
