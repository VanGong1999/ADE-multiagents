"""Review governance (FR-22.5): expiring claims, two-person decisions and idempotent submission.

Revision ID: 0015
Revises: 0014
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("review_items") as b:
        b.alter_column("status", type_=sa.String(length=32), existing_nullable=False)
        b.add_column(sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("review_decisions") as b:
        b.add_column(sa.Column("stage", sa.String(length=16), nullable=False, server_default="final"))
        b.add_column(sa.Column("request_key", sa.String(length=80), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("review_decisions") as b:
        b.drop_column("request_key")
        b.drop_column("stage")
    with op.batch_alter_table("review_items") as b:
        b.drop_column("claim_expires_at")
        b.alter_column("status", type_=sa.String(length=16), existing_nullable=False)
