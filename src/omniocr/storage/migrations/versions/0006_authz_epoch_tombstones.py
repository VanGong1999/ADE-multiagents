"""Authorization epoch on jobs, document/artifact tombstones, tool-call outcomes.

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.add_column(sa.Column("authorization_epoch", sa.Integer(), nullable=False, server_default="1"))
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("artifacts") as batch:
        batch.add_column(sa.Column("tombstoned_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("tool_calls") as batch:
        batch.add_column(sa.Column("outcome", sa.String(length=24), nullable=True))
        batch.add_column(sa.Column("billable_units", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tool_calls") as batch:
        batch.drop_column("billable_units")
        batch.drop_column("outcome")
    with op.batch_alter_table("artifacts") as batch:
        batch.drop_column("tombstoned_at")
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("deleted_at")
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("authorization_epoch")
