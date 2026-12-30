"""Operator kill switches (FR-25.2): system-level, owner-role only, append-then-release.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kill_switches",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("target", sa.String(length=80), nullable=False),
        sa.Column("scope_tenant_id", sa.String(length=40), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("engaged_by", sa.String(length=80), nullable=False),
        sa.Column("engaged_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("released_by", sa.String(length=80), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_kill_switches_active", "kill_switches", ["kind", "target", "released_at"])


def downgrade() -> None:
    op.drop_index("ix_kill_switches_active", table_name="kill_switches")
    op.drop_table("kill_switches")
