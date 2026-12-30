"""Artifact lineage (parent pointer) and data classification for egress eligibility.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("artifacts") as batch:
        batch.add_column(sa.Column("parent_artifact_id", sa.String(length=40), nullable=True))
        batch.add_column(
            sa.Column("data_class", sa.String(length=24), nullable=False, server_default="unclassified")
        )


def downgrade() -> None:
    with op.batch_alter_table("artifacts") as batch:
        batch.drop_column("data_class")
        batch.drop_column("parent_artifact_id")
